# NeuroBoardGpt — AI-assisted schematic capture and PCB design

[Русский](README.md) | **English**

NeuroBoardGpt is an open-source electronic design automation (EDA) suite for Windows. Draw circuit schematics, lay out and route printed circuit boards (PCBs), run design-rule checks (DRC), and export Gerber and drill files. Work directly in the editors or connect an AI assistant through local Model Context Protocol (MCP) servers.

Start with the included 87.5–108 MHz FM receiver. Open the schematic in SchemGpt, follow the signal path on the board in PcbGpt, and inspect the fabrication archive in GerbGpt. [Project website](https://neuroandriyanov.com/en/projects/neuroboardgpt/)

![Top side of the FM receiver PCB in the GerbGpt Gerber viewer](projects/radio-receiver/previews/board-top.png)

*The demo PCB in GerbGpt. [Browse the FM receiver schematic, board and fabrication files](projects/radio-receiver/README.en.md).*

## Where to start

| I want to… | Go to |
|---|---|
| Install the toolkit and open a working example | [Quick start](#quick-start) |
| Inspect a complete hardware project | [87.5–108 MHz FM receiver](projects/radio-receiver/README.en.md) |
| See how the applications fit together | [Design workflow](#design-workflow) |
| Connect an AI assistant to the editors | [MCP setup](#mcp-setup) |
| Prepare a board for fabrication | [PCB design guide (Russian)](docs/PCB-WORKFLOW.md) |

## Quick start

Install [.NET SDK 10](https://dotnet.microsoft.com/download/dotnet/10.0) and [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) on Windows. The first setup needs internet access to download dependencies. It can use your existing Python and Node.js installations or download portable versions.

1. Clone the repository or use **Code → Download ZIP** and extract it to a writable folder.
2. Run `setup.cmd` from the project folder.
3. Run `start.cmd` to open the FM receiver schematic and load its component cards. From PowerShell, run `.\start.cmd board` to open the demo PCB or `.\start.cmd library` to open its component library.

The [FM receiver project](projects/radio-receiver/README.en.md) includes design files and assembly instructions.

## Design workflow

```mermaid
flowchart LR
    L["LibGpt · component library"] -->|Symbols| S["SchemGpt · schematic"]
    L -->|Footprints| P["PcbGpt · PCB layout"]
    S -->|Netlist| P
    P -->|DSN + DO| R["RoutePCB · routing"]
    R -->|SES| P
    P -->|Gerber and drill data| G["GerbGpt · fabrication review"]
    S -->|Bill of materials| Q["BrawserGpt · sourcing"]
```

| Application | What it does | Launch from the project folder |
|---|---|---|
| [LibGpt](LibGpt/pcb_library/README.md) | Component cards, symbols, footprints, 3D models and fabrication profiles | `LibGpt\start-library.cmd` |
| [SchemGpt](SchemGpt/SCHEMATIC.md) | Schematic capture, connectivity checks, netlist and XLSX bill of materials | `SchemGpt\start-schematic.cmd` |
| [PcbGpt](PcbGpt/BOARD.md) | Placement, tracks, copper pours, 3D view, design-rule checks and fabrication export | `PcbGpt\start-board.cmd` |
| [RoutePCB](route_pcb/README.md) | Automatic and manual routing with SPECCTRA DSN, DO and SES exchange | `route_pcb\start-router.cmd` |
| [GerbGpt](GerbGpt/README.md) | Gerber and drill viewer with ZIP support, layer overlays and measurements | `GerbGpt\start-gerber.cmd` |
| [BrawserGpt](BrawserGpt/README.md) | Component sourcing, offer comparison and shopping cart preparation | `BrawserGpt\start-browser.cmd` |

The component, schematic and PCB editors share a SQLite library. The FM receiver opens in a dedicated local workspace with its own shared library.

## MCP setup

`setup.cmd` writes a local MCP configuration for Codex. Open the project folder in Codex, trust the folder and start a new chat. The assistant can select components, draw the schematic, start routing in RoutePCB, and review the fabrication files. [PCB design guide (Russian)](docs/PCB-WORKFLOW.md) · [Codex MCP documentation](https://developers.openai.com/codex/mcp)

In the schematic and PCB editors, use **Правка** (Mark up) to draw over the part of the design you want to change. The editor saves the drawing with its location so an assistant can review it through MCP.

Run `.\setup.cmd -ConfigureOnly` after moving the installed folder to update local paths. The [BrawserGpt guide](BrawserGpt/README.md) covers the optional store integrations.

## License

The source code and example project are available under the [MIT License](LICENSE). Installed dependencies retain their respective licenses.
