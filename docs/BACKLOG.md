# Backlog

## Next PCB revision (after Rev 1.0)

- **Right ESP32 header wired upside down.** The column at x=89.78 carries GP7 … GP1, RX, TX top
  to bottom, while the ESP32-S3 Super Mini has TX, RX, GP1 … GP7. The firmware compensates in
  `include/pins.h`, and the schematic's net names (e.g. `TX_SW1`, `GP7_SCL`) don't match what is
  connected. Fix: mirror the header's nets in the schematic so they follow the module's pinout,
  then set `include/pins.h` to the schematic's names again (and drop the note there). The build
  guide on crljn.labs (`/anydeck/keypad`, "Gut zu wissen") mentions Rev 1.0; update it with the
  new revision. (Noted 2026-11-16.)
