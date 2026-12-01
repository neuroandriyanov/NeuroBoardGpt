from LibGpt.pcb_library.__main__ import run_tool
from LibGpt.pcb_library.mcp_server import serve

from .mcp import INSTRUCTIONS, registry
from .store import BoardStore


def start(parser, args):
    store = BoardStore(args.data_dir, args.library_dir)
    if args.mcp:
        serve(store, registry(store), name="pcb-board", instructions=INSTRUCTIONS)
    elif args.list_tools or args.tool:
        run_tool(parser, store, args.tool, args.args_file, registry(store))
    else:
        import tkinter as tk

        from neuroboard.desktop import attach

        from .app import BoardWindow
        root = tk.Tk()
        BoardWindow(root, store)
        attach(root, store)
        root.mainloop()
