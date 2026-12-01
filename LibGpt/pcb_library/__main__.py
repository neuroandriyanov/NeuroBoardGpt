import argparse
import json
from pathlib import Path
import sys

from .store import Library


def run_tool(parser, library, tool, args_file, tools=None):
    from .mcp_server import dispatch, registry

    tools = registry(library) if tools is None else tools
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    if tool:
        try:
            arguments = json.loads(Path(args_file).read_text(encoding="utf-8-sig")) if args_file else {}
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        if not isinstance(arguments, dict):
            parser.error("Аргументы инструмента должны быть объектом JSON.")
        request.update(method="tools/call", params={"name": tool, "arguments": arguments})
    response = dispatch(request, tools, library)
    if "error" in response:
        parser.exit(1, response["error"]["message"] + "\n")
    result = response["result"]
    if result.get("isError"):
        parser.exit(1, result["content"][0]["text"] + "\n")
    output = json.dumps(result.get("structuredContent", result), ensure_ascii=False, indent=2)
    sys.stdout.buffer.write((output + "\n").encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description="Локальная библиотека компонентов PCB, редакторы схем и плат")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--mcp", action="store_true", help="Запустить MCP-сервер через stdio")
    modes.add_argument("--list-tools", action="store_true", help="Вывести схемы инструментов в JSON")
    modes.add_argument("--tool", metavar="NAME", help="Вызвать инструмент локально")
    parser.add_argument("--args-file", help="UTF-8 JSON с аргументами для --tool")
    parser.add_argument("--data-dir", help="Папка базы, импорта и экспорта")
    apps = parser.add_mutually_exclusive_group()
    apps.add_argument("--schematic", action="store_true", help="Открыть редактор схем или его MCP")
    apps.add_argument("--board", action="store_true", help="Открыть редактор плат или его MCP")
    apps.add_argument("--gerber", action="store_true", help="Открыть просмотр Gerber и сверловки или его MCP")
    parser.add_argument("--library-dir", help="Папка общей библиотеки для редактора")
    parser.add_argument("--open", nargs="+", help="Открыть исходные файлы в окне GerbGpt")
    args = parser.parse_args()
    if args.args_file is not None and args.tool is None:
        parser.error("--args-file используется вместе с --tool.")
    if args.open and (not args.gerber or args.mcp or args.list_tools or args.tool):
        parser.error("--open используется при запуске окна GerbGpt.")
    if args.gerber:
        from GerbGpt.entry import start
        start(parser, args)
        return
    if args.schematic:
        from SchemGpt.pcb_schematic.entry import start
        start(parser,args)
        return
    if args.board:
        from PcbGpt.pcb_board.entry import start
        start(parser, args)
        return
    library = Library(args.data_dir)

    if args.mcp:
        from .mcp_server import serve
        serve(library)
        return

    if args.list_tools or args.tool:
        run_tool(parser, library, args.tool, args.args_file)
        return

    import tkinter as tk

    from neuroboard.desktop import attach

    from .app import LibraryWindow

    root = tk.Tk()
    LibraryWindow(root, library)
    attach(root, library)
    root.mainloop()


if __name__ == "__main__":
    main()
