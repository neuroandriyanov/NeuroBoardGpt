import os

from LibGpt.pcb_library.__main__ import run_tool
from LibGpt.pcb_library.mcp_server import serve
from neuroboard.desktop import attach, get_window

from .desktop import control_window
from .mcp import INSTRUCTIONS, registry
from .session import GerberSession


def start(parser, args):
    session = GerberSession(args.data_dir, background=not (args.list_tools or args.tool))
    if args.mcp:
        serve(session, registry(session), name="gerber-viewer", instructions=INSTRUCTIONS)
        return
    if args.list_tools or args.tool:
        run_tool(parser, session, args.tool, args.args_file, registry(session))
        return
    if os.name == "nt" and get_window(session)["open"]:
        control_window(session, "show")
        if args.open:
            session.start(args.open, wait=True)
        return

    import tkinter as tk
    from .app import GerberWindow

    root = tk.Tk()
    window = GerberWindow(root, session)
    attach(root, session)
    if args.open:
        root.after(0, lambda: window.run(lambda: session.start(args.open)))
    root.mainloop()
