import tkinter as tk
from tkinter import ttk


PAGE = "#0E1822"
PANEL = "#15222E"
HEADER = "#182733"
FIELD = "#0D1923"
LINE = "#3C5164"
DIVIDER = "#2A3E4B"
INK = "#DEE8F1"
MUTED = "#98AFBF"
ACCENT = "#80E0C7"
SELECT = "#2F5665"
BUTTON = "#26394A"
PRIMARY = "#235F57"
HOVER = "#3C566B"
WARNING = "#D8B98A"


def label(parent, text="", size=10, color=INK, bold=False, **kwargs):
    return tk.Label(parent, text=text, foreground=color, background=parent.cget("background"),
                    font=("Segoe UI", size, "bold" if bold else "normal"), **kwargs)


def panel(parent, color=PANEL, **kwargs):
    return tk.Frame(parent, background=color, **kwargs)


def workspace_header(root, name, title):
    header = panel(root, HEADER, height=69)
    header.pack(fill="x", side="top")
    header.pack_propagate(False)
    panel(header, DIVIDER, height=1).pack(side="bottom", fill="x")
    heading = panel(header, HEADER)
    heading.pack(side="left", padx=(18, 20))
    label(heading, name, 16, ACCENT, True).pack(anchor="w")
    label(heading, title, 9, MUTED).pack(anchor="w")
    return header


def styles(root):
    root.option_add("*Font", ("Segoe UI", 10))
    root.option_add("*Text.background", FIELD)
    root.option_add("*Text.foreground", INK)
    root.option_add("*Text.insertBackground", INK)
    root.option_add("*Text.selectBackground", SELECT)
    root.option_add("*Text.selectForeground", INK)
    root.option_add("*TCombobox*Listbox.background", FIELD)
    root.option_add("*TCombobox*Listbox.foreground", INK)
    root.option_add("*TCombobox*Listbox.selectBackground", SELECT)
    root.option_add("*TCombobox*Listbox.selectForeground", INK)

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", font=("Segoe UI", 10), background=PANEL, foreground=INK,
                    bordercolor=LINE, lightcolor=PANEL, darkcolor=PANEL, troughcolor=FIELD)
    style.configure("TButton", padding=(11, 7), background=BUTTON, bordercolor=LINE,
                    lightcolor=BUTTON, darkcolor=BUTTON, focuscolor=ACCENT)
    style.map("TButton", background=[("pressed", SELECT), ("active", HOVER)],
              foreground=[("disabled", MUTED)])
    style.configure("Accent.TButton", background=PRIMARY, lightcolor=PRIMARY, darkcolor=PRIMARY)
    style.map("Accent.TButton", background=[("pressed", SELECT), ("active", "#2C756A")])
    style.configure("Toolbar.TButton", padding=(8, 7))
    style.configure("Toolbar.Accent.TButton", padding=(8, 7))
    style.configure("View.TButton", background=HEADER, padding=(11, 6))
    style.configure("Current.View.TButton", background=SELECT, foreground=ACCENT)
    style.configure("Sheet.TButton", background=HEADER, padding=(12, 5))
    style.configure("Active.Sheet.TButton", background=SELECT, foreground=ACCENT)

    style.configure("Treeview", background=PANEL, fieldbackground=PANEL, borderwidth=0, rowheight=27)
    style.configure("Catalogue.Treeview", rowheight=28)
    style.map("Treeview", background=[("selected", SELECT)], foreground=[("selected", INK)])
    style.configure("Treeview.Heading", background=HEADER, relief="flat", padding=(9, 4),
                    foreground=MUTED, font=("Segoe UI", 9, "bold"))
    style.map("Treeview.Heading", background=[("active", BUTTON)])
    style.configure("TEntry", foreground=INK, fieldbackground=FIELD, insertcolor=INK, padding=7)
    style.configure("TCombobox", fieldbackground=FIELD, selectbackground=SELECT, selectforeground=INK,
                    insertcolor=INK, arrowcolor=INK, padding=6)
    style.map("TCombobox", fieldbackground=[("disabled", PANEL), ("readonly", FIELD)],
              foreground=[("disabled", MUTED), ("readonly", INK)])
    style.map("TCheckbutton", background=[("active", PANEL)], foreground=[("disabled", MUTED)])
    style.configure("TCheckbutton", indicatorbackground=FIELD, indicatorforeground=ACCENT)
    style.map("TCheckbutton", indicatorbackground=[("selected", PRIMARY)], indicatorforeground=[("selected", INK)])
    style.configure("TNotebook", background=HEADER, borderwidth=0, tabmargins=(0, 0, 0, 2))
    style.configure("TNotebook.Tab", background=HEADER, foreground=MUTED, padding=(11, 7))
    style.map("TNotebook.Tab", background=[("selected", SELECT), ("active", BUTTON)],
              foreground=[("selected", ACCENT), ("active", INK)])
    for orientation in ("Vertical", "Horizontal"):
        style.configure(f"{orientation}.TScrollbar", arrowsize=11, background=BUTTON, arrowcolor=MUTED)
        style.map(f"{orientation}.TScrollbar", background=[("active", HOVER)])


def status_image(root, color, mark):
    icon = tk.PhotoImage(master=root, width=15, height=15)
    for y in range(15):
        for x in range(15):
            if (x-7)**2+(y-7)**2 <= 43:
                icon.put(color, to=(x, y))
    for x, y in mark:
        icon.put(INK, to=(x, y))
    return icon
