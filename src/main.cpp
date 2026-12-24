// The crljn keypad: six keys, a rotary encoder with a push button and a 1.69"
// display, as an anydeck device. Everything between the keypad and the PC is
// the anydeck library's (../anydeck-library); this file only says what the
// keypad is made of.

#include <Arduino.h>
#include <Anydeck.h>

#include "pins.h"
// The version, written by scripts/build.py from the file VERSION. Missing in a
// plain `pio run`: the firmware then says it is a build of somebody's own.
#if __has_include("version.h")
#include "version.h"
#endif
#ifndef KEYPAD_VERSION
#define KEYPAD_VERSION "dev"
#endif

namespace {

// SW1..SW3 on the top row, SW4..SW6 below, as they sit on the board. Their
// order here is the order anydeck numbers them in.
anydeck::Key sw1(pins::kSwitches[0]);
anydeck::Key sw2(pins::kSwitches[1]);
anydeck::Key sw3(pins::kSwitches[2]);
anydeck::Key sw4(pins::kSwitches[3]);
anydeck::Key sw5(pins::kSwitches[4]);
anydeck::Key sw6(pins::kSwitches[5]);

// CLK and DT reach the processor the other way round on this board, so the
// encoder's A is DT and its B is CLK: that way clockwise counts up.
anydeck::RotaryEncoder knob(pins::kEncoderB, pins::kEncoderA, pins::kEncoderButton);

// Landscape, pin header on the right of the image: the module plugs into a
// vertical header at the board's right edge and its panel extends leftwards,
// so the 280 pixel axis runs horizontally. 1 is the same landscape mirrored,
// 0 and 2 are portrait.
//
// The glass hides the corners: their rounding has a radius of 43 px,
// measured from a photo of the panel (all four corners 42-44 px). The visible
// area is 32.6 by 27.9 mm in this orientation.
//
// The panel is 240 x 280 as sold, portrait; it sits centred in the ST7789's
// 240 x 320 memory, which the library works out itself. The module has no
// MISO line - nothing is ever read back.
anydeck::Display screen({
    .panel = anydeck::Panel::kSt7789,
    .width = 240,
    .height = 280,
    .pins = {.clock = pins::kTftSclk,
             .data = pins::kTftMosi,
             .dc = pins::kTftDc,
             .cs = pins::kTftCs,
             .reset = pins::kTftReset},
    .backlightPin = pins::kTftBacklight,
    .rotation = 3,
    .cornerRadius = 43,
    .physicalWidthTenthMm = 326,
    .physicalHeightTenthMm = 279,
    .brightness = 220,
    .fadeInMs = 400,
    // Only while the keypad shows its own status screen: once anydeck draws,
    // anydeck decides when the display sleeps.
    .sleepAfterMs = 5 * 60 * 1000,
});

}  // namespace

// The product is the name the keypad gives itself over USB, and so its name in
// anydeck until somebody renames it. The manufacturer is who made the keypad,
// not its chip: crljn.labs, as the LICENSE has it. The ids stay Espressif's,
// the serial number the chip's MAC address. While the Mac sleeps, a key or a
// turn wakes it, if the Mac allows that.
//
// What the firmware is - the device, the ESP32 board, the revision of the
// circuit board (kicad/, Rev 1.0) and the version - is how anydeck knows which
// file of a release fits and whether there is a newer one. A circuit board with
// other pins gets another revision here.
//
// at(column, row) is where a part sits, its upper left corner in quarters of a
// key (4.75 mm), so anydeck shows the keypad the way it is built: the knob
// above SW1, the display right of it, two rows of keys below. The keys sit
// 29.2 mm apart across and 27.2 mm down (kicad/), about six quarters; the
// display covers 8 x 7 by its glass and the frame anydeck draws around it.
Anydeck keypad({.manufacturer = "crljn.labs",
                .product = "crljn-board",
                .canWakeComputer = true,
                .firmware = ANYDECK_FIRMWARE("crljn-keypad", "s3-supermini", "1.0.0", KEYPAD_VERSION)},
               sw1.at(0, 9), sw2.at(6, 9), sw3.at(12, 9),     //
               sw4.at(0, 15), sw5.at(6, 15), sw6.at(12, 15),  //
               knob.at(0, 1), screen.at(8, 0));

void setup() { keypad.begin(); }

void loop() { keypad.loop(); }
