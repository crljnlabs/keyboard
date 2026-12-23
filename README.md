# keyboard

The crljn keypad: six keys, a rotary encoder with a push button and a 1.69 inch
display, on an ESP32-S3 Super Mini. This repository holds its firmware and its
circuit board.

Over USB the keypad is a vendor-defined HID device, so no operating system
treats it as a keyboard and nothing it sends ever types into a window. What a
key does is up to the program on the PC,
[anydeck](https://github.com/crljnlabs/anydeck), whose device contract
(`docs/device-protocol.md` there) this firmware keeps to.

- What the keypad says over USB, byte for byte: [docs/hid.md](docs/hid.md)

The firmware itself is short: `src/main.cpp` names the keypad's parts, and the
[anydeck library](https://github.com/crljnlabs/anydeck-library) does
everything between them and the PC. PlatformIO fetches it from GitHub.

## What the firmware does

- Reads the six keys and the encoder, and reports them to the PC.
- Tells the PC what it is made of, the display included.
- Plays anydeck's intro on the display at the start, then shows what the PC
  sends, put together from pieces.
- Shows a status screen of its own while the PC does not draw: the encoder's
  position and last direction, and which keys are held.
- Sleeps: the display after 5 minutes on its own screen, the whole keypad
  while the Mac sleeps; a key wakes the Mac if the Mac allows it.
- Logs over the same USB cable, as a serial port.

## Building and flashing

Needs Python 3 and PlatformIO (`pio`). Without PlatformIO, or with one on a
Python the ESP32 platform refuses, the scripts offer to set it up in
`~/.platformio/penv` with a fitting Python. Everything else - the toolchain, the
anydeck library, LovyanGFX, esptool - PlatformIO fetches itself on the first
build. The anydeck library is pinned to one commit in `platformio.ini`, so a
version of the firmware always builds from the same source; the build's
`manifest.json` says which one went in.

On Linux the serial port (for flashing) and the hidraw node (for anydeck)
belong to root. A udev rule hands both to whoever sits at the screen, at once
and again after every replug:

```bash
sudo tee /etc/udev/rules.d/71-anydeck-keypad.rules <<'RULES'
SUBSYSTEM=="tty", ATTRS{idVendor}=="303a", TAG+="uaccess"
KERNEL=="hidraw*", ATTRS{idVendor}=="303a", TAG+="uaccess"
RULES
sudo udevadm control --reload && sudo udevadm trigger && sudo udevadm settle
```

Working on the library at the same time: clone it next to this repository and
link it instead, so every change there is in the next build here.

```bash
git clone https://github.com/crljnlabs/anydeck-library.git ../anydeck-library
```

```ini
lib_deps = symlink://../anydeck-library
```

```bash
python3 scripts/flash.py
```

The everyday command: compiles, flashes the board and opens the serial monitor.
It remembers the port that worked and only asks again when that one is gone.
`-p <port>` picks a port once, `--no-monitor` leaves the monitor closed.

`--build latest` flashes the newest build without compiling.

```bash
python3 scripts/build.py
```

Compiles only, into `build/<timestamp>/`, which is not tracked.

## Installing without building

[anydeck](https://github.com/crljnlabs/anydeck) installs the published versions
with a click. Without it:

```bash
python3 scripts/install.py
```

Flashes the newest version from this repository's releases; `--list` shows them
all, a version after it picks one.

## Publishing

The version is in the file `VERSION`, what is new in `CHANGELOG.md`. Everything
runs on your own computer, without GitHub Actions:

```bash
python3 scripts/build.py --release
python3 scripts/flash.py --build latest
python3 scripts/deploy.py
```

The first builds the version from a commit. The second puts it on a keypad to
try it. The third publishes exactly those bytes as a GitHub release, with the
`gh` program; `--check` stops before that, `--draft` keeps it to yourself.

A release has one file for each board:

```
<device>_<board>_rev<revision>.bin

crljn-keypad_s3-supermini_rev1.0.0.bin
```

`revision` is the circuit board's. It goes up when a pin moves, and the old file
stays in the release for the old boards. The names come from
`ANYDECK_FIRMWARE(...)` in `src/main.cpp`, which is also in the file and in what
the keypad tells anydeck.

## Licenses

The firmware is under the MIT license. What else a finished `.bin` contains, and
under which licenses, is in [licenses/](licenses/README.md); each release brings
the texts along.

## Technology

- C++ with PlatformIO and the Arduino framework, for the ESP32-S3 Super Mini
  (module ESP32-S3FH4R2: 4 MB flash, 2 MB PSRAM). The platform is pioarduino's,
  pinned to Arduino core 3.3.12 (ESP-IDF 5.5.5), so a build is reproducible.
  PlatformIO's own platform ends at core 2.0.17, whose USB driver dropped the
  keypad off the bus while reports and display packets crossed;
  `platformio.ini` says more.
- USB through TinyUSB (`ARDUINO_USB_MODE=0`), which a vendor-defined HID
  interface needs; the serial port sits next to it on the same device.
- The display, an ST7789 panel, through the anydeck library and LovyanGFX;
  its panel, size and pins are in `src/main.cpp`.

## Where things are

| | |
|---|---|
| `src/main.cpp` | the firmware: which parts the keypad has, on which pins |
| `include/pins.h` | every GPIO the firmware touches, and why the pins do not match the schematic's net names |
| `platformio.ini` | the board and the USB setup |
| `docs/` | the USB protocol |
| `kicad/` | schematic, board, 3D model, gerbers and an interactive BOM |
| `scripts/` | building, flashing, publishing and installing |
| `VERSION`, `CHANGELOG.md` | the version, and what each one changes |
| `licenses/` | the licenses of what a finished firmware contains |
