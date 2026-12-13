# Aurora Palm Study

A five-minute Christmas trackpad study with 13 exercises for Apple Silicon laptops running Linux. The app shows what the trackpad reports, how Linux classifies each contact, and what reaches the desktop. It leaves your normal pointer, clicks and keyboard shortcuts active.

## Take part in the study

[Download the study ZIP](https://github.com/erikwb/palm-study/archive/refs/heads/main.zip), extract it, and open a terminal in the extracted folder on your Mac's graphical desktop. Keep `apple_trackpad.py` beside `palm_study.py`. Run as your regular user.

```sh
/usr/bin/python3 -I palm_study.py
```

Read the notice and press Enter. If Linux restricts trackpad access, the app asks for sudo to open the built-in trackpad read-only. The permission helper exits immediately. Review the script before granting access. Keep other pointing devices still, use the built-in keyboard and stay in the study window. Use the displayed phrase and avoid entering personal text.

1. Read the centered instruction card. Press **Space** for a live preview and **Space** again to return. Move a finger in preview. The dots should follow it. Where separate tool size is available, a larger outline represents the approaching tool and the smaller one represents the contact patch. The shapes are illustrative. Amber indicates a controller class of 6 or higher. A pink ring means Linux explicitly reported a palm.
2. Press **Enter** to start each step. Lift your hands during the countdown and at the final cue. Click anywhere inside the window during the click steps. Keep the pad clear of other fingers during the palm-only exercises.
3. In **Type as fast as you can**, repeat the displayed line continuously for 30 seconds. Use only the built-in keyboard. Rest your hands naturally without deliberately moving the pointer, tapping, clicking or scrolling. When prompted, lift both hands for two seconds. A quiet trackpad is a valid result.
4. Between steps, press **R** to redo the previous exercise or **F** to flag unexpected behavior. **Esc** during recording discards the current attempt. Switching windows also interrupts the step.
5. Review the table and press **Enter** to save one `palm-<model>-<random>.json.gz` file in the current directory. The full path appears on screen. Press **Esc** twice at review to discard everything. Share only the saved file with the organizer if you choose.

The preview and failed attempts stay out of the file. No automatic upload. The recording includes trackpad coordinates, movement timing, contact shapes, pressure where available, pointer deltas, clicks, scrolling, the board, kernel build identifier, and selected input settings. Your movement patterns may be distinctive. The app opens no keyboard device. It retains a total key press count for each typing exercise. No key codes, typed text, individual key times, serial numbers, hostnames, screenshots, raw HID packets or wall-clock timestamps are saved.

## Setup and diagnostics

Use system Python 3.10 or newer with PyGObject, GTK 4, Pycairo and libinput. The collector loads the local decoder as the desktop user. The isolated permission helper never imports it. No Python package installation from the internet, build, kernel change or logout is needed on a system with these dependencies.

- Arch Linux ARM or Omarchy with missing modules — `sudo pacman -S --needed python python-gobject python-cairo gtk4 libinput`
- Fedora with missing modules — `sudo dnf install python3 python3-gobject python3-cairo gtk4 libinput`
- Preview without hardware or sudo — `/usr/bin/python3 -I palm_study.py --demo`. This mode generates animated sample contacts and cannot save a study.
- Check access, active axes and available settings without recording a study — `/usr/bin/python3 -I palm_study.py --check`.
- Choose an existing writable destination with `--output ~/Downloads`. Use a local desktop terminal, not SSH, and keep the window on one display.

The device selector accepts only a single internal Apple SPI Trackpad or Apple MTP multi-touch device with multitouch slots. External Magic Trackpads and generic PC touchpads are outside this study. The [standalone Python decoder](DECODER.md) supports standard MTP, SPI, Neo C1FE and two 0x5a layouts (MTP v2 and Trackpad26). The 0x5a tests use synthetic reports. Trackpad26 needs a kernel that forwards its reports to hidraw, such as [Aurora Linux draft #6060](https://github.com/aurora-silicon/linux/pull/6060). The kernel and desktop views can still work without raw data. Check for nonzero HID frames and active paths before using a file for controller calibration. The Neo does not report force.

## Analyze recordings

Keep `analyze.py` beside `palm_study.py`. The analyzer needs only Python's standard library on Linux.

```sh
python3 -B analyze.py recordings/palm-*.json.gz > trials.csv
python3 -B -m unittest -v
```

Each CSV row represents one activity in one study. Exact duplicate recordings are skipped. The study hash identifies a file, not a person. Blank cells mean an unavailable measurement. Review flagged steps, parser errors, missing streams and frame counts before comparing results.

- **Typing speed**. The new `typing_fast` row has role `typing_only` and records no intended pointer actions. Use the `fast_*` columns for key presses per second, pointer travel, button presses and scroll events in the first 30 seconds. Check for unintended activity in both the independent libinput context and the desktop. Standard output columns cover the full trial including the two-second release period. Key counts include repeats and modifiers, so they do not measure typing accuracy. The analyzer still reads the original 12-step recordings.
- **Kernel**. Start with intentional fingers, edge fingers, flat thumbs and physical clicks as negative controls. Use the two palm-only tasks as positives. Measure contact-level false positives, misses and recognition delay. Compare the number of paths reaching class 7 once, class 7 twice consecutively and the generic scaled touch threshold. These are diagnostic counts, not full driver replays. Check sensor force and physical button transitions independently of taps.
- **Userspace**. Compare the independent libinput stream against the window during taps, palm rests, scrolling and typing. Compare click counts and unwanted motion within each stream. They use different coordinate units. Look for kernel button presses before attributing accidental clicks to tapping. Desktop settings, keyboard suppression, pointer confinement, clipping at screen edges, event coalescing and other pointer devices can affect window events.
- **Validation**. Each path contributes one peak to the width and force distributions. The class histogram counts a path once per observed class and may sum to more than the number of paths. A class can flicker. Inspect the full time series for late recognition, lift-off jumps and transitions. Mixed and typing trials describe the user's intent for the whole step, not the identity of every contact. Group by board, controller, active device tree and kernel. Hold out entire volunteers for validation. Do not infer a universal threshold from one hand or assume contact class numbers transfer between controllers.

## Recording format v1

Open with `gzip.open(path, "rt")` and `json.load`. Field names are embedded in the document. The four streams in each trial share relative monotonic microseconds, with different timestamp sources. Compare time windows rather than joining by array index.

| Stream | Contents |
| --- | --- |
| `raw` | Host receipt time, controller button bit and decoded contacts. Each includes path ID, state, class, signed native x/y, tool and touch major/minor axes, orientation and signed force. States 3 and 4 are used for contact statistics. An absent path, idle or gone ends the sequence. |
| `kernel` | Evdev event time at each SYN_REPORT, BTN_LEFT level, and active slot snapshots with tracking ID, tool type, coordinates, shape and pressure. Tool 2 means palm. An absent axis has a zero placeholder. Use `device.axes` to distinguish missing axes from measured zeros. SYN_DROPPED stops capture. |
| `libinput` | Event time from an independent, pad-only libinput context with tap enabled where supported and other settings at defaults. No paired keyboard. This gives a reference without disable-while-typing. Missing libinput is marked by a null reference. |
| `desktop` | GTK callback time and window-local motion deltas, scroll deltas, or button number and down/up state. The window receives the real desktop's handling. No keyboard events are stored in this stream. |

Standard MTP, C1FE and SPI report raw y with the opposite sign to evdev. Aurora scales raw contact and tool axes by two for evdev. For these layouts the analyzer reports unscaled peaks and applies that factor only to the 1600 comparison. C1FE uses zero placeholders for force and orientation. This threshold comparison is hypothetical even when a local quirk disables it. The on-screen ellipses apply a minimum marker size for visibility.

The two 0x5a layouts use hundredths of a millimetre in study rows, with Y increasing upwards. The analyzer uses those sizes directly. Both use zeros for missing tool sizes. MTP v2 uses class -1 and zero orientation to indicate unavailable data. Trackpad26 orientation uses milliradians. The library retains native floating-point values, including velocity. Study rows keep the original 11 integer columns. Group results by `layout` before comparing sizes.

On Trackpad26, `raw_buttons` records the initial button level and changes as `[host_us, level]`. A button-only report leaves contact history alone.

Optional `raw_timing` and `kernel_timing` rows contain host microseconds since trial start, device microseconds since the previous timed sample in that stream, and sequence advance where available. The first sample establishes the baseline. A clock discontinuity can give a null delta. The study saves no absolute device timestamps or sequence numbers. A sequence gap alone cannot establish a lost touch frame.

`device.axes` gives minimum, maximum, resolution, fuzz and flat. `device.dt` lists selected properties actually present on the running multi-touch node. An empty object means none were found there. Null means the node was unavailable. `kernel_id` is a truncated hash of kernel notes when readable. Optional desktop settings are best effort. The installed Neo override flag alone does not mean the rule matched this machine. Effective quirks are queried when the libinput CLI is available.

Timing is suitable for contact sequences and behavioral comparisons. HID read times include scheduling delays, and hidraw can lose frames without a counter. No claim of exact sensor latency or lossless capture is implied.
