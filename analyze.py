"""Summarize one or more Palm Study recordings as CSV. Standard library only."""

import argparse
import collections
import csv
import gzip
import hashlib
import itertools
import json
import re
import sys
import zlib
from pathlib import Path

from palm_study import KERNEL, RAW, STEPS, VERSION, summarize


def paths(frames):
    """One sequence per observed path lifetime. Never join across missing frames."""
    active = {}
    for us, _, points in frames:
        seen = set()
        for point in points:
            pid, state = point[:2]
            if state in (0, 7):
                continue
            if pid in seen:
                raise ValueError("duplicate active contact ID")
            seen.add(pid)
            if state == 1 and pid in active and active[pid][-1][1][1] != 1:
                yield active.pop(pid)
            active.setdefault(pid, []).append((us, point))
        for pid in active.keys() - seen:
            yield active.pop(pid)
    yield from active.values()


def contact(seq):
    """Summarize a path during surface contact. Retain exact raw values in the recording."""
    touches = [(t, p) for t, p in seq if p[1] in (3, 4) and p[8] > 0]
    if not touches:
        return None
    peak_tool = max(p[5] for _, p in touches)
    peak_touch = max(max(p[8], p[9]) for _, p in touches)
    classes = sorted({p[2] for _, p in touches if p[2] >= 0})
    first7 = next((t for t, p in touches if p[2] == 7), None)
    twice = any(
        a[2] == b[2] == 7 and a[1] in (3, 4) and b[1] in (3, 4) and a[8] > 0 and b[8] > 0
        for (_, a), (_, b) in itertools.pairwise(seq)
    )
    return {
        "tool": peak_tool,
        "touch": peak_touch,
        "classes": classes,
        "force": max(p[10] for _, p in touches),
        "class7": first7 is not None,
        "twice": twice,
        "delay_ms": None if first7 is None else (first7 - touches[0][0]) / 1000,
    }


def percentile(values, fraction):
    if not values:
        return None
    items = sorted(values)
    return items[round((len(items) - 1) * fraction)]


def rows(doc, run):
    if doc["schema"] != VERSION or doc["raw_fields"] != RAW or doc["kernel_fields"] != KERNEL:
        raise ValueError("unsupported recording schema")
    meta = doc["device"]
    if not re.fullmatch(r"[jk][0-9]{3,4}[a-z]?|unknown", meta["board"]):
        raise ValueError("unexpected board name")
    if not re.fullmatch(r"[0-9a-f]{4}", meta["product"]):
        raise ValueError("unexpected product")
    if meta.get("kernel_id") is not None and not re.fullmatch(r"[0-9a-f]{16}", meta["kernel_id"]):
        raise ValueError("unexpected build identifier")
    for sample in doc["trials"]:
        task = sample["task"]
        if task not in {s[0] for s in STEPS}:
            raise ValueError("unexpected task")
        if not isinstance(sample["typing_count"], int):
            raise TypeError("unexpected key count")
        for stream in ("raw", "kernel"):
            for t, button, points in sample[stream]:
                if not isinstance(t, int) or button not in (0, 1):
                    raise ValueError("invalid time or button")
                if any(len(pt) != 11 or not all(isinstance(v, int) for v in pt) for pt in points):
                    raise ValueError("invalid contact")
        z = summarize(sample)
        contacts = [c for seq in paths(sample["raw"]) if (c := contact(seq))]
        classes = collections.Counter(k for c in contacts for k in c["classes"])
        role = (
            "palm"
            if task.startswith("palm_")
            else "typing_only"
            if task == "typing_fast"
            else "mixed"
            if task in ("typing", "typing_rest", "mixed")
            else "intentional"
        )
        layout = sample.get("layout", meta.get("layout"))
        floating = layout in ("tp26", "mtp_v2")
        stats = {
            "study": run,
            "layout": layout if layout in ("mtp", "spi", "c1fe", "tp26", "mtp_v2") else None,
            "board": meta["board"],
            "kernel_id": meta.get("kernel_id"),
            "pid": "0x" + meta["product"],
            "task": task,
            "role": role,
            "flagged": int(bool(sample.get("flagged"))),
            "dt_states": int(bool((meta["dt"] or {}).get("touch-states"))),
            "tool_axis": int("tool" in meta["axes"]),
            "raw_frames": z["raw_frames"],
            "bad_reports": int(sample["malformed"]),
            "other_reports": int(sample["other_reports"]),
            "paths": len(contacts),
            "classes_by_path": " ".join(f"{int(k)}={v}" for k, v in sorted(classes.items())),
            "class7_paths": sum(c["class7"] for c in contacts),
            "two_class7_paths": sum(c["twice"] for c in contacts),
            "class7_delay_p50_ms": percentile(
                [c["delay_ms"] for c in contacts if c["class7"]], 0.5
            ),
            "touch_gt_1600_paths": sum(
                (1 if floating else 2) * c["touch"] > 1600 for c in contacts
            ),
        }
        if layout == "mtp_v2":
            stats["class7_paths"] = stats["two_class7_paths"] = None
        for field in ("tool", "touch", "force"):
            peaks = [c[field] for c in contacts]
            if (field == "tool" and floating) or (
                field == "force" and ("pressure" not in meta["axes"] or layout == "c1fe")
            ):
                peaks = []
            for q in (5, 50, 95, 100):
                stats[f"{field}_peak_p{q}"] = percentile(peaks, q / 100)
        for k in (
            "keys",
            "kernel_active",
            "kernel_palm_frames",
            "kernel_presses",
            "raw_presses",
            "libinput_clicks",
            "libinput_travel",
            "libinput_scrolls",
            "desktop_clicks",
            "desktop_travel",
            "desktop_scrolls",
        ):
            missing = (
                (k.startswith("libinput") and not meta["reference"])
                or (k == "kernel_palm_frames" and "tool" not in meta["axes"])
                or (k == "raw_presses" and not z["raw_frames"] and not sample.get("raw_buttons"))
            )
            stats[k] = None if missing else z[k]
        for k in (
            "fast_keys_per_s",
            "fast_desktop_travel",
            "fast_desktop_clicks",
            "fast_desktop_scrolls",
            "fast_libinput_travel",
            "fast_libinput_clicks",
            "fast_libinput_scrolls",
        ):
            stats[k] = None if "libinput" in k and not meta["reference"] else z.get(k)
        yield stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    writer = None
    seen = set()
    failed = False
    for path in parser.parse_args().files:
        try:
            with gzip.open(path, "rb") as f:
                data = f.read(64 * 1024 * 1024 + 1)
            if len(data) > 64 * 1024 * 1024:
                raise ValueError("recording too large")
            run = hashlib.sha256(data).hexdigest()[:16]
            if run in seen:
                continue
            samples = list(rows(json.loads(data), run))
            for row in samples:
                if not writer:
                    writer = csv.DictWriter(sys.stdout, fieldnames=list(row))
                    writer.writeheader()
                writer.writerow(row)
            seen.add(run)
        except (
            AttributeError,
            RecursionError,
            zlib.error,
            OSError,
            EOFError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            OverflowError,
        ) as err:
            print(f"{path} skipped ({err})", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
