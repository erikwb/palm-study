# Apple laptop trackpad reports

`apple_trackpad` decodes one complete Linux hidraw report at a time. Use Python 3.10 or newer. The module requires only the standard library. It opens no devices and imports no desktop components.

Copy `apple_trackpad.py` into a project or install the library from this checkout with `python3 -m pip install .` in a virtual environment. The package contains only the decoder. Palm Study works directly from the extracted repository.

## Reading contacts

Pass a report from a verified internal Apple trackpad node. Set `spi=True` for a pad on the SPI bus. A single hidraw read is one report. Avoid concatenating reads or using buffered file I/O.

```python
import os
from apple_trackpad import decode

def frames(trackpad_fd, *, spi=False):
    """Use an already open, blocking, read-only trackpad hidraw descriptor."""
    button = None
    while packet := os.read(trackpad_fd, 16384):
        try:
            report = decode(packet, spi=spi)
        except ValueError:
            # A damaged frame breaks continuity for motion estimates.
            button = None
            continue
        if report is None:
            continue
        if report.button is not None:
            button = report.button
        if report.contacts is not None:
            yield report, button
```

An unrelated report returns `None`. A recognized report with invalid lengths or invalid floating-point measurements raises `ValueError`. A button-only update has `contacts=None`. An empty tuple means the device reported no paths. A missing button field means the previous level still applies. Throw away cached state on disconnect.

Use the study's `discover()` and device identity checks as a reference for selecting the trackpad. Arbitrary HID devices can include keyboards. Only collect with the user's consent. Avoid logging raw packets or device uptime.

## Fields and units

`Report` and `Contact` are immutable named tuples. Missing measurements have the value `None`. Coordinates use the controller's sign convention, with Y increasing upwards. The decoder preserves paths during approach and lift. An ID is local to a contact lifetime and can be reused. Class codes and state meanings vary by layout.

| Layout | Coordinates and sizes | Other measurements |
| --- | --- | --- |
| `spi`, `mtp` | Signed native counts | Tool and contact axes, orientation in controller units, signed force, state and class |
| `c1fe` | Signed native counts | Tool and contact axes, state and class byte. No measured orientation or force |
| `mtp_v2` | Micrometres | Velocity components, contact axes, phase and force. No established class, angle or separate tool size |
| `tp26` | Micrometres | Velocity in µm/s, contact axes, orientation in radians, force in grams, state and class |

The signed `rel_x` and `rel_y` words on the integer layouts are native fields. Do not assume a time base for them. They are available to library users and omitted from study files.

Trackpad26 includes `timestamp_us` and a 16-bit `sequence`. Use differences within one continuous stream. Account for sequence wrap, resets and dropped or unrelated reports. The evdev `MSC_TIMESTAMP` value from [the Aurora kernel draft](https://github.com/aurora-silicon/linux/pull/6060) is the low 32 bits of this device clock. Compute deltas modulo 2³². Host monotonic time is a separate clock.

For normal pointer and gesture handling, use libinput. For standard slot data, use evdev. Linux documents the [multitouch protocol](https://docs.kernel.org/input/multi-touch-protocol.html), [event codes](https://docs.kernel.org/input/event-codes.html) and [hidraw](https://docs.kernel.org/hid/hidraw.html). The format reference for this decoder is the [Aurora trackpad driver](https://github.com/aurora-silicon/linux/blob/083792189606fd9c4e160dddbd04e8a0b4ad7c08/drivers/hid/hid-magicmouse.c). The documented MTP v2 section uses a one-byte payload length, so at most five 48-byte contacts fit alongside its eight-byte header. Larger sets require a verified encoding. Both 0x5a paths have synthetic coverage and still need validation on real pads.
