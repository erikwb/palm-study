"""Hand-built wire fixtures only. No device access or third-party packages."""

import gzip
import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import analyze
import apple_trackpad as hid
import palm_study as study
from test_palm_study import frame


def v2(count=1):
    data = bytearray(60 + count * 48)
    data[0] = 0x5A
    data[48:52] = bytes((2, 8, 48, 8 + count * 48))
    data[53], data[59] = count, 16
    for i in range(count):
        start = 60 + 48 * i
        data[start + 1 : start + 3] = bytes((5 + i, 4))
        struct.pack_into("<6f", data, start + 5, -12345, 20001, 7, 8, 15300, 9000)
        struct.pack_into("<f", data, start + 41, 19.5)
    return data


def stream(tag, payload):
    return (
        b"\x02"
        + bytes.fromhex("91620e008a5d81d5" + tag)
        + b"\x02\0\0"
        + struct.pack("<H", len(payload))
        + payload
    )


def tp26(clock=123456789012, seq=65535, button=1, count=1):
    data = bytearray(31)
    data[:3] = b"\x5a\x01\x02"
    struct.pack_into("<QH", data, 7, clock, seq)
    struct.pack_into("<Q", data, 23, clock)
    if button is not None:
        data += stream("c28793632829c8bf", struct.pack("<I", button))
    if count is not None:
        payload = struct.pack("<II", count, 0)
        for i in range(count):
            payload += struct.pack(
                "<4B11f",
                i,
                4,
                7,
                0,
                10500,
                20200,
                -33,
                42,
                16800,
                9500,
                math.pi / 2,
                0,
                0,
                12.75,
                0,
            )
        data += stream("7ede54a8631fdf17", payload)
    return data


class WireTest(unittest.TestCase):
    def test_legacy(self):
        for layout in ("mtp", "spi", "neo"):
            report = hid.decode(frame(layout, state=2), spi=layout == "spi")
            (c,) = report.contacts
            self.assertEqual((c.path, c.state, c.class_id, c.x, c.y), (29, 2, 7, -800, 321))
            self.assertEqual((c.tool_major, c.touch_minor), (1111, 374))
            self.assertEqual(c.force, None if layout == "neo" else -3)
            self.assertEqual(c.orientation, None if layout == "neo" else 16000)
            self.assertIsNone(report.timestamp_us)
            self.assertIsNone(c.velocity_x)
        self.assertIsNone(hid.decode(b"\x60", spi=True))
        self.assertIsNone(hid.decode(b"\x5a\x01\x01"))

    def test_overlapping_headers(self):
        legacy = bytearray(frame())
        legacy[2:4] = b"\x20\x04"
        struct.pack_into("<hh", legacy, 38 + 8, -15, 21)
        report = hid.decode(legacy)
        self.assertEqual(report.layout, "mtp")
        self.assertEqual((report.contacts[0].rel_x, report.contacts[0].rel_y), (-15, 21))
        packet = tp26()
        packet[49:51] = b"\x08\x30"
        self.assertEqual(hid.decode(packet).layout, "tp26")
        packet = v2()
        packet[1:3] = b"\x01\x02"
        self.assertEqual(hid.decode(packet).layout, "mtp_v2")

    def test_v2(self):
        r = hid.decode(v2(5))
        self.assertEqual((r.layout, r.button, len(r.contacts)), ("mtp_v2", 1, 5))
        self.assertEqual([c.path for c in r.contacts], list(range(5, 10)))
        c = r.contacts[0]
        self.assertEqual(
            (c.x, c.y, c.velocity_y, c.touch_minor, c.force), (-12345, 20001, 8, 9000, 19.5)
        )
        self.assertIsNone(c.class_id)
        self.assertIsNone(c.tool_major)
        self.assertIsNone(c.orientation)
        self.assertIsNone(r.timestamp_us)
        self.assertEqual(hid.decode(v2(0)).contacts, ())

    def test_tp26(self):
        r = hid.decode(tp26(count=16))
        self.assertEqual(
            (r.layout, r.timestamp_us, r.sequence, r.button), ("tp26", 123456789012, 65535, 1)
        )
        c = r.contacts[-1]
        self.assertEqual((c.path, c.state, c.class_id, c.x, c.y), (15, 4, 7, 10500, 20200))
        self.assertAlmostEqual(c.orientation, math.pi / 2, places=5)
        self.assertEqual((c.velocity_x, c.velocity_y, c.force), (-33, 42, 12.75))
        self.assertIsNone(c.tool_major)
        self.assertIsNone(hid.decode(tp26(count=None)).contacts)
        self.assertEqual(hid.decode(tp26(count=0)).contacts, ())
        self.assertIsNone(hid.decode(tp26(button=None)).button)
        extra = stream("0102030405060708", b"unrelated data")
        self.assertEqual(hid.decode(tp26() + extra), hid.decode(tp26()))
        self.assertIsNone(hid.decode(tp26(count=None, button=None) + extra))

    def test_stream_extensions_and_padding(self):
        data = tp26()
        button = stream("c28793632829c8bf", struct.pack("<I", 1) + b"opaque")
        contacts = stream("7ede54a8631fdf17", tp26(button=None)[53:] + b"opaque")
        extended = data[:31] + button + contacts + bytes(4)
        self.assertEqual(hid.decode(extended), hid.decode(data))
        with self.assertRaises(ValueError):
            hid.decode(extended[:-5])
        with self.assertRaises(ValueError):
            hid.decode(data + b"\x02")

    def test_bad_lengths_and_floats(self):
        bad = [
            frame("neo")[:-2],
            tp26(count=17),
            tp26()[:-1],
            v2()[:-1],
            v2()[:55],
            tp26()[:25],
            tp26() + tp26()[31:],
            tp26()[0:31] + b"\xff" * 22,
        ]
        for index, value in ((49, 7), (50, 47), (51, 0), (53, 250)):
            b = v2()
            b[index] = value
            bad.append(b)
        for value in (math.nan, math.inf, -math.inf):
            for b, index in ((v2(), 65), (tp26(button=None), 65)):
                struct.pack_into("<f", b, index, value)
                bad.append(b)
        for data in bad:
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                hid.decode(data)
        for data in (v2(), tp26(), frame(), frame("neo"), frame("spi")):
            for length in range(len(data)):
                try:
                    hid.decode(data[:length], spi=data[0] == 2)
                except ValueError:
                    pass  # No struct errors or out-of-range accesses.

    def test_isolated_loader(self):
        path = Path(study.__file__).resolve()
        code = (
            "import runpy, sys; p = runpy.run_path(sys.argv[1]); assert p['decoder']()(b'') is None"
        )
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([sys.executable, "-I", "-B", "-c", code, str(path)], check=True, cwd=tmp)


