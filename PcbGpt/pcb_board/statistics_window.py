import tkinter as tk
from tkinter import font, ttk

from neuroboard.theme import ACCENT, DIVIDER, INK, MUTED, PAGE, label, panel

from .statistics import board_statistics, sort_drills


class BoardStatisticsWindow:
    def __init__(self, root, close, set_sort):
        self.window = tk.Toplevel(root,background=PAGE)
        self.window.withdraw()
        self.window.transient(root)
        self.window.title("Информация о плате")
        self.window.protocol("WM_DELETE_WINDOW",close)
        self.window.bind("<Escape>",lambda _: close())
        self.snapshot = None
        self.request = None
        self.rows = []
        self.sort = None
        self.set_sort = set_sort
        self.values = {}

        header = panel(self.window)
        header.pack(fill="x")
        self.title = label(header,"",14,INK,True)
        self.title.pack(side="left",padx=(16,12),pady=12)
        self.revision = label(header,"",10,MUTED)
        self.revision.pack(side="left")
        ttk.Button(header,text="Закрыть",command=close).pack(side="right",padx=12,pady=6)

        content = panel(self.window,PAGE)
        content.pack(fill="both",expand=True,padx=12,pady=12)
        counts = panel(content,width=212)
        counts.pack(side="left",fill="y",padx=(0,10))
        counts.pack_propagate(False)
        self.section(counts,"Компоненты",(("components.total","Всего"),("components.placed","Размещено"),
                     ("components.smd","Поверхностные (SMD)"),("components.tht","Сквозные (THT)"),
                     ("components.mixed","Смешанные")))
        self.section(counts,"Площадки пайки",(("solder_pads.total","Всего"),("solder_pads.smd","Поверхностные"),
                     ("solder_pads.tht","Сквозные")))
        self.section(counts,None,(("nets","Цепи"),("vias","Переходы")))

        drill = panel(content)
        drill.pack(side="left",fill="both",expand=True)
        caption = panel(drill)
        caption.pack(fill="x",padx=12,pady=(9,5))
        label(caption,"Сверловка",12,INK,True).pack(side="left")
        self.drill_total = label(caption,"",10,ACCENT)
        self.drill_total.pack(side="right")
        self.drill_note = label(drill,"",9,MUTED,anchor="w",wraplength=475,justify="left")
        self.drill_note.pack(side="bottom",fill="x",padx=12,pady=8)

        table = panel(drill)
        table.pack(fill="both",expand=True,padx=(5,0))
        self.drill_labels = {"diameter_mm":"Диаметр, мм","total":"Всего","tht":"Под выводы",
                             "vias":"Переходы","nonplated":"Без металлизации","slots":"Пазы"}
        self.drills = ttk.Treeview(table,columns=tuple(self.drill_labels),show="headings",selectmode="none")
        heading_font = font.Font(root=root,font=ttk.Style(root).lookup("Treeview.Heading","font"))
        for key, text in self.drill_labels.items():
            width = heading_font.measure(f"{text} ▼")+24
            self.drills.heading(key,text=text,command=lambda key=key: self.change_sort(key))
            self.drills.column(key,width=width,minwidth=width,anchor="center")
        scroll = ttk.Scrollbar(table,orient="vertical",command=self.drills.yview)
        self.drills.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        self.drills.pack(side="left",fill="both",expand=True)
        self.window.update_idletasks()
        min_width = max(752,self.window.winfo_reqwidth())
        self.window.minsize(min_width,420)
        self.window.geometry(f"{max(840,min_width)}x{min(608,root.winfo_screenheight()-85)}")

    def section(self, parent, title, rows):
        body = panel(parent)
        body.pack(fill="x",padx=12,pady=(8,6))
        body.columnconfigure(0,weight=1)
        if title:
            label(body,title,11,INK,True).grid(row=0,column=0,columnspan=2,sticky="w",pady=(0,4))
        for row,(key,text) in enumerate(rows,1):
            label(body,text,10,MUTED).grid(row=row,column=0,sticky="w",pady=2)
            amount = self.values[key] = label(body,"",10,INK,True)
            amount.grid(row=row,column=1,sticky="e",padx=(5,0))
        panel(parent,DIVIDER,height=1).pack(fill="x",padx=11)

    def change_sort(self, column):
        current, descending = self.sort
        self.set_sort(column, current == column and not descending)

    def sync(self, summary, board, state):
        snapshot = summary["id"],summary["revision"]
        changed = self.snapshot != snapshot
        if changed:
            self.snapshot = snapshot
            stats = board_statistics(board)
            self.title.configure(text=summary["title"])
            self.revision.configure(text=f"Ревизия {summary['revision']}")
            for key, widget in self.values.items():
                field, _, subfield = key.partition(".")
                widget.configure(text=stats[field][subfield] if subfield else stats[field])

            drills = stats["drills"]
            self.rows = drills["by_diameter"]
            self.drill_total.configure(text=f"Всего {drills['total']} · Типоразмеров {drills['diameter_count']}")
            notes = []
            if not drills["total"]:
                notes.append("Отверстий пока нет.")
            if drills["slots"]:
                notes.append(f"Пазы входят в общий итог ({drills['slots']}). Для них указана ширина.")
            if stats["components"]["unplaced"]:
                notes.append("Площадки и отверстия рассчитаны для размещённых компонентов.")
            self.drill_note.configure(text=" ".join(notes))
        sort = state["sort_by"], state["descending"]
        if changed or sort != self.sort:
            self.sort = sort
            column, descending = sort
            arrow = " ▼" if descending else " ▲"
            for key, label_text in self.drill_labels.items():
                self.drills.heading(key,text=label_text + (arrow if key == column else ""))
            self.drills.delete(*self.drills.get_children())
            for row in sort_drills(self.rows,column,descending):
                diameter = f"{row['diameter_mm']:.6f}".rstrip("0").rstrip(".").replace(".",",")
                self.drills.insert("","end",values=(diameter,row["total"],row["tht"],row["vias"],
                                                   row["nonplated"],row["slots"]))
        request = state["request"]
        if self.request != request:
            self.request = request
            self.window.deiconify()
            self.window.lift()
