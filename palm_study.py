#!/usr/bin/python3 -I
"""Aurora Palm Study — a local, guided Linux trackpad recorder."""

import argparse
import collections
import fcntl
import functools
import gzip
import hashlib
import json
import math
import os
import re
import secrets
import select
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

VERSION = 1
FAST_SECONDS = 30
FAST_PHRASE = "snow falls softly as the christmas lights glow"

# Keep intentional single-tool runs separate from mixed and unconstrained ones.
STEPS = [
    (
        "finger",
        10,
        "Trace a figure eight",
        "Use one index finger in the middle. Alternate light and firm strokes.",
    ),
    (
        "edge",
        12,
        "Work the edges",
        "Slide one finger along both sides and the top, then sweep inward.",
    ),
    (
        "thumb",
        10,
        "Roll your thumb",
        "Rest a thumb flat. Rock it, slide it and lift it several times.",
    ),
    (
        "tap",
        10,
        "Tap lightly",
        "Tap ten times with one finger. Lift fully each time without clicking.",
    ),
    (
        "click",
        15,
        "Press and release",
        "Make ten distinct physical clicks with one finger. Vary the pressure.",
    ),
    ("drag", 10, "Click and drag", "Hold a click while sliding one finger. Release and repeat."),
    (
        "scroll",
        12,
        "Scroll and stop",
        "Scroll with two fingers. Stop, pause, then lift both fingers. Repeat.",
    ),
    (
        "palm_left",
        12,
        "Rest your left palm",
        "Keep fingers off. Set the heel of your palm on the left edge, roll and lift. Repeat.",
    ),
    (
        "palm_right",
        12,
        "Rest your right palm",
        "Keep fingers off. Rest your palm on the right edge, roll toward center and lift. Repeat.",
    ),
    (
        "typing",
        24,
        "Type as you normally do",
        "Repeat the sample line on the built-in keyboard. Rest your hands naturally.",
    ),
    (
        "typing_fast",
        FAST_SECONDS + 2,
        "Type as fast as you can",
        "Repeat the line for 30 seconds without pausing. Rest your hands naturally. Don’t move the pointer, tap, click or scroll.",
    ),
    (
        "typing_rest",
        24,
        "Type with palms resting",
        "Let both palm heels brush the pad. Type in short bursts with pauses.",
    ),
    (
        "mixed",
        15,
        "Point past a resting palm",
        "Keep your left palm resting. Move and click with your right index finger.",
    ),
]
PHRASE = "quiet waves roll over the silver stones as the morning light returns"
NAMES = {0x19: "Apple MTP multi-touch", 0x1C: "Apple SPI Trackpad"}
RAW = [
    "path",
    "state",
    "class",
    "x",
    "y",
    "tool_major",
    "tool_minor",
    "orientation",
    "touch_major",
    "touch_minor",
    "force",
]
KERNEL = [
    "slot",
    "tracking_id",
    "tool",
    "x",
    "y",
    "tool_major",
    "tool_minor",
    "orientation",
    "touch_major",
    "touch_minor",
    "pressure",
]
CODES = (57, 55, 53, 54, 50, 51, 52, 48, 49, 58)
EVENT = struct.Struct("@llHHi")
CLOCK = time.monotonic_ns


def read(path):
    return path.read_text().strip()


def discover(root=Path("/sys/class/input")):
    pads = []
    for ev in root.glob("event[0-9]*"):
        d = (ev / "device").resolve()
        try:
            name = read(d / "name")
            if name not in NAMES.values():
                continue
            bus, vendor, product = (
                int(read(d / "id" / k), 16) for k in ("bustype", "vendor", "product")
            )
            if vendor != 0x05AC or NAMES.get(bus) != name:
                continue
            bits = int(read(d / "capabilities/abs").replace(" ", ""), 16)
            if not all(bits & (1 << i) for i in (47, 53, 54, 57)):
                continue
            hid = d.parent.parent
            raw = list((hid / "hidraw").glob("hidraw[0-9]*"))
            pads.append(
                (ev.name, raw[0].name if len(raw) == 1 else None, bus, vendor, product, hid)
            )
        except FileNotFoundError:
            continue
    if len(pads) != 1:
        raise ValueError("Expected one built-in Apple SPI or MTP trackpad with multitouch enabled.")
    return pads[0]


def ioctl_read(fd, group, nr, size):
    # Linux asm-generic _IOR (arm64 and x86_64).
    return fcntl.ioctl(fd, 0x80000000 | size << 16 | ord(group) << 8 | nr, bytes(size))


def open_pad(pad):
    ev, raw, bus, vendor, product, _ = pad
    fds = []
    try:
        for node, group in ((ev, "E"), (raw, "H"), (ev, "E")):
            if not node:
                continue
            fd = os.open(
                ("/dev/input/" if group == "E" else "/dev/") + node,
                os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
            )
            fds.append(fd)
            name = ioctl_read(fd, group, 6 if group == "E" else 4, 256).split(b"\0")[0]
            ids = struct.unpack(
                "HHHH" if group == "E" else "IHH",
                ioctl_read(fd, group, 2 if group == "E" else 3, 8),
            )
            if name != NAMES[bus].encode() or ids[:3] != (bus, vendor, product):
                raise ValueError("Trackpad identity changed. Please restart.")
        fcntl.ioctl(fds[0], 0x400445A0, struct.pack("i", time.CLOCK_MONOTONIC))
        return fds
    except BaseException:
        for fd in fds:
            os.close(fd)
        raise


def get_fds(pad):
    try:
        return open_pad(pad)
    except PermissionError:
        print(
            "Linux needs permission to read the built-in trackpad. The UI stays unprivileged.",
            flush=True,
        )
    # The isolated helper accepts no device paths and exits before recording.
    parent, child = socket.socketpair()
    with parent, child:
        subprocess.run(
            ["sudo", "--", "/usr/bin/python3", "-I", str(Path(__file__).resolve()), "--open-pad"],
            stdout=child,
            check=True,
        )
        child.close()
        data, fds, _, _ = socket.recv_fds(parent, 1, 3)
        if data != b"P" or len(fds) != 2 + bool(pad[1]):
            raise ValueError("Permission helper did not return the expected trackpad descriptors.")
        return fds


def desktop_info(ev):
    info = {
        "session": os.getenv("XDG_SESSION_TYPE")
        if os.getenv("XDG_SESSION_TYPE") in ("wayland", "x11")
        else "unknown"
    }
    choices = ("Hyprland", "KDE", "GNOME", "sway", "XFCE", "COSMIC", "niri")
    info["desktop"] = next(
        (x for x in choices if x.lower() in os.getenv("XDG_CURRENT_DESKTOP", "").lower()), "other"
    )

    def query(*cmd):
        try:
            return subprocess.run(
                cmd, check=False, capture_output=True, text=True, timeout=2
            ).stdout
        except (OSError, subprocess.TimeoutExpired, UnicodeError):
            return ""

    so = next(iter(Path("/usr/lib").glob("libinput.so.*.*.*")), None)
    if so and re.fullmatch(r"libinput\.so\.[0-9.]+", so.name):
        info["libinput_soname"] = so.name
    for cmd in (
        ("/usr/bin/pacman", "-Q", "libinput"),
        ("/usr/bin/rpm", "-q", "--qf", "%{VERSION}", "libinput"),
        ("/usr/bin/dpkg-query", "-W", "-f=${Version}", "libinput10"),
    ):
        version = re.search(r"\d+\.\d+\.\d+", query(*cmd))
        if version:
            info["libinput"] = version[0]
            break
    result = query("/usr/bin/libinput", "quirks", "list", "/dev/input/" + ev)
    info["quirks"] = dict(
        re.findall(
            r"^(ModelAppleTouchpad|Attr(?:PalmSizeThreshold|PalmPressureThreshold|TouchSizeRange|ThumbSizeThreshold))=([0-9:]+)$",
            result,
            re.MULTILINE,
        )
    )
    info["neo_override_installed"] = Path("/usr/share/libinput/60-aurora-neo-j700.quirks").exists()
    if os.getenv("HYPRLAND_INSTANCE_SIGNATURE"):
        for key in ("tap-to-click", "disable_while_typing", "clickfinger_behavior", "drag_lock"):
            val = query("/usr/bin/hyprctl", "getoption", "input:touchpad:" + key)
            matched = re.search(r"^(?:bool|int): (true|false|[0-9]+)$", val, re.MULTILINE)
            if matched:
                info[key] = matched[1]
    if info["desktop"] == "GNOME":
        for key in ("tap-to-click", "disable-while-typing", "tap-and-drag"):
            v = query(
                "/usr/bin/gsettings", "get", "org.gnome.desktop.peripherals.touchpad", key
            ).strip()
            if v in ("true", "false"):
                info[key] = v
    return info