class StudyIntegration(unittest.TestCase):
    def recorder(self):
        meta = study.demo_meta()
        meta.update(board="unknown", product="1234", dt=None)
        r = study.Recorder(meta, [1, 2])
        r.begin(study.STEPS[0])
        return r

    def test_timing_and_export(self):
        r = self.recorder()
        r.consume(2, tp26(count=None), r.start)
        for i, device in enumerate((0xFFFFFFF0, 0x100001F30)):
            t = r.start + i * 8000000
            r.consume(2, tp26(123456789012 + i * 8000, (65535 + i) & 65535, None), t)
            sec, us = divmod(t // 1000, 1000000)
            r.consume(
                1,
                study.EVENT.pack(
                    sec,
                    us,
                    4,
                    5,
                    (device & 0xFFFFFFFF) - (1 << 32) if i == 0 else device & 0xFFFFFFFF,
                )
                + study.EVENT.pack(sec, us, 0, 0, 0),
                t,
            )
        r.consume(2, tp26(clock=1, seq=0), r.start + 16000000)
        sample = r.finish()
        self.assertEqual(sample["raw_timing"], [[8000, 8000, 1], [16000, None, None]])
        self.assertEqual(sample["kernel_timing"], [[8000, 8000, None]])
        self.assertEqual(sample["raw"][0][1], 1)
        self.assertEqual(sample["raw"][0][2][0][3:5], (1050, 2020))
        with tempfile.TemporaryDirectory() as tmp:
            path = study.save(r.meta, [sample], Path(tmp))
            payload = gzip.decompress(path.read_bytes())
            self.assertNotIn(b"123456789012", payload)
            self.assertNotIn(b"65535", payload)
            (row,) = analyze.rows(json.loads(payload), "one")
            self.assertEqual(row["touch_gt_1600_paths"], 1)
            self.assertIsNone(row["tool_peak_p50"])
        r.begin(study.STEPS[0])
        r.consume(2, tp26(), r.start)
        self.assertNotIn("raw_timing", r.finish())

    def test_button_only_reports(self):
        r = self.recorder()
        r.consume(2, tp26(button=0), r.start)
        for i, button in enumerate((1, 1, 0)):
            r.consume(2, tp26(count=None, button=button), r.start + (i + 1) * 1000)
        sample = r.finish()
        self.assertEqual(len(sample["raw"]), 1)
        self.assertEqual(sample["raw_buttons"], [[0, 0], [1, 1], [3, 0]])
        self.assertEqual(study.summarize(sample)["raw_presses"], 1)
        self.assertIsNone(study.summarize(sample)["max_tool_major"])

    def test_v2_summary(self):
        r = self.recorder()
        r.consume(2, v2()[:-1], r.start)
        r.consume(2, v2(), r.start)
        sample = r.finish()
        self.assertEqual(sample["malformed"], 1)
        self.assertEqual(study.summarize(sample)["classes"], {})
        doc = {
            "schema": study.VERSION,
            "device": r.meta,
            "raw_fields": study.RAW,
            "kernel_fields": study.KERNEL,
            "trials": [sample],
        }
        (row,) = analyze.rows(doc, "one")
        self.assertEqual(row["touch_peak_p50"], 1530)
        self.assertEqual(row["touch_gt_1600_paths"], 0)
        self.assertIsNone(row["class7_paths"])
        self.assertIsNone(row["tool_peak_p50"])
