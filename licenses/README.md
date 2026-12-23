# What the keypad's firmware contains

The firmware in this repository is under the MIT license (`LICENSE`). A
finished `.bin` also holds the work of others. `scripts/deploy.py` puts these
texts into one file, `LICENSES.txt`, and adds it to every release.

| Part | License | Text |
|---|---|---|
| crljn keypad firmware | MIT | `../LICENSE` |
| anydeck-library | MIT | `anydeck-library.txt` |
| Arduino core for the ESP32 | LGPL 2.1 or later | `LGPL-2.1.txt` |
| ESP-IDF, mbedTLS | Apache 2.0 | `Apache-2.0.txt` |
| FreeRTOS | MIT | `FreeRTOS.txt` |
| TinyUSB | MIT | `TinyUSB.txt` |
| LovyanGFX | MIT and BSD 2-clause | `LovyanGFX.txt` |
| newlib | BSD and similar | `newlib.txt` |
| libgcc, libstdc++ | GPL 3 with the GCC runtime exception | nothing to pass on |

**The LGPL part:** you may change the Arduino core and build the firmware again
with your own. Everything that takes is public: this repository at the
release's tag, with the versions it was built with in the release's notes, and
`README.md` says how to build and flash it.

The e-paper driver GxEPD2 (GPL 3) is not in the keypad's firmware.
`scripts/deploy.py` checks that and stops if it ever is.
