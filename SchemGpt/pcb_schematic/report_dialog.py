import tkinter as tk
from tkinter import ttk

from neuroboard.theme import ACCENT, HEADER, INK, MUTED, PAGE, label, panel


def show_statistics(parent, stats):
    window = tk.Toplevel(parent)
    window.title("Статистика схемы")
    window.transient(parent)
    window.configure(background=PAGE)
    window.geometry("665x480")
    window.minsize(560, 400)

    content = panel(window)
    content.pack(fill="both", expand=True, padx=14, pady=14)
    label(content, stats["title"], 14, INK, True, wraplength=520, justify="left").pack(anchor="w", padx=15, pady=(12, 0))
    label(content, f"Ревизия {stats['revision']}", 9, MUTED).pack(anchor="w", padx=15, pady=(1, 9))

    metrics = panel(content)
    metrics.pack(fill="x", padx=15)
    for index, (caption, value) in enumerate((
        ("Корпуса", stats["components"]), ("Секции УГО", stats["symbol_units"]),
        ("Цепи", stats["nets"]), ("Позиции заказа", stats["part_groups"]),
    )):
        tile = panel(metrics, HEADER)
        tile.grid(row=0, column=index, sticky="ew", padx=(0 if index == 0 else 5, 0))
        metrics.columnconfigure(index, weight=1, uniform="metric")
        label(tile, str(value), 16, ACCENT, True).pack(pady=(5, 0))
        label(tile, caption, 9, MUTED).pack(pady=(0, 5))

    mounts = stats["by_mount"]
    label(content, f"SMD {mounts['smd']}   ·   THT {mounts['tht']}   ·   Смешанный монтаж {mounts['mixed']}",
          10, INK).pack(anchor="w", padx=15, pady=10)

    bottom = panel(content)
    bottom.pack(side="bottom", fill="x", padx=15, pady=(8, 12))
    close = ttk.Button(bottom, text="Закрыть", command=window.destroy)
    close.pack(side="right")
    label(bottom, f"Листов {len(stats['sheets'])}", 9, MUTED).pack(side="left")

    table_frame = panel(content)
    table_frame.pack(fill="both", expand=True, padx=15)
    table = ttk.Treeview(table_frame, columns=("sheet", "components", "units", "nets"), show="headings", selectmode="none")
    for key, title, width in (("sheet", "Лист", 270), ("components", "Корпуса", 76),
                              ("units", "Секции", 70), ("nets", "Цепи", 58)):
        anchor = "w" if key == "sheet" else "center"
        table.heading(key, text=title, anchor=anchor)
        table.column(key, width=width, minwidth=width, anchor=anchor, stretch=key == "sheet")
    for sheet in stats["sheets"]:
        table.insert("", "end", values=(sheet["title"], sheet["components"], sheet["symbol_units"], sheet["nets"]))
    scroll = ttk.Scrollbar(table_frame, orient="vertical", command=table.yview)
    table.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    table.pack(fill="both", expand=True)

    window.bind("<Escape>", lambda _: window.destroy())
    window.grab_set()
    close.focus_set()
