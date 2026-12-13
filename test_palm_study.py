"""Synthetic tests. No display, root permissions or input devices needed."""

import gzip
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import analyze
import palm_study as p


def frame(layout="mtp", state=4, cls=7, pid=29):
    start = 32 if layout == "neo" else 38
    data = bytearray(start + 30 + (8 if layout == "neo" else 0))
    data[0] = 117
    data[22] = data[23] = 1
    if layout == "neo":
        data[2:4] = b"\x20\x04"
        struct.pack_into("<IH", data, 16, 30, 8)
    struct.pack_into(
        "<15h",
        data,
        start,
        pid + state * 256,
        cls,
        -800,
        321,
        0,
        0,
        1111,
        740,
        16000,
        456,
        374,
        0,
        0,
        -3,
        0,
    )
    return (b"\x02" + bytes(7) if layout == "spi" else b"") + bytes(data)


class StudyTest(unittest.TestCase):
    def test_wire(self):
        for layout, expected in (("mtp", "mtp"), ("neo", "c1fe"), ("spi", "spi")):
            data = frame(layout)
            # C1FE has no orientation or force. Its reserved words are
            # deliberately nonzero in this fixture and must stay private.
            angle, force = (0, 0) if layout == "neo" else (16000, -3)
            self.assertEqual(
                p.decode(data, layout == "spi"),
                (expected, 1, [(29, 4, 7, -800, 321, 1111, 740, angle, 456, 374, force)]),
            )
            with self.assertRaises(ValueError):
                p.decode(data[:-1], layout == "spi")
        self.assertIsNone(p.decode(b"\x5a\x01"))
        data = bytearray(frame())
        data[22] = 255
        with self.assertRaises(ValueError):
            p.decode(data)

    def test_device_selection(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            d = root / "event1/device"
            (d / "id").mkdir(parents=True)
            (d / "capabilities").mkdir()
            for k, v in (
                ("name", "Apple MTP keyboard"),
                ("id/vendor", "05ac"),
                ("id/bustype", "0019"),
                ("id/product", "035a"),
                ("capabilities/abs", "67f800001000003"),
            ):
                (d / k).write_text(v)
            with self.assertRaises(ValueError):
                p.discover(root)
            (d / "name").write_text("Apple MTP multi-touch")
            self.assertEqual(p.discover(root)[0], "event1")
            (d / "name").write_text("Apple MTP multi-touch Force Click")
            with self.assertRaises(ValueError):
                p.discover(root)

    def test_slots(self):
        s = p.Slots()
        for code, val in ((47, 1), (57, 4), (53, 100), (55, 2), (47, 0), (57, 1), (53, -2)):
            s.feed(3, code, val)
        s.feed(1, 272, 1)
        button, pt = s.feed(0, 0, 0)
        self.assertEqual(button, 1)
        self.assertEqual([row[:4] for row in pt], [[1, 4, 2, 100], [0, 1, 0, -2]])
        s.feed(3, 57, -1)
        self.assertEqual(len(s.feed(0, 0, 0)[1]), 1)
        with self.assertRaises(BufferError):
            s.feed(0, 3, 0)

    def test_relative_times_and_unknown_reports(self):
        rec = p.Recorder(p.demo_meta(), [1, 2])
        rec.begin(p.STEPS[0])
        rec.consume(2, b"\x01never-store", rec.start)
        rec.consume(2, b"\x75", rec.start)
        rec.consume(2, frame(), rec.start + 450000)
        rec.consume(2, frame(), rec.start - 100)
        rec.consume(2, frame(), rec.start + 10000000001)
        sec, us = divmod(rec.start // 1000 + 500, 1000000)
        rec.consume(
            1,
            b"".join(
                p.EVENT.pack(sec, us, *a) for a in ((3, 57, 3), (3, 53, 234), (1, 30, 1), (0, 0, 0))
            ),
            rec.start,
        )
        r = rec.finish()
        self.assertEqual([a[0] for a in r["raw"]], [450])
        self.assertEqual(r["kernel"][0][:2], [500, 0])
        self.assertEqual((r["other_reports"], r["malformed"]), (1, 1))
        self.assertNotIn("never-store", json.dumps(r))

    def test_lifetimes(self):
        rows = [
            [i * 1000, 0, p.decode(frame(state=st, cls=cl))[2]]
            for i, (st, cl) in enumerate(
                [(1, 7), (3, 2), (4, 7), (7, 7), (3, 7), (4, 7), (0, 7), (3, 1)]
            )
        ]
        out = [analyze.contact(seq) for seq in analyze.paths(rows)]
        self.assertEqual([x["delay_ms"] for x in out], [1, 0, None])
        self.assertEqual([x["twice"] for x in out], [False, True, False])

    def test_redo_and_missing_data(self):
        keys = SimpleNamespace(
            KEY_space=32,
            KEY_Escape=27,
            KEY_Return=13,
            KEY_KP_Enter=14,
            KEY_r=114,
            KEY_R=82,
            KEY_f=102,
            KEY_F=70,
        )
        with tempfile.TemporaryDirectory() as tmp, patch.object(p, "Gdk", keys, create=True):
            rec = p.Recorder(p.demo_meta(), [1])
            ui = p.Study(rec, Path(tmp))
            ui.complete(p.trial(p.STEPS[0]))
            self.assertEqual(ui.index, 0)
            sample = p.trial(p.STEPS[0])
            sample["kernel"] = [[100, 0, [[1, 3, 0] + [0] * 8]]]
            ui.complete(sample)
            self.assertEqual(ui.index, 1)
            ui.block_until = 0
            ui.key(114)
            self.assertEqual((ui.index, ui.records, ui.stats), (0, [], []))
            self.assertRaises(ValueError, p.save, rec.meta, [p.trial(p.STEPS[0])], Path(tmp))

    def test_typing_only_and_settling(self):
        keys = SimpleNamespace(
            KEY_space=32,
            KEY_Escape=27,
            KEY_Return=13,
            KEY_KP_Enter=14,
            KEY_r=114,
            KEY_R=82,
            KEY_f=102,
            KEY_F=70,
        )
        with patch.object(p, "Gdk", keys, create=True):
            meta = p.demo_meta()
            meta.update(board="j313", product="0281", dt=None)
            rec = p.Recorder(meta, [])
            ui = p.Study(rec, Path.cwd())
            ui.index = next(i for i, step in enumerate(p.STEPS) if step[0] == "typing_fast")
            ui.key(32)
            self.assertTrue(ui.preview)
            ui.key(13)
            self.assertFalse(ui.preview)
            ui.tick(ui.deadline)
            self.assertEqual(rec.current["pointer_intent"], "none")
            with patch.object(p, "CLOCK", return_value=rec.start + 29_999_999_000):
                for k in "keep keys private":
                    ui.key(ord(k))
                ui.event("move", 3, 4)
                ui.event("button", 1, 1)
            with patch.object(p, "CLOCK", return_value=rec.start + 30_000_000_000):
                ui.key(32)
                ui.event("button", 1, 1)
                ui.event("scroll", 1, 2)
            ui.tick(ui.deadline)
            self.assertEqual(ui.typed, 0)
            s = ui.records[0]
            self.assertEqual(s["typing_count"], 17)
            row = next(
                analyze.rows(
                    {
                        "schema": p.VERSION,
                        "device": meta,
                        "raw_fields": p.RAW,
                        "kernel_fields": p.KERNEL,
                        "trials": [s],
                    },
                    "study",
                )
            )
            self.assertEqual(row["role"], "typing_only")
            self.assertEqual(row["paths"], 0)
            self.assertEqual(row["fast_desktop_travel"], 5)
            self.assertEqual(row["fast_desktop_scrolls"], 0)
            self.assertEqual(row["fast_desktop_clicks"], 1)
            self.assertEqual(row["desktop_clicks"], 2)
            self.assertAlmostEqual(row["fast_keys_per_s"], 0.57)
            self.assertNotIn("keep keys private", json.dumps(s))

    def test_complete_study(self):
        keys = SimpleNamespace(
            KEY_space=32,
            KEY_Escape=27,
            KEY_Return=13,
            KEY_KP_Enter=14,
            KEY_r=114,
            KEY_R=82,
            KEY_f=102,
            KEY_F=70,
        )
        with tempfile.TemporaryDirectory() as tmp, patch.object(p, "Gdk", keys, create=True):
            meta = p.demo_meta()
            meta.update(board="j700", product="abcd", dt={"touch-states": True})
            rec = p.Recorder(meta, [1, 2])
            ui = p.Study(rec, Path(tmp))
            ui.key(13)
            ui.key(27)
            self.assertEqual(ui.mode, "ready")
            for idx, (name, _, _, _) in enumerate(p.STEPS):
                ui.block_until = 0
                ui.key(13)
                self.assertEqual(ui.mode, "count")
                ui.tick(ui.deadline)
                rec.consume(2, frame("neo"), rec.start + 1000)
                rec.emit("kernel", rec.start + 2000, 1, [[1, 2, 2] + [0] * 8])
                ui.event("button", 1, 1)
                if name.startswith("typing"):
                    for ch in "PRIVATE WORDS":
                        ui.key(ord(ch))
                ui.tick(ui.deadline)
                self.assertEqual(ui.index, idx + 1)
                self.assertFalse(list(Path(tmp).iterdir()))
            self.assertEqual(ui.mode, "done")
            ui.block_until = 0
            ui.key(102)
            ui.key(13)
            self.assertEqual(ui.mode, "saved")
            file = next(Path(tmp).iterdir())
            self.assertEqual(os.stat(file).st_mode & 0o777, 0o600)
            data = gzip.decompress(file.read_bytes())
            self.assertNotIn(b"PRIVATE", data)
            doc = json.loads(data)
            rows = list(analyze.rows(doc, "one"))
            self.assertEqual(len(rows), len(p.STEPS))
            doc["trials"] = [s for s in doc["trials"] if s["task"] != "typing_fast"]
            legacy = list(analyze.rows(doc, "legacy"))
            self.assertEqual(len(legacy), 12)
            self.assertTrue(all(z["fast_keys_per_s"] is None for z in legacy))
            self.assertEqual(rows[-1]["flagged"], 1)
            self.assertEqual(rows[0]["kernel_palm_frames"], 1)
            self.assertEqual(rows[0]["desktop_clicks"], 1)
            self.assertEqual(rows[-2]["keys"], 13)
            self.assertEqual(rows[0]["class7_paths"], 1)


if __name__ == "__main__":
    unittest.main()
