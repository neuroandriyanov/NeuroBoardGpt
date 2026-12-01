import tkinter as tk
from tkinter import filedialog, ttk

from neuroboard.theme import MUTED, PAGE, label, panel
from LibGpt.pcb_library.geometry import LibraryError
from SchemGpt.pcb_schematic.app import SheetCanvas, paint_scene

from . import cam
from .export_options import layer_options, object_defaults
from .model import Board
from .view import layer_data
from .viewport import BoardImage


MODES = ("Gerber и сверловка","Gerber · черновик","Только сверловка","Выбранный слой · черновик")
UNITS = {"mm":"Миллиметры","inch":"Дюймы"}
MAPS = {"none":"Без карты","all":"Все отверстия","pth":"Металлизированные","npth":"Неметаллизированные"}
OBJECTS = {"track":"Дорожки","pad":"Площадки","via":"Переходы","zone":"Полигоны","holes":"Отверстия",
           "hole":"Технологические отверстия","silk":"Графика","text":"Надписи"}
DIMENSIONS = {"outline_width_mm":"Толщина контура","mask_expansion_mm":"Раскрытие маски",
              "paste_reduction_mm":"Уменьшение пасты","offset_x_mm":"Смещение X","offset_y_mm":"Смещение Y"}
FABRICATION = {"mask_expansion_mm","paste_reduction_mm","paste_smd_only"}


class CamCanvas(SheetCanvas):
    def __init__(self,parent,zoom_label):
        super().__init__(parent,zoom_label)
        try:
            self.artwork = BoardImage(self)
        except LibraryError:
            self.artwork = None

    def draw(self):
        self.delete("preview")
        if self.scene is None:
            if self.artwork is not None:
                self.artwork.clear()
            return
        w,h = self.winfo_width(),self.winfo_height()
        if min(w,h) < 2:
            return
        scale,(left,top) = self.transform()
        paper = self.create_rectangle(left,top,left+scale*self.scene.width,top+scale*self.scene.height,
                                      fill="#ffffff",outline="#ccd9df",tags="preview")
        self.tag_lower(paper)
        items = self.scene.items
        if self.artwork is not None:
            items = self.artwork.paint(self.scene,scale,left,top,w,h,None,above=paper)
        paint_scene(self,items,scale,left,top,self.scene.colors,tags="preview")
        self.zoom_label.configure(text=f"{self.zoom:.0%}")


