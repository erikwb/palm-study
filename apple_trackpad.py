"""Decode a single Apple laptop trackpad hidraw report. No device or UI imports.

Coordinates and dimensions are native signed counts on MTP, SPI and C1FE,
and micrometres on both 0x5a layouts. Y increases toward the top of the
pad. No device opening, class interpretation or touch filtering occurs here.
"""

import math
import struct
from typing import NamedTuple


class Contact(NamedTuple):
    """One path, including hover and lift records. Missing measurements are None."""

    path: int
    state: int
    class_id: int | None
    x: int | float
    y: int | float
    tool_major: int | None
    tool_minor: int | None
    orientation: int | float | None
    touch_major: int | float
    touch_minor: int | float
    force: int | float | None
    velocity_x: float | None = None
    velocity_y: float | None = None
    rel_x: int | None = None
    rel_y: int | None = None


class Report(NamedTuple):
    """An empty contact tuple ends all paths. A missing button means no update."""

    layout: str
    button: int | None
    contacts: tuple[Contact, ...] | None
    timestamp_us: int | None = None
    sequence: int | None = None


_FINGER = struct.Struct("<BBBxhh4xhhhhh4xh2x")
_MAX_CONTACTS = 16
_TP26_CONTACTS = bytes.fromhex("91620e008a5d81d57ede54a8631fdf17")
_TP26_BUTTON = bytes.fromhex("91620e008a5d81d5c28793632829c8bf")


def _mtp(data, spi):
    if len(data) < 32:
        raise ValueError("short contact report")
    count = data[22]
    if count > _MAX_CONTACTS:
        raise ValueError("too many contacts")
    # Standard MTP has an opaque prefix. A coincidental match on two
    # bytes alone must not turn its valid 38-byte header into C1FE.
    neo = (
        not spi
        and data[2:4] == b"\x20\x04"
        and struct.unpack_from("<IH", data, 16) == (30 * count, 8)
    )
    start = 32 if neo else 38
    if neo:
        if len(data) != 40 + 30 * count:
            raise ValueError("invalid C1FE length")
    else:
        slots, trailing = divmod(len(data) - start, _FINGER.size)
        if trailing or not count <= slots <= _MAX_CONTACTS:
            raise ValueError("invalid MTP contact section")

    contacts = []
    for i in range(count):
        off = start + i * _FINGER.size
        dx, dy = struct.unpack_from("<hh", data, off + 8)
        c = Contact(*_FINGER.unpack_from(data, off), rel_x=dx, rel_y=dy)
        if neo:
            c = c._replace(orientation=None, force=None)
        contacts.append(c)
    return Report("spi" if spi else "c1fe" if neo else "mtp", data[23] & 1, tuple(contacts))


def _float_contact(data, offset, tp26):
    # Trackpad26 starts with id/state/class/reserved. MTP v2 places id
    # and state one byte later and has no established class field.
    pid, state = struct.unpack_from("BB", data, offset + (0 if tp26 else 1))
    pos = offset + (4 if tp26 else 5)
    x, y, vx, vy, major, minor = struct.unpack_from("<6f", data, pos)
    angle = struct.unpack_from("<f", data, pos + 24)[0] if tp26 else None
    force = struct.unpack_from("<f", data, pos + 36)[0]
    # Keep corrupt float payloads out of renderers and serialized files.
    if any(
        not math.isfinite(v) or abs(v) > 0x7FFFFFFF
        for v in (x, y, vx, vy, major, minor, force, angle or 0.0)
    ):
        raise ValueError("invalid floating-point contact")
    return Contact(
        pid,
        state,
        data[offset + 2] if tp26 else None,
        x,
        y,
        None,
        None,
        angle,
        major,
        minor,
        force,
        vx,
        vy,
    )


def _v2(data):
    if len(data) < 60 or data[48:51] != b"\x02\x08\x30":
        raise ValueError("invalid MTP v2 section")
    count = data[53]
    if count > _MAX_CONTACTS or data[51] != 8 + 48 * count or len(data) < 60 + count * 48:
        raise ValueError("invalid MTP v2 length")
    contacts = tuple(_float_contact(data, 60 + 48 * i, False) for i in range(count))
    return Report("mtp_v2", int(bool(data[59] & 0x10)), contacts)


def _tp26(data):
    if len(data) < 31:
        raise ValueError("short Trackpad26 header")
    clock, seq = struct.unpack_from("<QH", data, 7)
    off = 31
    contacts = button = None
    while off < len(data):
        # Ignore zero fill after complete records. Never accept a short
        # declared payload or interpret unknown extension bytes as data.
        if data[off] == 0 and not any(data[off:]):
            break
        if len(data) - off < 22 or data[off] != 2 or data[off + 17] != 2:
            raise ValueError("invalid Trackpad26 stream header")
        stream = data[off + 1 : off + 17]
        length = struct.unpack_from("<H", data, off + 20)[0]
        off += 22
        if length > len(data) - off:
            raise ValueError("short Trackpad26 stream")
        if stream == _TP26_CONTACTS:
            if length < 8 or contacts is not None:
                raise ValueError("invalid Trackpad26 contact stream")
            count = struct.unpack_from("<I", data, off)[0]
            if count > _MAX_CONTACTS or length < 8 + 48 * count:
                raise ValueError("invalid Trackpad26 contact count")
            contacts = tuple(_float_contact(data, off + 8 + i * 48, True) for i in range(count))
        elif stream == _TP26_BUTTON:
            if length < 4 or button is not None:
                raise ValueError("invalid Trackpad26 button stream")
            button = data[off] & 1
        off += length
    if contacts is None and button is None:
        return None
    return Report("tp26", button, contacts, clock, seq)


def decode(data: bytes, *, spi: bool = False) -> Report | None:
    """Decode one complete read. Ignore unrelated reports, reject bad lengths.

    Pass spi=True for the eight-byte SPI envelope. The two 0x5a layouts
    share a report prefix. Prefer an identified Trackpad26 stream, then
    the fixed v2 section. Trackpad26 contacts=None means a button-only update.
    """
    if spi:
        return _mtp(data[8:], True) if data[:1] == b"\x02" else None
    if data[:1] == b"\x75":
        return _mtp(data, False)
    if data[:1] != b"\x5a" or len(data) < 3:
        return None
    # Trackpad26's first stream type bytes overlap the v2 section tag.
    if data[1:3] == b"\x01\x02" and data[32:48] in (_TP26_CONTACTS, _TP26_BUTTON):
        return _tp26(data)
    if data[48:51] == b"\x02\x08\x30":
        return _v2(data)
    if data[1] == 1:
        return _tp26(data) if data[2] == 2 else None
    return _v2(data)
