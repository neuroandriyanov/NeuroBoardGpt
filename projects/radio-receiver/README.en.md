# NeuroBoardGpt FM receiver

[Русский](README.md) | **English**

**A stereo FM receiver demo for the NeuroBoardGpt EDA toolkit.** A Raspberry Pi Pico H controls an RRD-102 V2.0 module with an RDA5807M tuner over I²C. Four buttons adjust tuning and volume. The 66 × 54 mm, two-layer PCB is designed for hand assembly.

![Top side of the FM receiver board in GerbGpt](previews/board-top.png)

## Open the example

Install NeuroBoardGpt using the [quick start](../../README.en.md#quick-start). Run these commands from the repository root in PowerShell.

```powershell
.\start.cmd
.\start.cmd board
.\start.cmd library
```

The starter creates a local workspace with the receiver's component cards. Open the fabrication ZIP in GerbGpt to inspect the copper, solder mask, silkscreen, board outline and drill layers.

## Project files

| File | Contents |
|---|---|
| [SchemGpt schematic](fm-radio.pcbsch) · [preview](previews/schematic.svg) | USB power, Pico H, tuning buttons, FM tuner and stereo output |
| [PcbGpt board](fm-radio.pcbboard) · [netlist](fm-radio.pcb-net.json) | Two-layer PCB with a ground pour on the bottom side |
| [Gerber X2 and drill archive](fabrication/fm-radio-rev-a-gerber.zip) | Fabrication files with separate plated and non-plated drill data |
| [Bill of materials](fm-radio.order.xlsx) · [component cards](library/) | 16 parts in 10 groups, including schematic symbols and footprints |
| [DSN](routing/fm-radio.dsn) · [DO](routing/fm-radio.do) · [SES](routing/fm-radio.ses) | Design, routing rules and routed session for RoutePCB |
| [Pico H firmware](firmware/main.py) | MicroPython code for the tuner and the four control buttons |

## Design and verification

The tuner covers 87.5–108 MHz in 100 kHz steps. An MCP1700 provides 3.0 V for the tuner and I²C pull-ups. The board uses a 0.75 m wire antenna and a 3.5 mm stereo headphone jack. The [Russian project guide](README.md) lists assembly steps, component orientation and manufacturer references.

The Rev A design passed schematic checks, PCB connectivity and design-rule checks. The Gerber archive was opened in GerbGpt, and the firmware control logic was exercised with a simulated I²C interface. Reception and audio require testing on an assembled prototype.