class BoardExportDialog:
    def __init__(self, owner):
        self.owner = owner
        self.project,self.doc = owner.summary,owner.doc
        self.names = cam.preview_layers(self.doc)
        self.edits = {}
        self.via_edits = {}
        self.refresh_after = None
        self.sync_after = None
        self.artwork_state = None
        self.artwork = None
        self.loading = False
        self.keys = []
        self.key = "top"
        window = self.window = tk.Toplevel(owner.root,background=PAGE)
        window.title("Экспорт платы")
        window.transient(owner.root)
        window.geometry("1050x725")
        window.minsize(790,615)
        window.bind("<Escape>",lambda _:window.destroy())
        window.bind("<Destroy>",self.close)
        box = panel(window)
        box.pack(fill="both",expand=True,padx=10,pady=10)
        bar = panel(box)
        bar.pack(fill="x",padx=12,pady=(12,8))
        self.mode_menu = ttk.Combobox(bar,values=MODES,state="readonly",width=28)
        self.mode_menu.pack(side="left")
        self.mode_menu.current(0)
        self.layer_menu = ttk.Combobox(bar,state="readonly",width=31)
        self.layer_menu.pack(side="left",padx=(8,0))
        self.format_menu = ttk.Combobox(bar,values=list(cam.GERBER_FORMATS.values()),state="readonly",width=17)
        self.format_menu.set(cam.GERBER_FORMATS[cam.DEFAULT_GERBER_FORMAT])
        self.format_menu.pack(side="left",padx=(8,0))
        self.mode_menu.bind("<<ComboboxSelected>>",self.select)
        self.layer_menu.bind("<<ComboboxSelected>>",self.select)

        footer = panel(box)
        footer.pack(side="bottom",fill="x",padx=12,pady=10)
        ttk.Button(footer,text="Экспорт…",style="Accent.TButton",command=self.export).pack(side="right")
        ttk.Button(footer,text="Применить",command=self.apply).pack(side="right",padx=6)
        self.status = label(footer,"",color=MUTED)
        self.status.pack(side="left")
        zoom = label(footer,"",color=MUTED)
        zoom.pack(side="left",padx=9)

        body = panel(box)
        body.pack(fill="both",expand=True,padx=12)
        side = panel(body)
        side.pack(side="left",fill="y",padx=(0,12))
        self.preview = CamCanvas(body,zoom)
        self.preview.pack(side="right",fill="both",expand=True)
        self.preview.bind("<Control-0>",lambda _:self.preview.fit())
        common = panel(side)
        common.pack(fill="x")
        label(common,"Формат",bold=True).grid(row=0,column=0,columnspan=3,sticky="w",pady=(0,5))
        self.values = {}
        for row,(key,title) in enumerate(DIMENSIONS.items(),1):
            var = self.values[key] = tk.StringVar(window)
            self.field(common,row,title,ttk.Entry(common,textvariable=var,width=8))
            label(common,"мм",color=MUTED).grid(row=row,column=2,sticky="w",padx=(5,0))
        for row,key,title,options in ((6,"units","Единицы",UNITS),(7,"drill_map","Карта сверловки",MAPS)):
            var = self.values[key] = tk.StringVar(window)
            widget = ttk.Combobox(common,values=list(options.values()),textvariable=var,state="readonly",width=15)
            self.field(common,row,title,widget)
        for row,(key,title) in enumerate((("origin","Координаты проекта"),("paste_smd_only","Паста только для SMD"),
                                          ("g54","Включить G54")),8):
            var = self.values[key] = tk.BooleanVar(window)
            ttk.Checkbutton(common,text=title,variable=var).grid(row=row,column=0,columnspan=3,sticky="w",pady=1)
        ttk.Separator(side).pack(fill="x",pady=9)
        self.layer_box = panel(side)
        self.layer_box.pack(fill="x")
        self.via_style = tk.StringVar(window,value="standard")
        self.via_style.trace_add("write",lambda *_:self.layer_controls())
        for var in self.values.values():
            var.trace_add("write",self.queue_preview)
        self.load_values()
        self.select()
        self.sync_after = window.after(450,self.sync)

    @staticmethod
    def field(parent,row,title,widget):
        label(parent,title).grid(row=row,column=0,sticky="w",padx=(0,9),pady=2)
        widget.grid(row=row,column=1,sticky="ew",pady=2)

    def load_values(self):
        self.loading = True
        saved = self.doc.design["export_settings"] | self.doc.design["fabrication"]
        for key,var in self.values.items():
            value = saved[key]
            if key in DIMENSIONS:
                value = f"{value:g}".replace(".",",")
            elif key == "units":
                value = UNITS[value]
            elif key == "drill_map":
                value = MAPS[value]
            elif key == "origin":
                value = value == "project"
            var.set(value)
        self.loading = False

    def select(self, event=None):
        mode = self.mode_menu.current()
        self.format_menu.configure(state="disabled" if mode == 2 else "readonly")
        if event is not None and event.widget is self.layer_menu:
            self.key = self.keys[self.layer_menu.current()]
        if mode == 2:
            keys = list(cam.DRILL_LAYERS)
            fallback = "drill_all"
        elif mode == 3:
            keys = [key for key in self.names if key not in cam.DRILL_LAYERS]
            fallback = "top"
        else:
            keys,fallback = list(self.names),"top"
        if keys != self.keys:
            self.keys = keys
            self.layer_menu.configure(values=[self.names[key] for key in keys])
        self.key = self.key if self.key in keys else fallback
        self.layer_menu.current(keys.index(self.key))
        self.layer_controls()
        self.queue_preview()

    def set_layer(self, key, value, object_type=False):
        edit = self.edits.setdefault(self.key,{})
        if object_type:
            edit.setdefault("objects",{})[key] = value
        else:
            edit[key] = value
        self.queue_preview()
        if key == "mirror":
            self.layer_controls()

    def set_tenting(self, side, closed):
        key = self.via_style.get()
        current = self.via_edits.get(key,self.doc.design["via_styles"][key]["tented"])
        both = current.copy() if isinstance(current,dict) else dict.fromkeys(("top","bottom"),current)
        both[side] = closed
        self.via_edits[key] = both if both["top"] != both["bottom"] else closed
        self.queue_preview()

    def layer_controls(self):
        for child in self.layer_box.winfo_children():
            child.destroy()
        key = self.key
        if key in cam.DRILL_LAYERS:
            return
        config = layer_options(self.doc.design["export_settings"],key)
        edit = self.edits.get(key,{})
        config = config | edit | {"objects":config["objects"] | edit.get("objects",{})}
        draft = self.mode_menu.current() in (1,3)
        mask = key in ("mask_top","mask_bottom")
        label(self.layer_box,"Выбранный слой",bold=True).pack(anchor="w",pady=(0,3))
        controls = []

        def checkbox(text, value, on_change, enabled=True):
            var = tk.BooleanVar(self.window,value=value)
            controls.append(var)
            widget = ttk.Checkbutton(self.layer_box,text=text,variable=var,command=lambda:on_change(var.get()))
            if not enabled:
                widget.state(["disabled"])
            widget.pack(anchor="w")

        for obj,value in config["objects"].items():
            safe = key not in self.doc.layers and not (mask and obj == "pad")
            initial = value if draft or safe else object_defaults(key)[obj]
            checkbox(OBJECTS[obj],initial,lambda flag,obj=obj:self.set_layer(obj,flag,True),draft or safe)
        if mask:
            side = key.split("_")[1]
            styles = self.doc.design["via_styles"]
            style = self.via_style.get()
            if style not in styles:
                self.via_style.set("standard")
                return
            via_line = panel(self.layer_box)
            via_line.pack(fill="x",pady=(2,0))
            label(via_line,"Стиль перехода").pack(side="left",padx=(0,6))
            ttk.Combobox(via_line,textvariable=self.via_style,values=list(styles),state="readonly",
                         width=11).pack(side="left")
            setting = self.via_edits.get(style,styles[style]["tented"])
            checkbox("Закрыть переходы маской",setting[side] if isinstance(setting,dict) else setting,
                     lambda flag:self.set_tenting(side,flag))
        checkbox("Зеркало слоя",config["mirror"] if draft else False,lambda f:self.set_layer("mirror",f),draft)
        if key in ("silk_top","silk_bottom"):
            checkbox("Отразить текст",config["mirror_text"],lambda f:self.set_layer("mirror_text",f),
                     draft and config["mirror"])
        self.controls = controls

    def changes(self):
        settings,fab = {},{}
        for key,var in self.values.items():
            val = var.get()
            if key in DIMENSIONS:
                try:
                    val = float(val.strip().replace(",","."))
                except ValueError as err:
                    raise LibraryError(f"{DIMENSIONS[key]}: укажите число.") from err
            elif key == "units":
                val = next(k for k,name in UNITS.items() if val == name)
            elif key == "drill_map":
                val = next(k for k,name in MAPS.items() if val == name)
            elif key == "origin":
                val = "project" if val else "board"
            field = "fabrication" if key in FABRICATION else "export_settings"
            if val != self.doc.design[field][key]:
                (fab if field == "fabrication" else settings)[key] = val
        if self.edits:
            settings["layers"] = self.edits
        via = {style:{"tented":value} for style,value in self.via_edits.items()
               if value != self.doc.design["via_styles"][style]["tented"]}
        return {key:values for key,values in (("export_settings",settings),("fabrication",fab),("via_styles",via)) if values}

    def queue_preview(self,*_):
        if self.loading:
            return
        if self.refresh_after is not None:
            self.window.after_cancel(self.refresh_after)
        self.status.configure(text="Подготовка предпросмотра…")
        self.refresh_after = self.window.after(200,self.refresh)

    def refresh(self):
        scheduled,self.refresh_after = self.refresh_after,None
        if scheduled is not None:
            self.window.after_cancel(scheduled)
        production = self.mode_menu.current() in (0,2)
        try:
            changes = self.changes()
            if self.owner.summary["id"] == self.project["id"] and self.owner.summary["revision"] != self.project["revision"]:
                if changes:
                    raise LibraryError("Плата обновилась. Откройте экспорт заново для этой ревизии.")
            doc = Board(self.owner.store.merged(self.doc,changes),self.doc.cards) if changes else self.doc
            compact_zones = self.preview.artwork is not None
            if self.key != "outline" and self.key not in cam.DRILL_LAYERS:
                state = (self.project["revision"],doc.design["fabrication"],doc.design["via_styles"])
                if state != self.artwork_state:
                    self.artwork = layer_data(doc,include_zone_faces=not compact_zones)
                    self.artwork_state = state
            # CAM controls affect formatting, mask openings and paste. The copper fill uses the saved board.
            self.preview.scene,count = cam.preview_scene(doc,self.key,data=self.artwork,production=production,
                                                         compact_zones=compact_zones,zone_source=self.doc)
        except (ValueError,OSError) as err:
            self.status.configure(text=str(err))
            return False
        self.preview.draw()
        settings = doc.design["export_settings"]
        origin = "Начало проекта" if settings["origin"] == "project" else (
            f"X {settings['offset_x_mm']:g}   Y {settings['offset_y_mm']:g} мм")
        self.status.configure(text=origin if count else f"{origin}  ·  Нет объектов")
        return True

    def sync(self):
        project = self.owner.summary
        if project["id"] == self.project["id"] and project["revision"] != self.project["revision"]:
            try:
                dirty = bool(self.changes())
            except ValueError:
                dirty = True
            if not dirty:
                self.reload(project,self.owner.doc)
            else:
                self.status.configure(text="Плата обновилась. Откройте экспорт заново для этой ревизии.")
        self.sync_after = self.window.after(450,self.sync)

    def close(self,event):
        if event.widget is self.window:
            for scheduled in (self.refresh_after,self.sync_after):
                if scheduled is not None:
                    self.window.after_cancel(scheduled)

    def reload(self,project,doc):
        self.project,self.doc = project,doc
        self.names = cam.preview_layers(doc)
        self.keys = []
        self.edits.clear()
        self.via_edits.clear()
        self.load_values()
        self.select()

    def apply(self):
        if not self.refresh():
            return False
        changes = self.changes()
        if changes:
            saved = self.owner.perform(lambda:self.owner.store.edit_board(
                self.project["id"],self.project["revision"],changes,preview=False))
            if not saved:
                return False
            self.reload(*self.owner.store.document(self.project["id"]))
        return True

    def export(self):
        if not self.refresh():
            return
        target = filedialog.asksaveasfilename(parent=self.window,defaultextension=".zip",filetypes=[("Архив ZIP","*.zip")],
                                             initialfile=self.project["title"]+".zip")
        if not target or not self.apply():
            return
        args = {"project_id":self.project["id"],"expected_revision":self.project["revision"],
                "path":target,"overwrite":True}
        mode = self.mode_menu.current()
        if mode == 2:
            result = self.owner.perform(lambda:cam.export_drill(self.owner.store,**args,group=self.key.removeprefix("drill_")))
        else:
            if mode == 3:
                args.update(layers=[self.key],include_drill=False)
            gerber_format = tuple(cam.GERBER_FORMATS)[self.format_menu.current()]
            result = self.owner.perform(lambda:cam.export_gerber(
                self.owner.store,**args,draft=mode in (1,3),gerber_format=gerber_format))
        if result:
            self.window.destroy()
