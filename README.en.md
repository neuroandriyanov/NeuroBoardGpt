# NeuroBoardGpt — AI-assisted schematic capture and PCB layout

[Русский](README.md) | **English**

**NeuroBoardGpt is a Windows EDA toolkit for schematic capture and PCB layout, with AI assistants connected through MCP.**

Start with a complete FM receiver project. Open the schematic, trace its connections on the PCB and inspect the same design in the Gerber viewer. Edit the design in the desktop applications or work with an AI assistant through local Model Context Protocol servers.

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
3. Run `start.cmd` to open the FM receiver schematic with its component cards. From PowerShell, run `.\start.cmd board` to open the demo PCB.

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

| Application | What it does |
|---|---|
| [LibGpt](LibGpt/pcb_library/README.md) | Component cards, symbols, footprints, 3D models and fabrication profiles |
| [SchemGpt](SchemGpt/SCHEMATIC.md) | Schematic capture, design checks and XLSX bill of materials |
| [PcbGpt](PcbGpt/BOARD.md) | Placement, tracks, copper pours, 3D view, design-rule checks and fabrication export |
| [RoutePCB](route_pcb/README.md) | Automatic and manual routing with SPECCTRA DSN, DO and SES exchange |
| [GerbGpt](GerbGpt/README.md) | Gerber and drill viewer with ZIP support, layer overlays and measurements |
| [BrawserGpt](BrawserGpt/README.md) | Component sourcing and shopping cart preparation |

The component, schematic and PCB editors share a SQLite library. The FM receiver opens in a dedicated local workspace with its own shared library.

## MCP setup

`setup.cmd` writes a local MCP configuration for Codex. Open the project folder in Codex, trust the folder and start a new chat. See the [editor documentation](#design-workflow) for the available tools and workspace paths. [Codex MCP documentation](https://developers.openai.com/codex/mcp)

In the schematic and PCB editors, use **Правка** (Mark up) to draw over the part of the design you want to change. The editor saves the drawing with its location so an assistant can review it through MCP.

Run `.\setup.cmd -ConfigureOnly` after moving the installed folder to update local paths. The [BrawserGpt guide](BrawserGpt/README.md) covers the optional store integrations.

## License

The source code and example project are available under the [MIT License](LICENSE). Installed dependencies retain their respective licenses.
