import json
import tkinter as tk
from tkinter import ttk

from neuroboard.theme import FIELD, INK, MUTED, PAGE, label, panel
from LibGpt.pcb_library.geometry import LibraryError

from .export_dialog import CamCanvas
from .model import ZONE_THERMAL
from .view import board_scene
from .zones import zone_summary


BOUNDARIES = {"По контуру платы":"board","Свой контур":"manual"}
CONNECTIONS = {"Спицы":"thermal","Сплошное":"solid","Без контакта":"none"}
DIMENSIONS = (
    ("clearance_mm","До чужой меди"), ("track_clearance_mm","До чужих дорожек"),
    ("edge_clearance_mm","От края платы"), ("cutout_clearance_mm","От вырезов"),
    ("keepout_clearance_mm","От зон запрета"), ("min_width_mm","Минимальная ширина"),
    ("corner_radius_mm","Радиус подрезки"), ("min_area_mm2","Площадь островка, мм²"),
)
THERMAL = (("gap_mm","Зазор, мм"),("spoke_width_mm","Ширина спицы, мм"),
           ("spokes","Число спиц"),("min_spokes","Минимум спиц"),("angle","Угол, °"))
OVERRIDES = ("thermal_by_kind","connections","via_connections","keepout_clearances_mm")


class BoardZoneDialog:
    def __init__(self, owner):
        self.owner = owner
        self.project_id = owner.summary["id"]
        self.draft = None
        self.pending_delete = None
        self.values = {}
        self.window = tk.Toplevel(owner.root,background=PAGE)
        self.window.title("Медные полигоны")
        self.window.transient(owner.root)
        ww, hh = owner.root.winfo_screenwidth(), owner.root.winfo_screenheight()
        self.window.geometry(f"{min(1110,ww-32)}x{min(750,hh-64)}")
        self.window.minsize(815,565)
        self.window.bind("<Escape>",lambda _:self.window.destroy())

        body = panel(self.window,PAGE)
        body.pack(fill="both",expand=True,padx=10,pady=10)
        sidebar = panel(body,width=225)
        sidebar.pack(side="left",fill="y",padx=(0,10))
        sidebar.pack_propagate(False)
        label(sidebar,"Полигоны",11,INK,True).pack(anchor="w",padx=10,pady=(9,5))
        self.tree = ttk.Treeview(sidebar,columns=("layer",),show="tree headings",selectmode="browse")
        self.tree.heading("#0",text="ID и цепь")
        self.tree.heading("layer",text="Слой")
        self.tree.column("#0",width=148,minwidth=100)
        self.tree.column("layer",width=66,minwidth=54,stretch=False)
        self.tree.pack(fill="both",expand=True,padx=6)
        self.tree.bind("<<TreeviewSelect>>",self.select_zone)
        bar = panel(sidebar)
        bar.pack(fill="x",padx=6,pady=6)
        ttk.Button(bar,text="Добавить",style="Toolbar.TButton",command=self.new_zone).pack(side="left")
        ttk.Button(bar,text="Удалить",style="Toolbar.TButton",command=self.remove_zone).pack(side="right")
        ttk.Button(sidebar,text="Обновить",command=self.reload).pack(fill="x",padx=6,pady=(0,6))

        right = panel(body)
        right.pack(side="left",fill="both",expand=True)
        fields = panel(right)
        fields.pack(fill="x",padx=9,pady=(8,4))
        fields.columnconfigure(3,weight=1)
        self.name_entry = self.field(fields,0,0,"id","ID",width=14)
        self.net_menu = self.field(fields,0,1,"net","Цепь",choices=())
        self.layer_menu = self.field(fields,1,0,"layer","Слой",choices=())
        self.field(fields,1,1,"priority","Приоритет",width=8)
        self.net_menu.bind("<<ComboboxSelected>>",lambda _:self.update_layers())

        tabs = ttk.Notebook(right)
        tabs.pack(fill="x",padx=9,pady=(2,6))
        area, gaps, join, custom = (panel(tabs) for _ in range(4))
        for page, title in ((area,"Граница"),(gaps,"Отступы и подрезка"),(join,"Термобарьеры"),(custom,"Переопределения")):
            tabs.add(page,text=title)
        area.columnconfigure(3,weight=1)
        self.field(area,0,0,"outline_mode","Форма",choices=BOUNDARIES,width=19)
        self.field(area,0,1,"region_point","Точка области",width=13)
        ttk.Button(area,text="Указать на плате",style="Toolbar.TButton",command=self.pick_region).grid(
            row=0,column=4,sticky="e",padx=6)
        label(area,"Вершины или контур JSON",9,MUTED).grid(row=1,column=0,columnspan=5,sticky="w",padx=6)
        self.outline = self.text_field(area,2,5)

        for index,(key,title) in enumerate(DIMENSIONS):
            self.field(gaps,index//2,index%2,key,title,width=8)
        self.keep_islands = tk.BooleanVar(self.window)
        ttk.Checkbutton(gaps,text="Сохранять неподключённые островки",variable=self.keep_islands).grid(
            row=4,column=0,columnspan=4,sticky="w",padx=6,pady=(1,4))

        self.field(join,0,0,"mode","Подключение",choices=CONNECTIONS,width=13)
        for index,(key,title) in enumerate(THERMAL,1):
            self.field(join,index//2,index%2,key,title,width=8)

        label(custom,"JSON с настройками типов контактов, отдельных выводов, переходов и запретов",
              9,MUTED).grid(row=0,column=0,sticky="w",padx=6)
        self.custom = self.text_field(custom,1,1)
        self.custom.configure(height=5)

        footer = panel(right)
        footer.pack(side="bottom",fill="x",padx=9,pady=(5,8))
        ttk.Button(footer,text="Предпросмотр",command=self.preview_form).pack(side="left")
        self.apply_button = ttk.Button(footer,text="Применить",style="Accent.TButton",state="disabled",
                                       command=self.apply)
        self.apply_button.pack(side="left",padx=5)
        zoom = label(footer,"",9,MUTED)
        zoom.pack(side="right",padx=4)
        self.status = label(right,"",9,MUTED,anchor="w",justify="left",wraplength=625)
        self.status.pack(side="bottom",fill="x",padx=9)
        self.preview = CamCanvas(right,zoom)
        self.preview.pack(fill="both",expand=True,padx=9)
        self.preview.bind("<Control-0>",lambda _:self.preview.fit())
        self.reload((owner.workspace_view.get("zone_context") or {}).get("zone_id"))

    def field(self, parent, row, group, name, title, *, choices=None, width=15):
        position = group*2
        label(parent,title,9,MUTED).grid(row=row,column=position,sticky="w",padx=6,pady=2)
        var = self.values[name] = tk.StringVar(self.window)
        if choices is None:
            widget = ttk.Entry(parent,textvariable=var,width=width)
        else:
            widget = ttk.Combobox(parent,textvariable=var,values=list(choices),state="readonly",width=width)
        widget.grid(row=row,column=position+1,sticky="ew",padx=(0,7),pady=2)
        return widget

    def text_field(self, parent, row, span):
        widget = tk.Text(parent,height=2,width=20,background=FIELD,foreground=INK,wrap="word",undo=True)
        widget.grid(row=row,column=0,columnspan=span,sticky="ew",padx=6,pady=(2,5))
        return widget

    @staticmethod
    def put_text(widget, value):
        widget.delete("1.0","end")
        if value:
            widget.insert("1.0",json.dumps(value,ensure_ascii=False,indent=2))

    def invalidate(self):
        self.draft = None
        self.pending_delete = None
        self.apply_button.configure(state="disabled")
        self.preview.mark_at = None

    def reload(self, selected=None):
        self.doc = self.owner.doc
        self.revision = self.owner.summary["revision"]
        self.net_menu.configure(values=sorted(self.doc.nets))
        self.tree.delete(*self.tree.get_children())
        for key, zone in self.doc.design["zones"].items():
            self.tree.insert("","end",iid=key,text=f"{key} · {zone['net']}",values=(zone["layer"],))
        if selected and self.tree.exists(selected):
            self.tree.selection_set(selected)
            self.fill_form(selected,self.doc.design["zones"][selected])
        elif self.tree.get_children():
            name = self.tree.get_children()[0]
            self.tree.selection_set(name)
            self.fill_form(name,self.doc.design["zones"][name])
        else:
            self.new_zone()

    def observe(self, summary):
        if summary is None or summary["id"] != self.project_id:
            self.window.destroy()
        elif summary["revision"] != self.revision:
            self.invalidate()
            self.status.configure(text="Ревизия платы изменилась. Нажмите «Обновить» перед новой правкой.")

    def select_zone(self, _):
        selected = self.tree.selection()
        if selected and selected[0] != self.values["id"].get():
            zone = self.doc.design["zones"][selected[0]]
            self.fill_form(selected[0],zone)
            self.publish_region(zone["region_point"])

    def new_zone(self):
        self.tree.selection_remove(self.tree.selection())
        name = next(f"zone{i}" for i in range(1,len(self.doc.design["zones"])+2) if not self.tree.exists(f"zone{i}"))
        self.fill_form(name,{})

    def update_layers(self):
        net = self.values["net"].get()
        layers = self.doc.rule(net)["layers"] if net in self.doc.nets else list(self.doc.layers)
        self.layer_menu.configure(values=layers)
        if self.values["layer"].get() not in layers:
            self.values["layer"].set(layers[0] if layers else "")

    def fill_form(self, name, zone):
        self.invalidate()
        self.name_entry.configure(state="readonly" if zone else "normal")
        self.values["id"].set(name)
        self.values["net"].set(zone.get("net",next(iter(sorted(self.doc.nets)),"")))
        self.values["layer"].set(zone.get("layer",next(iter(self.doc.layers))))
        self.update_layers()
        self.values["priority"].set(zone.get("priority",0))
        form = zone.get("outline_mode","board")
        self.values["outline_mode"].set(next(title for title, value in BOUNDARIES.items() if value==form))
        xy = zone.get("region_point")
        self.values["region_point"].set("" if xy is None else f"{xy[0]:g} {xy[1]:g}")
        self.put_text(self.outline,zone.get("outline") if form == "manual" else None)
        for key, _ in DIMENSIONS:
            default = self.doc.design["fabrication"]["min_trace_width_mm"] if key=="min_width_mm" else .05 if key=="min_area_mm2" else 0
            self.values[key].set(f"{zone.get(key,default):g}")
        cfg = zone.get("thermal",{**ZONE_THERMAL,
                       "spoke_width_mm":max(ZONE_THERMAL["spoke_width_mm"],self.doc.design["fabrication"]["min_trace_width_mm"])})
        self.values["mode"].set(next(title for title,value in CONNECTIONS.items() if value==cfg["mode"]))
        for key, _ in THERMAL:
            self.values[key].set(cfg.get(key,""))
        self.keep_islands.set(zone.get("keep_islands",False))
        self.put_text(self.custom,{key:zone[key] for key in OVERRIDES if zone.get(key)})
        self.status.configure(text=f"Ревизия {self.revision}")
        self.draw(self.doc)

    def draw(self, board):
        layer = self.values["layer"].get()
        self.preview.scene = board_scene(board,layers=[layer,"outline","keepouts"],inspectable=False)
        self.preview.draw()

    def pick_region(self):
        self.draw(self.doc)
        self.status.configure(text="Щёлкните внутри нужной области. Координаты будут взяты с платы.")
        self.preview.mark_at = self.region_picked

    def region_picked(self, x, y):
        ox,oy = self.preview.scene.origin
        point = round(ox+x,4), round(oy-y,4)
        self.values["region_point"].set(f"{point[0]:.4f} {point[1]:.4f}")
        self.invalidate()
        self.publish_region(point)
        self.status.configure(text="Точка области выбрана. Рассчитайте предпросмотр.")

    def publish_region(self, point):
        fields = {"zone_id":self.values["id"].get().strip(),"layer":self.values["layer"].get(),
                  "net":self.values["net"].get(),"region_point":point}
        if all(fields[name] for name in ("zone_id","layer","net")):
            self.owner.perform(lambda:self.owner.store.set_board_view(self.project_id,zone_context=fields),sync=False)

    def form_changes(self):
        values = {key:var.get().strip() for key,var in self.values.items()}
        mode = BOUNDARIES[values["outline_mode"]]
        zone = {"net":values["net"],"layer":values["layer"],"priority":int(values["priority"]),"outline_mode":mode,
                "keep_islands":self.keep_islands.get(),"region_point":None}
        if mode == "manual":
            zone["outline"] = json.loads(self.outline.get("1.0","end"))
        point = values["region_point"].split()
        if point:
            zone["region_point"] = [float(value.replace(",",".")) for value in point]
        zone.update({key:float(values[key].replace(",",".")) for key,_ in DIMENSIONS})
        zone["thermal"] = {"mode":CONNECTIONS[values["mode"]]}
        for key,_ in THERMAL:
            if values[key]:
                zone["thermal"][key] = (int(values[key]) if key in ("spokes","min_spokes")
                                        else float(values[key].replace(",",".")))
        raw = self.custom.get("1.0","end").strip()
        extra = json.loads(raw) if raw else {}
        if not isinstance(extra,dict) or extra.keys()-{*OVERRIDES,"keepouts"}:
            raise LibraryError("Переопределения принимают thermal_by_kind, connections, via_connections, keepout_clearances_mm и keepouts.")
        changes = {"zones":{values["id"]:zone}}
        if "keepouts" in extra:
            changes["keepouts"] = extra.pop("keepouts")
        zone.update(extra)
        return changes

    def preview_form(self):
        self.invalidate()
        changes = self.owner.perform(self.form_changes,sync=False)
        if changes is not None:
            self.calculate(changes,self.values["id"].get().strip())

    def remove_zone(self):
        selected = self.tree.selection()
        if selected:
            self.invalidate()
            self.pending_delete = selected[0]
            self.calculate({"zones":{selected[0]:None}},selected[0])

    def calculate(self, changes, name):
        result = self.owner.perform(lambda:self.owner.store.zone_draft(self.project_id,self.revision,changes),sync=False)
        if result is None:
            return
        draft, report = result
        self.draw(draft)
        info = zone_summary(draft,with_details=True,zone_ids={name}).get(name)
        summary = (f"Ошибок {report['errors']} · предупреждений {report['warnings']} · "
                   f"не разведено {report['unrouted']}")
        if info is not None:
            self.publish_region(draft.design["zones"][name]["region_point"])
            summary = (f"{info['area_mm2']:.2f} мм² · островков {info['islands']} · "
                       f"отброшено {len(info['dropped_islands'])} · {summary}")
            measured = [(title,info["clearances"][key]["actual_mm"])
                        for key,title in (("edge","край"),("track","дорожка"),("keepout","запрет"))]
            available = [f"{title} {gap:.3f}" for title, gap in measured if gap is not None]
            if available:
                summary += "\nМин. расстояния, мм · " + " · ".join(available)
            contacts = [row for row in info["contacts"] if row["mode"] == "thermal"]
            if contacts:
                number = sum(row["spokes_actual"] for row in contacts)
                summary += f"\nТермобарьеры {len(contacts)} · спиц полной ширины {number}"
            issues = (entry for entry in report["issues"] if name in entry["objects"])
            issue = min(issues,key=lambda entry:entry["level"] != "error",default=None)
            if issue is not None:
                summary += "\n"+issue["message"]
                if at := issue.get("at"):
                    summary += f" · X {at[0]:.3f}, Y {at[1]:.3f}"
        else:
            summary = f"Удаление {name} · {summary}"
        self.status.configure(text=summary)
        self.draft = changes
        self.apply_button.configure(state="normal")

    def apply(self):
        if self.draft is None:
            return
        changes = ({"zones":{self.pending_delete:None}} if self.pending_delete is not None
                   else self.owner.perform(self.form_changes,sync=False))
        if changes is None or changes != self.draft:
            self.invalidate()
            self.status.configure(text="Параметры изменились. Повторите предпросмотр.")
            return
        result = self.owner.perform(lambda:self.owner.store.edit_board(self.project_id,self.revision,changes,preview=False))
        if result is not None:
            self.reload(self.values["id"].get())