def metadata(pad, fd):
    ev, raw, bus, _vendor, product, hid = pad
    compatible = Path("/proc/device-tree/compatible")
    board = compatible.read_bytes().split(b"\0")[0] if compatible.exists() else b""
    board = board[6:].decode() if re.fullmatch(rb"apple,[jk]\d{3,4}[a-z]?", board) else "unknown"
    dt = hid.parent / "of_node/multi-touch"
    props = {}
    for key in (
        "touch-states",
        "palm-tool-area",
        "palm-classes",
        "palm-class-tool-major",
        "palm-tool-major",
        "palm-debounce",
    ):
        prop = dt / ("apple," + key)
        if prop.exists():
            data = prop.read_bytes()
            if len(data) in (0, 4, 8):
                props[key] = list(struct.unpack(">" + "I" * (len(data) // 4), data)) or True
    axes = {}
    bits = int.from_bytes(ioctl_read(fd, "E", 0x23, 8), "little")
    for code, field in zip(CODES, KERNEL[1:]):
        if bits & (1 << code):
            _, low, high, fuzz, flat, res = struct.unpack(
                "6i", ioctl_read(fd, "E", 0x40 + code, 24)
            )
            axes[field] = [low, high, res, fuzz, flat]
    if not all(k in axes and axes[k][1] > axes[k][0] for k in ("x", "y", "tracking_id")):
        raise ValueError("Missing trackpad axes.")
    haptics = {}
    for key in ("press_threshold", "release_threshold", "deep_threshold", "press"):
        p = Path("/sys/module/hid_magicmouse/parameters/haptic_" + key)
        try:
            v = read(p)
        except OSError:
            continue
        if re.fullmatch(r"\d{1,6}|Y|N", v):
            haptics[key] = v
    kernel = re.match(r"\d+\.\d+(?:\.\d+)?", os.uname().release)
    # Distinguish kernels that share a version without exporting a local build name.
    try:
        kernel_id = hashlib.sha256(Path("/sys/kernel/notes").read_bytes()).hexdigest()[:16]
    except OSError:
        kernel_id = None
    return {
        "board": board,
        "kernel_id": kernel_id,
        "kernel": kernel[0] if kernel else "unknown",
        "bus": "spi" if bus == 0x1C else "mtp",
        "product": f"{product:04x}",
        "hidraw": bool(raw),
        "dt": props if dt.is_dir() else None,
        "axes": axes,
        "haptics": haptics,
        "userspace": desktop_info(ev),
    }


@functools.cache
def decoder():
    # Isolated Python omits the script directory from sys.path. Load the
    # exact sibling only in the recorder, never in the sudo device opener.
    import importlib.util

    path = Path(__file__).resolve().with_name("apple_trackpad.py")
    if not path.is_file():
        raise ValueError(
            "Keep apple_trackpad.py beside palm_study.py. Extract the whole study ZIP."
        )
    spec = importlib.util.spec_from_file_location("apple_trackpad", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.decode


FLOAT_LAYOUTS = ("tp26", "mtp_v2")


def study_contacts(report):
    """Project native samples into the study's integer contact rows."""
    result = []
    for c in report.contacts:
        if report.layout not in FLOAT_LAYOUTS:
            result.append((*c[:7], c.orientation or 0, c.touch_major, c.touch_minor, c.force or 0))
            continue
        # Both float formats use micrometres. Save hundredths of a mm,
        # matching the kernel, with Y still increasing towards the top.
        result.append(
            (
                c.path,
                c.state,
                c.class_id if c.class_id is not None else -1,
                int(c.x / 10),
                int(c.y / 10),
                0,
                0,
                round(c.orientation * 1000) if c.orientation is not None else 0,
                int(c.touch_major / 10),
                int(c.touch_minor / 10),
                int(c.force),
            )
        )
    return result


def decode(buf, spi=False):
    """Study row adapter for stateless callers. The live reader retains button state."""
    report = decoder()(buf, spi=spi)
    if report is None or report.contacts is None:
        return None
    return report.layout, report.button, study_contacts(report)


class Slots:
    """Reconstruct protocol B snapshots. Preserve axes between tracking IDs as evdev does."""

    def __init__(self):
        self.slot = 0
        self.button = 0
        self.active = {}
        self.values = collections.defaultdict(dict)

    def seed(self, fd):
        # The kernel may omit unchanged axes, even across a new tracking ID.
        self.slot, _, last, *_ = struct.unpack("6i", ioctl_read(fd, "E", 0x40 + 47, 24))
        if not 0 <= last <= 63:
            raise ValueError("Unsupported multitouch slot count")
        fmt = f"{last + 2}i"
        bits = int.from_bytes(ioctl_read(fd, "E", 0x23, 8), "little")
        for code in CODES:
            if bits & (1 << code):
                size = struct.calcsize(fmt)
                buf = struct.pack("i", code) + bytes(size - 4)
                vals = struct.unpack(fmt, fcntl.ioctl(fd, 0x8000450A | size << 16, buf))
                for i, v in enumerate(vals[1:]):
                    self.values[i][code] = v
                    if code == 57 and v >= 0:
                        self.active[i] = v

    def feed(self, typ, code, value):
        if typ == 3:
            if code == 47:
                self.slot = value
            elif code == 57:
                if value == -1:
                    self.active.pop(self.slot, None)
                else:
                    self.active[self.slot] = value
            elif code in CODES:
                self.values[self.slot][code] = value
        elif typ == 1 and code == 272:
            self.button = value
        elif typ == 0:
            if code == 3:
                raise BufferError("Kernel input overflow. Restart the study with fewer apps open.")
            if code == 0:
                return self.button, [
                    [s, tid, *(self.values[s].get(c, 0) for c in CODES[1:])]
                    for s, tid in self.active.items()
                ]
        return None


def trial(step):
    return {
        "task": step[0],
        **(
            {"typing_s": FAST_SECONDS, "pointer_intent": "none"} if step[0] == "typing_fast" else {}
        ),
        "duration_s": step[1],
        "raw": [],
        "kernel": [],
        "desktop": [],
        "libinput": [],
        "typing_count": 0,
        "malformed": 0,
        "other_reports": 0,
    }


class Recorder:
    """One reader drains both devices independently of the UI refresh rate."""

    def __init__(self, meta, fds, observer=None):
        self.observer = observer
        self.meta, self.fds = meta, fds
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.current = self.error = self.layout = None
        self.start = 0
        self.latest = {"raw": (0, 0, []), "kernel": (0, 0, [])}
        self.slots = Slots()
        self.raw_button = 0
        self.kernel_stamp = None
        self.last_clock = {}
        self.thread = threading.Thread(target=self.run, daemon=True)

    def begin(self, step):
        with self.lock:
            self.start = CLOCK() // 1000 * 1000
            self.current = trial(step)
            self.last_clock.clear()

    def finish(self):
        with self.lock:
            saved, self.current = self.current, None
            return saved

    def emit(self, stream, timestamp, button, contacts, device_us=None, seq=None, layout=None):
        with self.lock:
            if contacts is not None:
                self.latest[stream] = (timestamp, button, contacts)
            t = (timestamp - self.start) // 1000
            if self.current and 0 <= t < self.current["duration_s"] * 1000000:
                if stream == "raw" and layout:
                    self.current["layout"] = layout
                    if layout == "tp26":
                        # Button-only reports must neither end nor repeat paths.
                        levels = self.current.setdefault("raw_buttons", [])
                        if not levels or levels[-1][1] != button:
                            levels.append([t, button])
                if contacts is None:
                    return
                self.current[stream].append([t, button, contacts])
                if device_us is not None:
                    # Save only per-trial deltas. Never persist absolute device
                    # uptime or sequence numbers. A reset breaks the time series.
                    previous = self.last_clock.get(stream)
                    self.last_clock[stream] = (device_us, seq)
                    if previous is not None:
                        delta = device_us - previous[0]
                        if stream == "kernel":
                            delta &= 0xFFFFFFFF
                        distance = None if seq is None else (seq - previous[1]) & 0xFFFF
                        if not 0 <= delta <= self.current["duration_s"] * 1000000:
                            delta = distance = None
                        self.current.setdefault(stream + "_timing", []).append([t, delta, distance])

    def consume(self, fd, data, now):
        if fd == self.fds[0]:
            for sec, us, typ, code, v in EVENT.iter_unpack(data):
                if typ == 4 and code == 5:  # EV_MSC / MSC_TIMESTAMP
                    self.kernel_stamp = v & 0xFFFFFFFF
                frame = self.slots.feed(typ, code, v)
                if frame is not None:
                    self.emit("kernel", (sec * 1000000 + us) * 1000, *frame, self.kernel_stamp)
                    self.kernel_stamp = None
            return
        try:
            frame = decoder()(data, spi=self.meta["bus"] == "spi")
        except ValueError:
            frame, issue = None, "malformed"
        else:
            issue = "other_reports"
        if frame:
            if frame.button is not None:
                self.raw_button = frame.button
            contacts = None if frame.contacts is None else study_contacts(frame)
            if contacts is not None:
                self.layout = frame.layout
            self.emit(
                "raw",
                now,
                self.raw_button,
                contacts,
                frame.timestamp_us,
                frame.sequence,
                layout=frame.layout,
            )
        else:
            with self.lock:
                if self.current:
                    self.current[issue] += 1

    def run(self):
        try:
            while not self.stop.is_set():
                for fd in select.select(
                    self.fds + ([self.observer.fd] if self.observer else []), [], [], 0.1
                )[0]:
                    if self.observer and fd == self.observer.fd:
                        self.observer.dispatch(self)
                        continue
                    try:
                        data = os.read(fd, 16384 if fd != self.fds[0] else EVENT.size * 256)
                    except BlockingIOError:
                        continue
                    if not data:
                        raise OSError("Trackpad disconnected.")
                    self.consume(fd, data, CLOCK())
        except (OSError, ValueError, BufferError, struct.error) as exc:
            self.error = str(exc)


class Libinput:
    """A second, pad-only context, tap enabled. No keyboard or global settings."""

    def __init__(self, node, source, meta):
        import ctypes as c

        lib = c.CDLL("libinput.so.10")
        ptr, integer, real = c.c_void_p, c.c_int, c.c_double

        def bind(name, result, *args):
            fn = getattr(lib, "libinput_" + name)
            fn.restype = result
            fn.argtypes = args
            return fn

        op = c.CFUNCTYPE(integer, c.c_char_p, integer, ptr)
        cl = c.CFUNCTYPE(None, integer, ptr)

        class Interface(c.Structure):
            _fields_ = [("open_restricted", op), ("close_restricted", cl)]

        self.interface = Interface(
            op(lambda p, flags, data: os.dup(source) if p == node else -1),
            cl(lambda fd, data: os.close(fd)),
        )
        self.unref = bind("unref", ptr, ptr)
        self.pump = bind("dispatch", integer, ptr)
        self.next = bind("get_event", ptr, ptr)
        self.kind = bind("event_get_type", integer, ptr)
        self.destroy = bind("event_destroy", None, ptr)
        self.pointer = bind("event_get_pointer_event", ptr, ptr)
        for name in ("dx", "dy", "button", "button_state", "time_usec", "has_axis", "axis_value"):
            result = (
                c.c_uint64
                if name == "time_usec"
                else real
                if name in ("dx", "dy", "axis_value")
                else integer
            )
            args = (ptr, integer) if "axis" in name else (ptr,)
            setattr(
                self,
                name,
                bind(
                    "event_pointer_get_" + name if name != "has_axis" else "event_pointer_has_axis",
                    result,
                    *args,
                ),
            )
        self.ctx = bind("path_create_context", ptr, ptr, ptr)(c.byref(self.interface), None)
        if not self.ctx:
            raise OSError("libinput initialization failed")
        try:
            device = bind("path_add_device", ptr, ptr, c.c_char_p)(self.ctx, node)
            if not device:
                raise OSError("libinput rejected this trackpad")
            self.fd = bind("get_fd", integer, ptr)(self.ctx)
            tap = bind("device_config_tap_set_enabled", integer, ptr, integer)(device, 1) == 0
            meta["reference"] = {"tap": tap, "keyboard": False, "other_settings": "defaults"}
        except BaseException:
            self.close()
            raise

    def close(self):
        self.unref(self.ctx)

    def dispatch(self, sink):
        if self.pump(self.ctx) != 0:
            raise OSError("libinput dispatch failed")
        while event := self.next(self.ctx):
            try:
                kind = self.kind(event)
                if kind not in (400, 402, 403):  # legacy axis also emitted on new libinput
                    continue
                p = self.pointer(event)
                if kind == 400:
                    vals = ("move", self.dx(p), self.dy(p))
                elif kind == 402:
                    vals = ("button", self.button(p), self.button_state(p))
                else:
                    vals = (
                        "scroll",
                        *(self.axis_value(p, a) if self.has_axis(p, a) else 0 for a in (1, 0)),
                    )
                with sink.lock:
                    t = self.time_usec(p) - sink.start // 1000
                    if sink.current and 0 <= t < sink.current["duration_s"] * 1000000:
                        sink.current["libinput"].append([t, *vals])
            finally:
                self.destroy(event)


def observer_for(pad, fds, meta):
    source = fds.pop()
    try:
        return Libinput(os.fsencode("/dev/input/" + pad[0]), source, meta)
    except (OSError, AttributeError) as error:
        print(f"Reference libinput stream unavailable ({error}).", file=sys.stderr)
        meta["reference"] = None
        return None
    finally:
        os.close(source)


def summarize(sample):
    stats = {"task": sample["task"], "keys": sample["typing_count"]}
    for name in ("raw", "kernel"):
        frames = sample[name]
        stats[name + "_frames"] = len(frames)
        stats[name + "_active"] = sum(
            bool(points)
            if name == "kernel"
            else any(pt[1] in (3, 4) and pt[8] > 0 for pt in points)
            for _, _, points in frames
        )
        stats[name + "_presses"] = sum(
            b and (not i or not frames[i - 1][1]) for i, (_, b, _) in enumerate(frames)
        )
    if "raw_buttons" in sample:
        stats["raw_presses"] = sum(level == 1 for _, level in sample["raw_buttons"])
    stats["kernel_palm_frames"] = sum(
        any(p[2] == 2 for p in points) for _, _, points in sample["kernel"]
    )
    points = [p for _, _, ps in sample["raw"] for p in ps if p[1] in (3, 4)]
    stats["classes"] = dict(collections.Counter(p[2] for p in points if p[2] >= 0))
    for i in (5, 8, 10):
        stats["max_" + RAW[i]] = max((p[i] for p in points), default=None)

    if sample.get("layout") in FLOAT_LAYOUTS:
        stats["max_tool_major"] = None
    if sample.get("layout") == "c1fe":
        stats["max_force"] = None

    def output_stats(name, rows):
        stats[name + "_clicks"] = sum(e[1] == "button" and e[3] == 1 for e in rows)
        stats[name + "_travel"] = round(
            sum(math.hypot(e[2], e[3]) for e in rows if e[1] == "move"), 2
        )
        stats[name + "_scrolls"] = sum(e[1] == "scroll" and bool(e[2] or e[3]) for e in rows)

    for name in ("desktop", "libinput"):
        output_stats(name, sample[name])
    if sample["task"] == "typing_fast":
        seconds = sample["typing_s"]
        if seconds != FAST_SECONDS:
            raise ValueError("unexpected typing interval")
        stats["fast_keys_per_s"] = round(sample["typing_count"] / seconds, 2)
        for stream in ("desktop", "libinput"):
            during = [e for e in sample[stream] if 0 <= e[0] < seconds * 1000000]
            output_stats(f"fast_{stream}", during)
    return stats


def save(meta, samples, directory):
    if not samples or not any(
        s["kernel_active"] or s["raw_active"] for s in (summarize(x) for x in samples)
    ):
        raise ValueError("No contacts recorded. Repeat a finger step before saving.")
    doc = {
        "schema": VERSION,
        "device": meta,
        "raw_fields": RAW,
        "kernel_fields": KERNEL,
        "frame_fields": ["us", "button", "contacts"],
        "output_fields": ["us", "kind", "x_or_button", "y_or_down"],
        "trials": samples,
        "summary": [summarize(x) for x in samples],
    }
    file = directory / f"palm-{meta['board']}-{secrets.token_hex(4)}.json.gz"
    payload = gzip.compress(
        json.dumps(doc, separators=(",", ":"), allow_nan=False).encode(), compresslevel=5, mtime=0
    )
    with open(file, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
        try:
            out.write(payload)
            out.flush()
        except BaseException:
            file.unlink(missing_ok=True)
            raise
    return file


def demo_meta():
    return {
        "board": "demo",
        "bus": "mtp",
        "product": "demo",
        "hidraw": True,
        "reference": {"tap": True},
        "axes": {
            "x": [-7500, 7500, 100],
            "y": [-9500, 0, 100],
            "tool": [0, 2, 0],
            "pressure": [0, 6000, 1],
        },
    }


def synthetic(rec, now):
    phase = now / 1e9
    x, y = int(math.cos(phase * 2) * 3850), int(4100 + math.sin(phase * 3) * 2150)
    rec.layout = "demo"
    rec.emit(
        "raw",
        now,
        0,
        [
            (1, 4, 2, x, y, 670, 495, 15600, 454, 360, 31),
            (2, 4, 7, -5800, 7050, 2040, 1110, 8900, 1150, 510, 59),
        ],
    )
    rec.emit(
        "kernel",
        now,
        0,
        [
            (0, 1, 0, x, -y, 1340, 990, 784, 908, 720, 31),
            (1, 2, 2, -5800, -7050, 4080, 2220, 7484, 2300, 1020, 59),
        ],
    )


# Draw with the compositor's frame clock. No UI tasks run on the input reader.
INK = "061f20"
PINE = "113e34"
RED = "aa2638"
CREAM = "fff5dc"
TEXT = "fff8e9"
MUTED = "afcfc6"
MINT = "75f0ba"
SKY = "9cdcff"
IRIS = "b7c9ff"
AMBER = "ffd079"
PINK = "ff8695"


@functools.lru_cache(256)
def rgb(h, alpha=1):
    return (*(int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)), alpha)


def tint(c, color, alpha=1):
    c.set_source_rgba(*rgb(color, alpha))


def box(c, x, y, w, h, r, fill, border=None, alpha=1):
    c.new_sub_path()
    for a, (xx, yy) in enumerate(
        ((x + w - r, y + r), (x + w - r, y + h - r), (x + r, y + h - r), (x + r, y + r))
    ):
        c.arc(xx, yy, r, (a - 1) * math.pi / 2, a * math.pi / 2)
    c.close_path()
    tint(c, fill, alpha)
    if border:
        c.fill_preserve()
        tint(c, border)
        c.set_line_width(1.2)
        c.stroke()
    else:
        c.fill()


def label(
    c, x, y, string, size=16, color=TEXT, bold=False, mono=False, align=0, limit=0, serif=False
):
    c.select_font_face(
        "DejaVu Serif" if serif else "DejaVu Sans Mono" if mono else "DejaVu Sans", 0, int(bold)
    )
    c.set_font_size(size)
    w = c.text_extents(str(string)).x_advance
    if limit and w > limit:
        c.set_font_size(size * limit / w)
        w = limit
    tint(c, color)
    c.move_to(x - w * align, y)
    c.show_text(str(string))


def line(c, x1, y1, x2, y2, color, width=1, alpha=1):
    c.set_line_width(width)
    tint(c, color, alpha)
    c.move_to(x1, y1)
    c.line_to(x2, y2)
    c.stroke()


def glow(c, x, y, r, color, a):
    g = cairo.RadialGradient(x, y, 0, x, y, r)
    g.add_color_stop_rgba(0, *rgb(color, a))
    g.add_color_stop_rgba(1, *rgb(color, 0))
    c.set_source(g)
    c.rectangle(x - r, y - r, r * 2, r * 2)
    c.fill()


def dot(c, x, y, r, color, alpha=1):
    tint(c, color, alpha)
    c.new_sub_path()
    c.arc(x, y, r, 0, math.tau)
    c.fill()


def star(c, x, y, radius, color=AMBER, points=4):
    c.new_path()
    for i in range(points * 2):
        a = math.pi * i / points - math.pi / 2
        r = radius * (1 if i % 2 == 0 else 0.40 if points == 5 else 0.28)
        c.line_to(x + r * math.cos(a), y + r * math.sin(a))
    c.close_path()
    tint(c, color)
    c.fill()


def snowflake(c, x, y, r, color):
    c.save()
    c.translate(x, y)
    for _ in range(6):
        line(c, 0, 0, 0, r, color, r * 0.095)
        for d in (-1, 1):
            line(c, 0, r * 0.54, d * r * 0.24, r * 0.78, color, r * 0.09)
        c.rotate(math.pi / 3)
    c.restore()


def fir(c, x, y, h, decorated=False):
    c.save()
    c.translate(x, y)
    c.scale(h / 100, h / 100)
    box(c, -3, -25, 6, 25, 1, "342d28")
    for i in range(4):
        top = -100 + i * 18
        w = 15 + i * 4
        c.move_to(0, top)
        for sign in [1, -1]:
            if sign < 0:
                c.move_to(0, top)
            c.curve_to(sign * w * 0.2, top + 17, sign * w * 0.8, top + 28, sign * w, top + 31)
            c.line_to(0, top + 35)
            c.close_path()
        tint(c, ("287360", "1f604f", "164c40", "0a3b34")[i])
        c.fill()
        c.move_to(0, top)
        c.curve_to(w * 0.3, top + 18, w * 0.85, top + 25, w, top + 30)
        c.curve_to(w * 0.6, top + 34, w * 0.47, top + 20, w * 0.18, top + 25)
        c.curve_to(0, top + 29, -w * 0.3, top + 23, -w * 0.5, top + 27)
        c.line_to(-w, top + 30)
        c.curve_to(-w * 0.51, top + 22, -w * 0.17, top + 10, 0, top)
        tint(c, "c6e7d9", 0.85)
        c.fill()
    if decorated:
        for i in range(17):
            yy = -79 + i * 4
            xx = math.sin(i * 1.45) * (9 + i * 0.78)
            col = (AMBER, "f96359", TEXT)[i % 3]
            glow(c, xx, yy, 6, col, 0.26)
            dot(c, xx, yy, 1.5, col)
        glow(c, 0, -100, 18, AMBER, 0.35)
        star(c, 0, -100, 7, AMBER, 5)
    c.restore()


def holly(c, x, y, scale):
    c.save()
    c.translate(x, y)
    c.scale(scale, scale)
    for rotation in (-0.7, 0.30, math.pi - 0.32, math.pi + 0.65):
        c.save()
        c.rotate(rotation)
        c.move_to(0, 0)
        c.curve_to(11, -15, 17, -4, 26, -16)
        c.curve_to(24, -6, 34, -9, 42, 0)
        c.curve_to(33, 6, 25, 3, 24, 14)
        c.curve_to(20, 5, 12, 17, 0, 0)
        tint(c, "15624b")
        c.fill()
        line(c, 0, 0, 33, 0, "7da27b", 1.6)
        c.restore()
    for xx, yy in ((-8, -4), (7, -6), (1, 7)):
        dot(c, xx, yy, 8, RED)
        dot(c, xx - 2, yy - 3, 2, "ffd3b3")
    c.restore()


def winter_scene(c):
    # All the illustration is cached. Keep the measuring surface free of snow.
    glow(c, 660, 430, 780, "288e76", 0.36)
    glow(c, 30, 750, 540, "287b85", 0.4)
    glow(c, 1230, 750, 540, "287b85", 0.4)
    for i in range(168):
        x = (i * 613 + 41) % 1280
        y = (i * i * 7 + 113 * i + 3) % 620 + 100
        dot(c, x, y, 0.7 + i % 4 * 0.46, TEXT, 0.3 + (i % 5) * 0.12)
    for x, y, r in [
        (100, 297, 15),
        (187, 185, 10),
        (1180, 340, 12),
        (1070, 131, 9),
        (52, 421, 8),
        (1210, 158, 17),
    ]:
        snowflake(c, x, y, r, "8ac6b4")
    for side in (0, 1):
        c.save()
        if side:
            c.translate(1280, 0)
            c.scale(-1, 1)
        for x, y, h in [(196, 681, 310), (22, 690, 271), (148, 696, 218), (273, 706, 240)]:
            fir(c, x, y, h)
        fir(c, 87, 707, 327, True)
        fir(c, -12, 714, 162)
        c.restore()
    for y, color, rise in ((718, "9acac0", 75), (731, "e4f3eb", 42)):
        c.move_to(0, y - rise)
        c.curve_to(362, y + 28, 839, y + 18, 1280, y - rise)
        c.line_to(1280, 739)
        c.line_to(0, 739)
        c.close_path()
        tint(c, color)
        c.fill()


@functools.lru_cache(1)
def card_art():
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1280, 800)
    c = cairo.Context(surface)
    c.set_line_cap(cairo.LINE_CAP_ROUND)
    winter_scene(c)
    box(c, 213, 167, 854, 496, 34, "011a19", alpha=0.38)
    box(c, 211, 152, 858, 496, 34, CREAM, "f4d398")
    box(c, 223, 164, 834, 472, 25, CREAM, "c59a58")
    for x in (255, 1025):
        snowflake(c, x, 197, 15, "bc985d")
        snowflake(c, x, 603, 15, "bc985d")
    for x in (335, 945):
        star(c, x, 566, 9, "bf9453")
        star(c, x + 19, 550, 5, "bf9453")
    holly(c, 640, 183, 1.28)
    for x in (365, 815):
        line(c, x, 243, x + 100, 243, "ceab74")
    return surface


def instruction_card(c, ui):
    task, seconds, title, body = STEPS[ui.index]
    c.set_source_surface(card_art())
    c.paint()
    label(
        c,
        640,
        250,
        f"STEP {ui.index + 1:02} OF {len(STEPS)}    •    {FAST_SECONDS if task == 'typing_fast' else seconds} SEC",
        19,
        RED,
        True,
        True,
        0.5,
    )
    label(c, 640, 326, title, 46, PINE, True, align=0.5, limit=774, serif=True)
    # Keep sentences together and avoid a single orphaned word at the end.
    lines = body.replace(". ", ".\n").splitlines()
    if len(lines) == 1 and len(body) > 52:
        mid = min((i for i, k in enumerate(body) if k == " "), key=lambda i: abs(i - len(body) / 2))
        lines = [body[:mid], body[mid + 1 :]]
    for i, part in enumerate(lines):
        label(c, 640, 411 + (i - (len(lines) - 1) * 0.5) * 38, part, 26, PINE, align=0.5, limit=767)
    if ui.mode == "count":
        if task.startswith("typing"):
            label(
                c,
                640,
                485,
                FAST_PHRASE if task == "typing_fast" else PHRASE,
                20,
                PINE,
                True,
                True,
                0.5,
                745,
            )
        label(c, 640, 525, "HANDS OFF    /    STARTING IN", 18, RED, True, True, 0.5)
        label(c, 640, 591, math.ceil(ui.left), 64, PINE, True, align=0.5)
    else:
        box(c, 453, 501, 374, 64, 32, RED)
        label(c, 640, 542, "Press Enter to begin", 23, CREAM, True, align=0.5)
        label(c, 640, 604, "Space   Live preview", 17, PINE, True, align=0.5)
    if ui.mode == "ready":
        box(c, 208, 668, 864, 42, 21, INK, alpha=0.95)
        label(
            c,
            640,
            695,
            ui.note or "Preview the sensor or start when you’re ready.",
            17,
            TEXT,
            True,
            align=0.5,
            limit=832,
        )
    label(
        c,
        640,
        777,
        "Esc   Exit" if ui.mode == "ready" else "Esc   Cancel countdown",
        17,
        MUTED,
        True,
        align=0.5,
    )


def header(c, ui):
    rec = ui.rec
    snowflake(c, 71, 47, 22, AMBER)
    label(c, 111, 56, "Aurora", 23, TEXT, True, serif=True)
    label(c, 221, 56, "Palm Study", 22, MUTED)
    label(
        c,
        422,
        54,
        "SIMULATED CONTACTS"
        if ui.demo
        else rec.meta["board"].upper() + "   /   " + (rec.layout or rec.meta["bus"]).upper(),
        15,
        SKY,
        True,
        True,
    )
    c.move_to(744, 12)
    c.curve_to(900, 53, 1080, 53, 1236, 12)
    tint(c, "5b8771")
    c.set_line_width(2)
    c.stroke()
    for i in range(len(STEPS)):
        f = i / (len(STEPS) - 1)
        x = 750 + 480 * f
        y = 14 + 119 * f * (1 - f)
        line(c, x, y, x, y + 8, "82a792", 2)
        col = (AMBER, MINT, PINK)[i % 3] if i < ui.index else "48665f"
        if i == ui.index:
            glow(c, x, y + 16, 25, AMBER, 0.36)
            star(c, x, y + 16, 13, AMBER, 5)
        else:
            if i < ui.index:
                glow(c, x, y + 16, 17, col, 0.3)
            dot(c, x, y + 16, 7, col)
            dot(c, x - 2, y + 13, 1.8, TEXT, 0.8 if i < ui.index else 0.3)
    line(c, 54, 88, 1226, 88, "305049")


@functools.lru_cache(2)
def backdrop(aspect):
    # Rasterize gradients and the sensor grid once, independent of display DPI.
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, 1280, 800)
    c = cairo.Context(surface)
    tint(c, INK)
    c.paint()
    glow(c, 110, 0, 660, "1e7163", 0.26)
    glow(c, 1130, 350, 680, "165449", 0.17)
    if aspect is None:
        return surface
    w, h = min(750, 418 * aspect), min(418, 750 / aspect)
    left, top = 430 - w / 2, 465 - h / 2
    box(c, left - 5, top - 5, w + 10, h + 10, 28, "092723", "45736a")
    box(c, left, top, w, h, 24, "0c2c2c", "73a29b")
    c.save()
    c.rectangle(left + 2, top + 2, w - 4, h - 4)
    c.clip()
    glow(c, left + w * 0.23, top + h * 0.8, 450, "2d9a85", 0.11)
    glow(c, left + w * 0.83, top + 28, 430, "468e78", 0.13)
    for i in range(1, 32):
        for j in range(1, 19):
            dot(c, left + w * i / 32, top + h * j / 19, 1, MUTED, 0.25)
    for i in range(1, 10):
        x = left + w * i / 10
        line(c, x, top, x, top + 6, MUTED, 1, 0.5)
        line(c, x, top + h, x, top + h - 6, MUTED, 1, 0.5)
    for i in range(1, 6):
        y = top + h * i / 6
        line(c, left, y, left + 6, y, MUTED, 1, 0.5)
        line(c, left + w, y, left + w - 6, y, MUTED, 1, 0.5)
    c.restore()
    return surface


def aspect_ratio(meta):
    x0, x1, xres = meta["axes"]["x"][:3]
    y0, y1, yres = meta["axes"]["y"][:3]
    return ((x1 - x0) / (xres or 100)) / ((y1 - y0) / (yres or 100))


def field(c, ui, now):
    rec = ui.rec
    axes = rec.meta["axes"]
    x0, x1, _ = axes["x"][:3]
    y0, y1, _ = axes["y"][:3]
    aspect = aspect_ratio(rec.meta)
    w, h = min(750, 418 * aspect), min(418, 750 / aspect)
    left, top = 430 - w / 2, 465 - h / 2
    sx, sy = w / (x1 - x0), h / (y1 - y0)
    c.save()
    c.rectangle(left + 2, top + 2, w - 4, h - 4)
    c.clip()
    raw = rec.latest["raw"]
    kernel = rec.latest["kernel"]
    using_raw = rec.layout is not None
    stamp, _, points = raw if using_raw else kernel

    floating = rec.layout in FLOAT_LAYOUTS

    def xy(p, is_raw):
        return left + (p[3] - x0) * sx, top + ((-p[4] if is_raw else p[4]) - y0) * sy

    if ui.last_t != stamp:
        ui.last_t = stamp
        for p in points:
            if not using_raw or p[1] in (3, 4, 5):
                ui.history.append((stamp, *xy(p, using_raw)))
    while ui.history and now - ui.history[0][0] > 550000000:
        ui.history.popleft()
    for t, x, y in ui.history:
        fade = max(0, 1 - (now - t) / 550000000)
        dot(c, x, y, 2 + 2 * fade, MINT, fade * 0.45)
    if (
        not any(not using_raw or p[1] not in (0, 7) for p in points)
        and not ui.history
        and ui.mode == "ready"
    ):
        label(c, 430, 460, "Touch the trackpad", 24, TEXT, True, align=0.5)
        label(c, 430, 489, "Live preview  /  no target to hit", 15, MUTED, align=0.5)
    for p in points:
        x, y = xy(p, using_raw)
        if using_raw and p[1] in (0, 7):
            continue
        color = MINT if not using_raw or p[1] in (3, 4) else MUTED
        if using_raw and (p[2] == 7 if floating else p[2] >= 6):
            color = AMBER
        glow(c, x, y, 92, color, 0.22)
        c.save()
        c.translate(x, y)
        if using_raw and rec.layout == "tp26":
            c.rotate(p[7] / 1000 - math.pi / 2)
        elif not using_raw or rec.layout not in ("mtp_v2", "c1fe"):
            c.rotate((16384 - p[7] if using_raw else p[7]) * math.pi / 32768)
        for idx, alpha in ((5, 0.10), (8, 0.36)):
            if using_raw and floating and idx == 5:
                continue
            scale = 1 if using_raw and not floating else 0.5
            a = max(5, abs(p[idx]) * scale * sx)
            b = max(4, abs(p[idx + 1]) * scale * sy)
            c.save()
            c.scale(b, a)
            c.new_sub_path()
            c.arc(0, 0, 1, 0, math.tau)
            c.restore()
            tint(c, color, alpha)
            c.fill_preserve()
            tint(c, color, 0.82)
            c.set_line_width(1.6)
            c.stroke()
        c.restore()
        dot(c, x, y, 4, TEXT)
        if using_raw:
            cls = f"   C{p[2]}" if p[2] >= 0 else ""
            tag = f"ID {p[0]}{cls}  S{p[1]}"
        else:
            tag = f"SLOT {p[0]}"
        tx, ty = (
            max(left + 8, min(x + 16, left + w - 135)),
            max(top + 27, min(y - 17, top + h - 12)),
        )
        box(c, tx - 5, ty - 17, 123, 24, 6, INK, alpha=0.88)
        label(c, tx + 3, ty, tag, 13, color, True, True)
    for p in kernel[2]:
        x, y = xy(p, False)
        color = PINK if p[2] == 2 else IRIS
        c.new_sub_path()
        c.arc(x, y, 13, 0, math.tau)
        c.set_line_width(2.7)
        tint(c, color)
        c.stroke()
        if p[2] == 2:
            label(c, x, y + 32, "PALM", 13, PINK, True, True, 0.5)
    if kernel[1]:
        box(c, 382, top + h - 42, 96, 30, 15, IRIS)
        label(c, 430, top + h - 21, "CLICK", 15, INK, True, True, 0.5)
    c.restore()
    for x, name, color in (
        (73, "Sensor", MINT),
        (222, "Class 6+", AMBER),
        (390, "Linux finger", IRIS),
        (599, "Linux palm", PINK),
    ):
        dot(c, x, 707, 4.5, color)
        label(c, x + 13, 712, name, 15, MUTED)


def gauges(c, ui):
    rec, meta = ui.rec, ui.rec.meta
    raw = [p for p in rec.latest["raw"][2] if p[1] not in (0, 7)]
    points = raw if rec.layout else rec.latest["kernel"][2]
    p = max(points, key=lambda v: v[5] or v[8], default=None)
    box(c, 831, 256, 395, 421, 21, "0d2c2b", "31544c")
    label(c, 856, 293, "LARGEST CONTACT", 15, MUTED, True, True)
    label(c, 1200, 293, f"{len(points)} detected", 15, MINT, True, align=1)
    desc = "Waiting for contact"
    if p and rec.layout:
        phase = {
            0: "Idle",
            1: "Approach",
            2: "Hover",
            3: "Landing",
            4: "Touch",
            5: "Lifting",
            6: "Linger",
            7: "Gone",
        }
        if rec.layout == "tp26":
            phase = {1: "Start", 2: "Settling", 3: "Settling", 4: "Touch", 5: "Lifting"}
        elif rec.layout == "mtp_v2":
            phase = {
                1: "Start",
                2: "Approach",
                3: "Approach",
                4: "Touch",
                5: "Lifting",
                6: "Lifting",
            }
        desc = phase.get(p[1], "State " + str(p[1]))
        if p[2] >= 0:
            desc = f"Class {p[2]}   /   {desc}"
    elif p:
        desc = "Kernel palm" if p[2] == 2 else "Kernel finger"
    label(c, 856, 333, desc, 23, TEXT, True, limit=337)
    for j, (key, idx, mx, col) in enumerate(
        (("Tool width", 5, 2600, SKY), ("Touch width", 8, 1400, MINT), ("Force", 10, 250, IRIS))
    ):
        yy = 373 + 47 * j
        value = p[idx] if p and (idx != 10 or "pressure" in meta["axes"]) else None
        if idx == 5 and rec.layout in FLOAT_LAYOUTS:
            value = None
        label(c, 856, yy, key, 16, MUTED)
        label(c, 1200, yy, value if value is not None else "—", 17, col, True, True, 1)
        line(c, 857, yy + 12, 1198, yy + 12, "24453e", 5)
        if value and value > 0:
            line(c, 857, yy + 12, 857 + 341 * min(1, value / mx), yy + 12, col, 5)
    line(c, 855, 508, 1202, 508, "31544c")
    label(c, 856, 538, "CLICKS THIS STEP", 14, MUTED, True, True)
    for i, (src, col) in enumerate((("Kernel", IRIS), ("libinput", SKY), ("Window", MINT))):
        xx = 855 + 119 * i
        label(c, xx, 580, ui.counts[i] if i != 1 or meta["reference"] else "—", 30, col, True, True)
        label(c, xx, 602, src, 14, MUTED)
    label(c, 856, 648, "Kernel palm axis", 15, MUTED)
    label(
        c,
        1200,
        648,
        "Available" if "tool" in meta["axes"] else "Absent",
        15,
        MINT if "tool" in meta["axes"] else AMBER,
        True,
        align=1,
    )
    if not rec.layout:
        box(c, 48, 683, 758, 45, 9, "113a31")
        label(c, 66, 712, "Kernel view  /  waiting for decoded sensor data", 17, AMBER)


def render(c, width, height, ui, now):
    tint(c, INK)
    c.paint()
    scale = min(width / 1280, height / 800)
    if not scale:
        return
    c.translate((width - 1280 * scale) / 2, (height - 800 * scale) / 2)
    c.scale(scale, scale)
    c.set_line_cap(cairo.LINE_CAP_ROUND)
    meta = ui.rec.meta
    live = ui.mode == "live"
    preview = ui.mode == "ready" and ui.preview
    active = live or preview
    typing = active and STEPS[ui.index][0].startswith("typing")
    c.set_source_surface(backdrop(aspect_ratio(meta) if active and not typing else None))
    c.paint()
    if active:
        # The typing prompt sits above the complete, unobstructed sensor and readouts.
        if typing:
            c.save()
            c.translate(640, 551)
            c.scale(0.716, 0.716)
            c.translate(-640, -465)
            c.rectangle(0, 248, 1280, 483)
            c.clip()
            c.set_source_surface(backdrop(aspect_ratio(meta)))
            c.paint()
        field(c, ui, now)
        gauges(c, ui)
        if typing:
            c.restore()
    header(c, ui)
    if ui.mode in ("done", "saved", "exit", "error"):
        return end_screen(c, ui)
    if not active:
        return instruction_card(c, ui)

    task, sec, title, instruction = STEPS[ui.index]
    fast = task == "typing_fast"
    tail = 2 if fast else 1.5
    lifting = live and ui.left <= tail
    pause = live and task == "typing_rest" and int(sec - ui.left) % 6 in (4, 5)
    color = AMBER if lifting or pause else MINT
    if lifting:
        title = "Lift your hands"
        instruction = "Let the trackpad settle until the timer ends."
    elif pause:
        title = "Pause typing"
        instruction = "Leave your palms resting until the typing prompt returns."
    elif fast:
        instruction = "Repeat the line at top speed. Don’t move the pointer, tap, click or scroll."
    remain = ui.left if live else sec
    if fast and not lifting:
        remain -= tail
    state = "PREVIEW" if preview else "SETTLING" if lifting else "RECORDING"
    dot(c, 63, 119, 5, color)
    label(c, 78, 124, f"{state}    /    {ui.index + 1:02} OF {len(STEPS)}", 15, color, True, True)
    label(
        c,
        640,
        174,
        title,
        35,
        color if lifting or pause else TEXT,
        True,
        align=0.5,
        limit=840,
        serif=True,
    )
    label(c, 640, 212, instruction, 21, TEXT, align=0.5, limit=1150)
    label(c, 1224, 151, f"{max(0, remain):04.1f}s", 38, color, True, True, 1)
    line(c, 55, 233, 1225, 233, "254740", 3)
    if live:
        line(
            c,
            55,
            233,
            55 + 1170 * min(1, (sec - ui.left) / (FAST_SECONDS if fast else sec)),
            233,
            MINT,
            3,
        )
    if typing:
        box(c, 110, 254, 1060, 118, 20, CREAM, AMBER)
        if lifting or pause:
            label(c, 640, 326, title, 34, RED, True, align=0.5, serif=True)
        else:
            label(
                c, 640, 291, f"REPEAT THIS LINE     •     {ui.typed} KEYS", 17, RED, True, True, 0.5
            )
            label(c, 640, 340, FAST_PHRASE if fast else PHRASE, 27, PINE, True, True, 0.5, 1000)
    elif lifting:
        box(c, 382, 340, 516, 120, 22, CREAM, AMBER)
        holly(c, 640, 350, 0.84)
        label(c, 640, 405, title, 32, PINE, True, align=0.5, serif=True)
        label(c, 640, 437, "Wait for the next instruction.", 18, PINE, align=0.5)
    line(c, 55, 739, 1225, 739, "305049")
    if live:
        for i, k in enumerate(("move", "scroll", "button")):
            on = now - ui.recent_output.get(k, -(10**12)) < 300000000
            x = 552 + i * 77
            dot(c, x, 119, 4, MINT if on else "4b665e")
            label(
                c, x + 10, 124, "Click" if k == "button" else k.title(), 14, MINT if on else MUTED
            )
        label(c, 470, 124, "Window", 14, MUTED)
        label(c, 55, 776, "Keep this window focused. Typed text stays private.", 16, MUTED)
        label(c, 1224, 776, "Esc   Pause", 16, MUTED, True, align=1)
    else:
        label(c, 55, 776, "Space   Instructions", 18, AMBER, True)
        label(c, 640, 776, "Enter   Start step", 18, MINT, True, align=0.5)
        label(c, 1224, 776, "Esc   Exit", 16, MUTED, True, align=1)


def end_screen(c, ui):
    is_done = ui.mode == "done"
    title, sub, action = {
        "done": (
            "Review your recording",
            "Only the timed steps will be included. Nothing is uploaded.",
            "Enter   Save locally      R   Redo last step      Esc   Discard",
        ),
        "saved": ("Recording saved", ui.note, "Enter   Close"),
        "exit": (
            "Leave the study?",
            "Your unsaved recording will be discarded.",
            "Enter   Resume      Esc   Discard and close",
        ),
        "error": ("Recording stopped", ui.note, "Esc   Close"),
    }[ui.mode]
    label(c, 55, 161, title, 42, TEXT, True, serif=True)
    label(c, 55, 201, sub, 19, MUTED, limit=1160)
    if ui.demo and is_done:
        action = "Enter   Close demo"
    if is_done and ui.note:
        label(c, 55, 235, ui.note, 17, AMBER, limit=1160)
    for x, name in zip(
        (60, 490, 670, 842, 1000, 1190),
        ("ACTIVITY", "HID FRAMES", "PALM FRAMES", "PRESSES", "LIBINPUT", "WINDOW"),
    ):
        label(c, x, 275, name, 15, MUTED, True, True, 0 if x == 60 else 1)
    for i, s in enumerate(ui.records):
        y = 304 + i * 32
        line(c, 55, y + 10, 1225, y + 10, "25453f")
        label(c, 60, y, STEPS[i][2] + ("  *" if s.get("flagged") else ""), 17, TEXT)
        z = ui.stats[i]
        for x, k in zip(
            (490, 670, 842, 1000, 1190),
            (
                "raw_frames",
                "kernel_palm_frames",
                "kernel_presses",
                "libinput_clicks",
                "desktop_clicks",
            ),
        ):
            val = z[k]
            if (
                k == "libinput_clicks"
                and not ui.rec.meta["reference"]
                or k == "kernel_palm_frames"
                and "tool" not in ui.rec.meta["axes"]
            ):
                val = "—"
            label(
                c,
                x,
                y,
                val,
                17,
                AMBER
                if s["task"].startswith(("typing", "palm_")) and val and val != "—" and x > 670
                else MINT,
                True,
                True,
                1,
            )
    label(c, 55, 765, action, 19, MINT, True)


class Study:
    def __init__(self, rec, output, demo=False):
        self.rec, self.output, self.demo = rec, output, demo
        self.records, self.stats = [], []
        self.mode, self.index, self.note = "ready", 0, ""
        self.history = collections.deque(maxlen=450)
        self.typed = self.last_t = self.deadline = self.left = 0
        self.counts = [0, 0, 0]
        self.previous = None
        self.block_until = 0
        self.dead = False
        self.preview = False
        self.recent_output = {}
        if demo:
            self.note = "DEMO    Simulated contacts only. Saving is disabled."

    def cancel(self, message):
        self.rec.finish()
        self.mode = "ready"
        self.note = message
        self.counts = [0, 0, 0]
        self.typed = 0

    def tick(self, now):
        if self.rec.error:
            self.mode, self.note = "error", self.rec.error
            return
        if self.demo:
            synthetic(self.rec, now)
        if self.mode not in ("count", "live"):
            return
        self.left = max(0, (self.deadline - now) * 1e-9)
        step = STEPS[self.index]
        if self.mode == "count":
            if self.left <= 0:
                self.rec.begin(step)
                self.mode = "live"
                self.deadline = self.rec.start + step[1] * 1000000000
                self.left = step[1]
                self.last_button = 0
                self.positions = [0, 0, 0]
                self.history.clear()
            return
        sample = self.rec.current
        with self.rec.lock:
            for i, name in enumerate(("kernel", "libinput", "desktop")):
                rows = sample[name]
                for row in rows[self.positions[i] :]:
                    if not i:
                        self.counts[i] += int(row[1] and not self.last_button)
                        self.last_button = row[1]
                    elif row[1] == "button" and row[3]:
                        self.counts[i] += 1
                self.positions[i] = len(rows)
        if self.left <= 0:
            self.complete(self.rec.finish())

    def complete(self, sample):
        z = summarize(sample)
        self.block_until = CLOCK() + 750000000
        if (
            not z["kernel_active"]
            and not z["raw_active"]
            and not sample["task"].startswith(("typing", "palm_"))
        ):
            self.cancel("No contact detected. Check the preview, then retry this step.")
            return
        if sample["task"].startswith("typing") and sample["typing_count"] < 5:
            self.cancel("Too few keys reached this window. Please repeat the typing exercise.")
            return
        self.records.append(sample)
        self.stats.append(z)
        self.index += 1
        self.typed = 0
        self.counts = [0, 0, 0]
        self.note = "Last step saved in memory.   R  Retry     F  Flag unexpected behavior"
        if not z["raw_active"] and z["kernel_active"]:
            self.note = "No decoded sensor contacts. Kernel data only.   R  Retry     F  Flag"
        if sample["task"].startswith("palm_") and not z["raw_active"] and not z["kernel_active"]:
            self.note = (
                "No palm reached the sensor view. R to retry or Enter to keep a silent step."
            )
        if sample["task"] == "typing_fast":
            self.note = (
                f"Speed round   •   {z['fast_keys_per_s']:.1f} keys/s   •   "
                f"{z['fast_desktop_travel']:.1f} px   •   {z['fast_desktop_clicks']} clicks   •   "
                f"{z['fast_desktop_scrolls']} scroll events     R  Retry    F  Flag"
            )
        if sample["task"] in ("click", "drag") and not z["kernel_presses"]:
            self.note = "No physical press recorded. R to retry or continue if clicks failed."
        if self.index == len(STEPS):
            self.mode = "done"
            self.note = "F   Flag the last step if anything unexpected happened."
        else:
            self.mode = "ready"

    def event(self, kind, x, y):
        if self.mode == "live":
            self.recent_output[kind] = CLOCK()
            t = (CLOCK() - self.rec.start) // 1000
            if t < STEPS[self.index][1] * 1000000:
                self.rec.current["desktop"].append([t, kind, round(x, 3), round(y, 3)])

    def motion(self, x, y):
        if self.previous:
            a, b = self.previous
            if (a, b) != (x, y):
                self.event("move", x - a, y - b)
        self.previous = (x, y)

    def key(self, key):
        if key == Gdk.KEY_Escape:
            if self.mode in ("count", "live"):
                self.cancel("Step interrupted. Press Enter to retry.")
            elif self.mode in ("saved", "exit", "error"):
                self.dead = True
            else:
                self.mode = "exit"
            return
        if self.mode == "live":
            # Discard every key, including text and keycodes. Only a total survives.
            if (
                STEPS[self.index][0] == "typing_fast"
                and CLOCK() - self.rec.start >= FAST_SECONDS * 1000000000
            ):
                return
            if STEPS[self.index][0].startswith("typing"):
                self.typed += 1
                self.rec.current["typing_count"] = self.typed
            return
        if CLOCK() < self.block_until:
            self.block_until = CLOCK() + 750000000
            return
        if self.mode in ("count", "error"):
            return
        if self.mode == "ready" and key == Gdk.KEY_space:
            self.preview = not self.preview
            return
        if self.mode in ("ready", "done") and self.index:
            if key in (Gdk.KEY_r, Gdk.KEY_R):
                self.records.pop()
                self.stats.pop()
                self.index -= 1
                self.cancel("Previous step discarded. Enter to repeat.")
                return
            if key in (Gdk.KEY_f, Gdk.KEY_F):
                last = self.records[-1]
                last["flagged"] = not last.get("flagged", False)
                self.note = "Last step flagged. F to undo." if last["flagged"] else "Flag removed."
                return
        if key not in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            return
        if self.mode == "ready":
            self.preview = False
            self.deadline = CLOCK() + 3000000000
            self.left = 3
            self.mode = "count"
        elif self.mode == "exit":
            self.mode = "done" if self.index == len(STEPS) else "ready"
        elif self.mode == "done":
            if self.demo:
                self.dead = True
                return
            try:
                self.rec.meta["layout"] = self.rec.layout
                path = save(self.rec.meta, self.records, self.output)
            except (ValueError, OSError) as error:
                self.note = str(error)
                return
            print(f"Saved {path}", flush=True)
            self.mode, self.note = "saved", str(path)
        elif self.mode == "saved":
            self.dead = True


def load_ui():
    global Gtk, Gdk, GLib, cairo
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_foreign("cairo")
    import cairo
    from gi.repository import Gdk, GLib, Gtk


def window(ui):
    loop = GLib.MainLoop()
    win = Gtk.Window(title="Aurora Palm Study")
    area = Gtk.DrawingArea()
    win.set_child(area)
    win.set_default_size(1100, 700)
    win.fullscreen()
    win.connect("close-request", lambda *_: loop.quit())

    def focus(*_):
        if not win.is_active() and ui.mode in ("live", "count"):
            ui.cancel("Focus lost. Stay in this window and retry the step.")

    win.connect("notify::is-active", focus)

    def tick(*_):
        if ui.dead:
            loop.quit()
            return False
        ui.tick(CLOCK())
        area.queue_draw()
        return True

    def draw(_, c, w, h):
        render(c, w, h, ui, CLOCK())

    area.set_draw_func(draw)
    area.add_tick_callback(tick)
    keys = Gtk.EventControllerKey()

    def press(_, k, *args):
        ui.key(k)
        return True

    keys.connect("key-pressed", press)
    win.add_controller(keys)
    motion = Gtk.EventControllerMotion()
    motion.connect("motion", lambda _, x, y: ui.motion(x, y))
    motion.connect("leave", lambda *_: setattr(ui, "previous", None))
    area.add_controller(motion)
    scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.BOTH_AXES)
    scroll.connect("scroll", lambda _, x, y: ui.event("scroll", x, y) or True)
    area.add_controller(scroll)
    clicks = Gtk.GestureClick()
    clicks.set_button(0)
    clicks.connect("pressed", lambda g, *_: ui.event("button", g.get_current_button(), 1))
    clicks.connect("released", lambda g, *_: ui.event("button", g.get_current_button(), 0))
    area.add_controller(clicks)
    win.present()
    try:
        loop.run()
    finally:
        win.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--open-pad", action="store_true", help=argparse.SUPPRESS)
    group.add_argument(
        "--check", action="store_true", help="check device access and settings, no study"
    )
    group.add_argument(
        "--demo", action="store_true", help="preview animated synthetic contacts, no hardware"
    )
    parser.add_argument("--output", type=Path, default=Path.cwd(), help="existing output directory")
    args = parser.parse_args()
    if args.open_pad:
        with socket.socket(fileno=os.dup(1)) as sock:
            socket.send_fds(sock, [b"P"], open_pad(discover()))
        return
    if os.geteuid() == 0:
        raise ValueError(
            "Run this as your desktop user without sudo. Only the device helper needs access."
        )
    if not args.check:
        load_ui()
        if not Gdk.Display.get_default():
            raise ValueError("Open a terminal in the graphical desktop on the Mac.")
        if not args.output.is_dir() or not os.access(args.output, os.W_OK):
            raise ValueError("Use --output with a writable directory.")
    if args.demo:
        window(Study(Recorder(demo_meta(), []), args.output, True))
        return
    decoder()
    pad = discover()
    if not args.check:
        print("""
  AURORA     /     PALM STUDY                              about 5 minutes

  The study reads the built-in trackpad. Timed exercises keep contact
  shapes, positions, force, labels, button states and window pointer events.
  The file includes the model, kernel identifier and input settings.
  Only a key count is kept during typing. No keyboard device is opened.
  Use the sample phrase, keep this window focused, and put other mice aside.
  Desktop gestures and shortcuts remain active. Esc pauses or exits.

  Save locally only at the end. No automatic upload or settings changes.
  The recording can reveal distinctive hand movements. Share by choice.
""")
        if input("  Press Enter to continue or q to quit  ").strip():
            return
    fds = get_fds(pad)
    observer = rec = None
    try:
        meta = metadata(pad, fds[0])
        observer = observer_for(pad, fds, meta)
        rec = Recorder(meta, fds, observer)
        rec.slots.seed(fds[0])
        if args.check:
            print(json.dumps(meta, indent=2))
            return
        rec.thread.start()
        window(Study(rec, args.output.resolve()))
    finally:
        if rec and rec.thread.is_alive():
            rec.stop.set()
            rec.thread.join()
        if observer:
            observer.close()
        for fd in fds:
            os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit("Study cancelled.")
    except ImportError as e:
        sys.exit(f"GTK 4, Python GObject and Cairo are needed. See the study guide. ({e})")
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        sys.exit(f"Palm Study: {e}")
