from datetime import datetime
from math import ceil, dist, floor
from pathlib import Path
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from uuid import uuid4

from neuroboard.theme import ACCENT, FIELD, HEADER, INK, MUTED, PAGE, label, panel, styles, workspace_header
from LibGpt.pcb_library.geometry import LibraryError
from SchemGpt.pcb_schematic.app import Editor, SheetCanvas, paint_scene
from SchemGpt.pcb_schematic.drawing import Scene

from . import cam
from .checks import inspect
from .contact_dialog import BoardContactDialog
from .export_dialog import BoardExportDialog
from .model import GRID_STEPS, metric, xy
from .probe import BoardProbe, measure
from .silkscreen import layout_silkscreen
from .statistics_window import BoardStatisticsWindow
from .store import COMPONENT_QUERY_LIMIT, FILE_EXT, SchematicSourceUnavailable
from .view import (BASE_PALETTE, DEFAULT_VIEW, LAYER_NAMES, board_scene, component_highlight, component_scene,
                   draw_geometry, snapshot, view_layers)
from .viewport import BoardImage
from .window3d import Board3DWindow
from .zone_dialog import BoardZoneDialog


FILES = [("Плата PCB","*"+FILE_EXT)]
HANDOFF = [("Схема PCB","*.pcbsch"), ("Связи платы","*.pcb-net.json")]
CUSTOM_GRID = "Свой шаг…"
MEASURE_COLOR = "#f8dd9b"


class BoardCanvas(SheetCanvas):
    grid = .159
    grid_visible = True

    def __init__(self, parent, zoom_label, *, on_left_click=None):
        super().__init__(parent, zoom_label)
        self.configure(background=BASE_PALETTE["paper"])
        self.probe_mode = None
        self.probe = None
        self.anchor = self.locked = None
        self.pointer = self.overlay_key = None
        self.overlay_scene = self.overlay_gap = None
        self.component_ref = None
        self.component_color = None
        self.component_bounds = None
        self.component_pads = ()
        self.component_reveal = False
        self.contact_context = None
        self.left_press = None
        self.on_left_click = on_left_click
        self.board_labels = []
        self.draw_after = self.detail_after = None
        try:
            self.artwork, self.highlight = BoardImage(self), BoardImage(self)
        except LibraryError:
            self.artwork = self.highlight = None
        self.bind("<Motion>",self.probe_motion)
        self.bind("<Leave>",self.probe_leave)
        self.bind("<ButtonRelease-1>",self.release_left,add=True)
        self.bind("<Destroy>",lambda _: self.cancel_draw(),add=True)

    def set_scene(self, scene):
        self.scene = scene
        self.probe = None
        self.anchor = self.locked = None
        self.overlay_key = self.overlay_scene = self.overlay_gap = None
        self.board_labels = [] if scene is None else [row for row in scene.items if row[0] == "text"]
        self.cache_component_geometry()
        self.draw()

    def cache_component_geometry(self):
        self.component_bounds = None
        self.component_pads = ()
        if self.scene is None or self.component_ref is None:
            return
        layers, boxes = self.scene.probe_data[:2]
        self.component_bounds = boxes.get(self.component_ref)
        key = "pad", self.component_ref
        self.component_pads = tuple({shape.key:shape for shapes in layers.values() for shape in shapes
                                     if shape.key[:2] == key}.values())

    def select_component(self, highlight, *, reveal=False):
        ref, color = (highlight["ref"], highlight["color"]) if highlight is not None else (None, None)
        changed = self.component_ref != ref
        recolored = self.component_color != color
        self.component_color = color
        if changed:
            self.component_ref = ref
            self.component_reveal = False
            self.cache_component_geometry()
        if reveal and self.component_bounds is not None:
            self.component_reveal = True
        if self.reveal_selected_component():
            self.request_draw()
        elif changed or recolored or reveal:
            self.draw_component_highlight()

    def component_frame(self, scale, left, top):
        ox, oy = self.scene.origin
        x0, y0, x1, y1 = self.component_bounds
        return (left+(x0-ox)*scale,top+(oy-y1)*scale,left+(x1-ox)*scale,top+(oy-y0)*scale)

    def reveal_selected_component(self):
        if not self.component_reveal or self.component_bounds is None:
            return False
        w,h = self.winfo_width(), self.winfo_height()
        if min(w,h) <= 1:
            return False
        self.component_reveal = False
        scale,(left,top) = self.transform()
        x0,y0,x1,y1 = self.component_frame(scale,left,top)
        if x0 >= 12 and x1 <= w-12 and y0 >= 26 and y1 <= h-12:
            return False
        self.pan = self.pan[0]+(w-x0-x1)/2, self.pan[1]+(h-y0-y1)/2
        self.notify_view()
        return True

    def draw_component_highlight(self):
        self.draw_contact_marker()
        tag = "component_highlight"
        self.delete(tag)
        if self.component_bounds is None:
            return
        scale,(left,top) = self.transform()
        ox,oy = self.scene.origin
        x0,y0,x1,y1 = self.component_frame(scale,left,top)
        accent = self.component_color
        self.create_rectangle(x0-5,y0-5,x1+5,y1+5,outline=accent,width=2,tags=tag)
        for shape in self.component_pads:
            if shape.panel:
                points = [v for x,y in shape.points for v in (left+(x-ox)*scale,top+(oy-y)*scale)]
                self.create_polygon(points,fill="",outline=accent,width=2,tags=tag)
            else:
                x,y = shape.points[0]
                px,py,radius = left+(x-ox)*scale,top+(oy-y)*scale,shape.radius*scale
                self.create_oval(px-radius,py-radius,px+radius,py+radius,outline=accent,width=2,tags=tag)
        caption = self.create_text((x0+x1)/2,y0-9,text=self.component_ref,fill=accent,anchor="s",
                                   font=("Segoe UI",10,"bold"),tags=tag)
        x0,y0,x1,y1 = self.bbox(caption)
        back = self.create_rectangle(x0-4,y0-2,x1+4,y1+2,fill=HEADER,outline="",tags=tag)
        self.tag_lower(back,caption)
        self.tag_raise("probe_label")

    def draw_contact_marker(self):
        tag = "contact_marker"
        self.delete(tag)
        if self.scene is None or self.contact_context is None:
            return
        scale, (left, top) = self.transform()
        ox, oy = self.scene.origin
        x, y = self.contact_context["at"]
        px, py = left + (x - ox) * scale, top + (oy - y) * scale
        self.create_oval(px - 12, py - 12, px + 12, py + 12, outline="#ffaa74", width=2, tags=tag)
        self.create_line(px - 5, py, px + 5, py, fill="#ffaa74", width=2, tags=tag)
        self.create_line(px, py - 5, px, py + 5, fill="#ffaa74", width=2, tags=tag)

    def set_probe_mode(self, mode):
        self.probe_mode = mode
        self.anchor = self.locked = None
        self.configure(cursor="crosshair" if mode else "")
        self.draw_outline_dimensions()
        self.update_probe(force=True)

    def get_probe(self):
        if self.probe is None and self.scene is not None:
            self.probe = BoardProbe(*self.scene.probe_data)
        return self.probe

    def probe_point(self):
        scale,(left,top) = self.transform()
        ox,oy = self.scene.origin
        x,y = self.pointer
        return (ox+(x-left)/scale,oy-(y-top)/scale),min(6,8/scale)

    def probe_motion(self,event):
        self.pointer = (event.x,event.y)
        if self.probe_mode and self.detail_after is None:
            self.update_probe()

    def probe_leave(self,_):
        self.pointer = None
        if self.probe_mode:
            self.update_probe()

    def start_pan(self,event):
        self.left_press = (event.x,event.y) if event.num == 1 else None
        if self.probe_mode != "measure" or event.num != 1 or self.scene is None:
            return super().start_pan(event)
        self.focus_set()
        self.drag = None
        self.pointer = (event.x,event.y)
        point,tolerance = self.probe_point()
        item = self.get_probe().pick(point,tolerance,"measure")
        if self.locked is not None or item is None or self.anchor is item:
            self.anchor,self.locked = None,None
        elif self.anchor is None:
            self.anchor = item
        else:
            self.locked = item
        self.update_probe()
        return "break"

    def move_pan(self,event):
        if self.left_press is not None and dist(self.left_press,(event.x,event.y)) > 4:
            self.left_press = None
        super().move_pan(event)

    def release_left(self,event):
        press, self.left_press = self.left_press, None
        if press is not None and self.on_left_click is not None and dist(press,(event.x,event.y)) <= 4:
            self.on_left_click()

    def double_click(self,event):
        if self.probe_mode == "measure":
            return "break"
        return super().double_click(event)

    @staticmethod
    def mm(value):
        return f"{value:.3f}".rstrip("0").rstrip(".").replace(".",",")

    def draw_outline_dimensions(self):
        tag = "outline_dimensions"
        self.delete(tag)
        if self.probe_mode != "measure" or self.scene is None:
            return
        probe = self.get_probe()
        if probe.dimensions is None:
            return
        scale,(left,top) = self.transform()
        ox,oy = self.scene.origin

        def project(x,y):
            return left+(x-ox)*scale,top+(oy-y)*scale

        def caption(x,y,value,*,angle=0,anchor="center"):
            text = self.create_text(x,y,text=value,anchor=anchor,angle=angle,fill=MEASURE_COLOR,
                                    font=("Segoe UI",10,"bold"),tags=tag)
            x0,y0,x1,y1 = self.bbox(text)
            back = self.create_rectangle(x0-3,y0-2,x1+3,y1+2,fill=BASE_PALETTE["paper"],outline="",tags=tag)
            self.tag_lower(back,text)

        values = probe.dimensions
        xmin,ymin,xmax,ymax = values["bounds_mm"]
        x0,y1 = project(xmin,ymin)
        x1,y0 = project(xmax,ymax)
        w,h = self.winfo_width(),self.winfo_height()
        width,height = self.mm(values["width_mm"]),self.mm(values["height_mm"])
        if not (6 <= x0 < x1 <= w-6 and 6 <= y0 < y1 <= h-6 and x1-x0 >= 95 and y1-y0 >= 80):
            caption(w-12,12,f"{width} × {height} мм",anchor="ne")
            return

        y = y1+14 if h-y1 >= 26 else (y0-14 if y0 >= 26 else y1-14)
        x = x0-14 if x0 >= 26 else (x1+14 if w-x1 >= 26 else x0+14)
        vertices = [project(*point) for point in probe.outline]
        for edge_x,edge_y in (min(vertices,key=lambda p:(p[0],abs(p[1]-y))),
                             min(vertices,key=lambda p:(-p[0],abs(p[1]-y)))):
            self.create_line(edge_x,edge_y,edge_x,y,fill="#97835e",tags=tag)
        for edge_x,edge_y in (min(vertices,key=lambda p:(p[1],abs(p[0]-x))),
                             min(vertices,key=lambda p:(-p[1],abs(p[0]-x)))):
            self.create_line(edge_x,edge_y,x,edge_y,fill="#97835e",tags=tag)
        self.create_line(x0,y,x1,y,fill=MEASURE_COLOR,arrow="both",tags=tag)
        self.create_line(x,y0,x,y1,fill=MEASURE_COLOR,arrow="both",tags=tag)
        caption((x0+x1)/2,y,f"{width} мм")
        caption(x,(y0+y1)/2,f"{height} мм",angle=90)

    def probe_label(self, message):
        if not message or self.pointer is None:
            return
        text = self.create_text(0,0,text=message,fill="#daf8f3",anchor="nw",tags="probe_label",
                                font=("Segoe UI",10))
        x0,y0,x1,y1 = self.bbox(text)
        mouse_x,mouse_y = self.pointer
        x = min(mouse_x+14,self.winfo_width()-(x1-x0)-12)
        y = mouse_y-(y1-y0)-12
        if y < 8:
            y = mouse_y+14
        self.coords(text,max(8,x),y)
        x0,y0,x1,y1 = self.bbox(text)
        surface = self.create_rectangle(x0-7,y0-4,x1+7,y1+4,fill="#183139",outline="#408276",
                                        tags="probe_label")
        self.tag_lower(surface,text)

    def probe_overlay(self, key, shapes, refs=(), wires=(), gap=None, force=False):
        if key != self.overlay_key:
            self.overlay_scene = self.make_probe_scene(shapes,refs,wires) if shapes else None
            self.overlay_gap = gap
        elif not force:
            return
        self.overlay_key = key
        self.delete("probe_marks")
        overlay = self.overlay_scene
        if overlay is None and self.highlight is not None:
            self.highlight.clear()
        if overlay is None and self.overlay_gap is None:
            return
        scale,(left,top) = self.transform()
        if overlay is not None:
            if self.highlight is None:
                paint_scene(self,overlay.items,scale,left,top,overlay.colors,tags="probe_marks")
            else:
                self.highlight.paint(overlay,scale,left,top,self.winfo_width(),self.winfo_height(),None,
                                     above=self.artwork.item)
        self.draw_probe_marks(scale,left,top)

    def draw_probe_marks(self, scale, left, top):
        if not self.overlay_gap:
            return
        ox,oy = self.scene.origin

        def project(point):
            return left+scale*(point[0]-ox),top+scale*(oy-point[1])

        if axis := self.overlay_gap.get("axis_mm"):
            a,b = map(project,axis)
            diameter = self.overlay_gap.get("diameter_mm")
            if diameter is not None:
                px,py = a
                r = diameter*scale/2
                self.create_oval(px-r,py-r,px+r,py+r,outline="#8af4dc",width=1.5,tags="probe_marks")
            else:
                width = self.overlay_gap["width_mm"]*scale
                self.create_line(*a,*b,fill="#8af4dc",width=width+2,capstyle="round",tags="probe_marks")
                self.create_line(*a,*b,fill=BASE_PALETTE["hole"],width=width,capstyle="round",tags="probe_marks")
        if edge_points := self.overlay_gap.get("edge_points"):
            a,b = map(project,edge_points)
            self.create_line(*a,*b,fill=MEASURE_COLOR,width=1.5,arrow="both",arrowshape=(4,5,2),tags="probe_marks")

    def make_probe_scene(self, shapes, refs, wires):
        ox,oy = self.scene.origin
        overlay = Scene(self.scene.width,self.scene.height,colors={
            "focus":"#8af4dc","body":"#58acaa","wire":"#8af4dc","hole":BASE_PALETTE["hole"]})

        def project(point):
            return point[0]-ox,oy-point[1]

        for ref in refs:
            x0,y0,x1,y1 = self.probe.boxes[ref]
            x,y = project((x0,y1))
            overlay.rect(x-.42,y-.42,x1-x0+.84,y1-y0+.84,"body",.20)
        for wire in wires:
            overlay.line((project(wire["from"]),project(wire["to"])),"wire",.18)
        zone_rings = getattr(self.scene,"zone_rings",{})
        drawn_zones = set()
        for item in shapes:
            if item.copper.key in zone_rings:
                if item.copper.key not in drawn_zones:
                    overlay.items.append(("region",zone_rings[item.copper.key],"focus"))
                    drawn_zones.add(item.copper.key)
                continue
            draw_geometry(overlay,item.copper,project,"focus")
            if item.drill is not None and item.drill[0] == item.drill[1]:
                overlay.dot(*project(item.center()),item.drill[0]/2,"hole")
        return overlay

    def update_probe(self, force=False):
        self.delete("probe_label")
        if self.probe_mode is None or self.scene is None or self.pointer is None:
            self.probe_overlay(None,(),force=force)
            return
        probe = self.get_probe()
        point,tolerance = self.probe_point()
        if self.probe_mode == "net":
            item = probe.pick(point,tolerance,"net")
            net = item.copper.net if item is not None else None
            shapes = probe.net_features[net] if net is not None else ([item] if item is not None else [])
            self.probe_overlay(("net",net if net is not None else item),shapes,
                               probe.references(net) if net is not None else (),probe.net_wires[net],force=force)
            if item is not None:
                self.probe_label(f"{net or 'Без цепи'}  ·  {item.copper.name}")
            return
        if self.anchor is None and (hole := probe.hole_at(point)) is not None:
            self.probe_overlay(("hole",tuple(hole["id"])),(),gap=hole,force=force)
            if "diameter_mm" in hole:
                size = f"Ø{self.mm(hole['diameter_mm'])}"
            else:
                size = f"{self.mm(hole['length_mm'])} × {self.mm(hole['width_mm'])}"
            message = f"{hole['name']}  ·  {size} мм"
            if "edge_to_outline_mm" in hole:
                edge = self.mm(hole["edge_to_outline_mm"])
                center = self.mm(hole["center_to_outline_mm"])
                message += f"\nДо контура {edge} мм от края  ·  {center} мм от центра"
            self.probe_label(message)
            return
        a,b = (self.anchor,self.locked) if self.locked is not None else probe.subject(point,tolerance,self.anchor)
        if a is None:
            self.probe_overlay(("anchor",self.anchor),[self.anchor] if self.anchor is not None else [],force=force)
            return
        if b is not None:
            result = measure(a,b,point)
            self.probe_overlay(("pair",a,b,result.get("edge_points")), [a,b],gap=result,force=force)
            label = "Между краями" if result["common_layers"] else "Зазор в проекции"
            message = f"{label} {self.mm(result['gap_mm'])} мм"
            if "pitch_mm" in result:
                message += f"  ·  По центрам {self.mm(result['pitch_mm'])} мм"
            self.probe_label(message)
            return
        self.probe_overlay(("single",a),[a],force=force)
        values = a.info()
        if "diameter_mm" in values:
            dimension = f"Ø{self.mm(values['diameter_mm'])} мм"
        elif a.kind == "track":
            dimension = f"Ширина {self.mm(values['width_mm'])} мм"
        else:
            dimension = f"{self.mm(values['width_mm'])} × {self.mm(values['height_mm'])} мм"
        if "drill_mm" in values:
            height = self.mm(values["drill_mm"])
            length = self.mm(values["drill_length_mm"])
            dimension += f"  ·  Отверстие {('Ø'+height) if length==height else length+' × '+height} мм"
        self.probe_label(f"{values['name']}  ·  {dimension}")

    def request_draw(self):
        if self.draw_after is None:
            self.draw_after = self.after_idle(self.draw_preview)
        if self.detail_after is not None:
            self.after_cancel(self.detail_after)
        self.detail_after = self.after(90, self.draw)

    def cancel_draw(self):
        if self.draw_after is not None:
            self.after_cancel(self.draw_after)
            self.draw_after = None
        if self.detail_after is not None:
            self.after_cancel(self.detail_after)
            self.detail_after = None

    def draw_preview(self):
        self.draw_after = None
        if self.scene is None or self.artwork is None:
            self.draw()
            return
        self.reveal_selected_component()
        scale,(left,top) = self.transform()
        size = self.winfo_width(), self.winfo_height()
        if not self.artwork.preview(self.scene,scale,left,top,*size,BASE_PALETTE["paper"]):
            self.draw()
            return
        self.delete("board_labels", "probe_marks")
        if scale >= 6:
            paint_scene(self,self.board_labels,scale,left,top,self.scene.colors,tags="board_labels")
        self.highlight.preview(self.overlay_scene,scale,left,top,*size,None,above=self.artwork.item)
        self.draw_outline_dimensions()
        self.draw_probe_marks(scale,left,top)
        self.draw_component_highlight()
        self.tag_raise("probe_label")
        self.zoom_label.configure(text=f"{self.zoom:.0%}")

    def draw(self):
        self.cancel_draw()
        self.reveal_selected_component()
        if self.scene is None or self.artwork is None:
            self.draw_vectors()
            return
        self.delete("empty_board", "board_labels")
        scale, (left, top) = self.transform()
        grid = (self.grid*scale, BASE_PALETTE["grid"]) if self.grid_visible else None
        texts = self.artwork.paint(self.scene, scale, left, top, self.winfo_width(), self.winfo_height(),
                                   BASE_PALETTE["paper"], grid=grid)
        if scale >= 6:
            paint_scene(self,texts,scale,left,top,self.scene.colors,tags="board_labels")
        self.zoom_label.configure(text=f"{self.zoom:.0%}")
        self.draw_outline_dimensions()
        self.update_probe(force=True)
        self.draw_component_highlight()

    def draw_vectors(self):
        if self.artwork is not None:
            self.artwork.clear()
            self.highlight.clear()
        self.delete("all")
        if self.scene is None:
            self.create_text(self.winfo_width()/2, self.winfo_height()/2,
                             text="Откройте плату или импортируйте схему", fill=MUTED, font=("Segoe UI",12), tags="empty_board")
            return
        scale, (left, top) = self.transform()
        tick = self.grid*scale
        if self.grid_visible:
            stride = 1
            while tick*stride < 11:
                stride *= 2
            dx = tick*stride
            ox,oy = self.scene.origin
            first_x = left + ((-ox*scale) % dx)
            first_y = top + ((oy*scale) % dx)
            start_x,end_x = ceil(-first_x/dx), floor((self.winfo_width()-first_x)/dx)
            start_y,end_y = ceil(-first_y/dx), floor((self.winfo_height()-first_y)/dx)
            for i in range(start_x,end_x+1):
                for j in range(start_y,end_y+1):
                    x,y = first_x+i*dx,first_y+j*dx
                    self.create_rectangle(x,y,x+1,y+1,fill=BASE_PALETTE["grid"],outline="")
        items = self.scene.items
        if scale < 6:
            items = (row for row in items if row[0] != "text")
        paint_scene(self,items,scale,left,top,self.scene.colors)
        self.zoom_label.configure(text=f"{self.zoom:.0%}")
        self.draw_outline_dimensions()
        self.update_probe(force=True)
        self.draw_component_highlight()


class BoardWindow:
    make_log = Editor.make_log
    show_ink_dialog = Editor.show_ink_dialog
    refresh_catalogue = Editor.refresh_catalogue

    def __init__(self, root, store):
        self.root, self.store = root, store
        self.summary = self.doc = self.connections = None
        self.air = None
        self.event_id = self.catalogue_event = None
        self.poll_request = None
        self.library_items = {}
        self.active_layers = []
        self.layer_swatches = {}
        self.view_marker = None
        self.workspace_view = {}
        self.component_search_after = None
        self.grid_choices = {}
        self.dismiss_ink = None
        self.preview_3d = None
        self.statistics_window = None
        self.zone_dialog = None
        self.contact_dialog = None
        self.board_report = None
        self.pen_width = tk.IntVar(root,value=store.ink_pen_width())
        self.ink_project = None
        root.title("PcbGpt — Редактор плат")
        ww,hh = root.winfo_screenwidth(),root.winfo_screenheight()
        width,height = min(1440,ww-54), min(900,hh-78)
        root.geometry(f"{width}x{height}+{max(0,(ww-width)//2)}+{max(0,(hh-height)//2-13)}")
        root.minsize(970,570)
        root.configure(background=PAGE)
        root.protocol("WM_DELETE_WINDOW",self.close)
        styles(root)
        self.make_header()
        self.make_log()
        self.make_workspace()
        for key, action in (("n", self.new_project), ("o",self.open_project), ("s",self.save_project),
                            ("p",self.print_dialog), ("0", lambda:self.canvas.fit())):
            root.bind("<Control-"+key+">",lambda _, call=action:call())
        root.bind("<Control-Shift-S>",lambda _:self.save_project(save_as=True))
        root.bind("<Escape>",lambda _:self.clear_tools())
        self.refresh_catalogue()
        self.poll()

    def make_header(self):
        bar = workspace_header(self.root, "PCBGPT", "Редактор плат")
        for title,action in (("Новая плата",self.new_project),("Открыть",self.open_project),
                             ("Сохранить",self.save_project),("Импорт схемы",self.import_schematic)):
            ttk.Button(bar,text=title,command=action).pack(side="left",padx=(0,5))
        self.rebuild_button = ttk.Button(bar,text="Перестроить",command=self.rebuild_schematic,state="disabled")
        self.rebuild_button.pack(side="left",padx=(0,5))
        ttk.Button(bar,text="Экспорт…",command=self.export_dialog).pack(side="right",padx=(3,15))
        ttk.Button(bar,text="Печать…",command=self.print_dialog).pack(side="right",padx=3)
        self.sketch_button = ttk.Button(bar,text="Эскиз",style="Accent.TButton",command=self.open_sketch)
        self.sketch_button.pack(side="right",padx=3)
        self.correction_button = ttk.Button(bar,text="Правка",command=self.toggle_correction)
        self.correction_button.pack(side="right",padx=3)

    def make_workspace(self):
        body = panel(self.root,PAGE)
        body.pack(fill="both",expand=True,padx=14,pady=(12,9))
        nav = panel(body,width=255)
        nav.pack(side="left",fill="y",padx=(0,10))
        nav.pack_propagate(False)
        label(nav,"Компоненты",12,INK,True).pack(anchor="w",padx=13,pady=(12,8))
        self.component_tabs = ttk.Notebook(nav)
        self.component_tabs.pack(fill="both",expand=True,padx=7)
        self.component_tab = panel(self.component_tabs)
        inventory_tab, layers_tab = panel(self.component_tabs),panel(self.component_tabs)
        self.component_tabs.add(self.component_tab,text="Плата")
        self.component_tabs.add(inventory_tab,text="Библиотека")
        self.component_tabs.add(layers_tab,text="Слои")
        search = panel(self.component_tab)
        search.pack(fill="x",padx=5,pady=(5,4))
        label(search,"Поиск",9,MUTED).pack(side="left",padx=(2,6))
        self.component_query = tk.StringVar(self.root)
        self.component_search = ttk.Entry(search,textvariable=self.component_query,state="disabled",width=14)
        self.component_search.pack(side="left",fill="x",expand=True)
        self.component_search.bind("<Return>",self.submit_component_search)
        self.component_query.trace_add("write",self.change_component_query)
        self.component_not_found = label(self.component_tab,"Компонент не найден",9,MUTED,anchor="w")
        self.board_tree = self.scroll_tree(self.component_tab)
        self.board_tree.bind("<<TreeviewSelect>>",self.board_preview)
        self.query = tk.StringVar(self.root)
        ttk.Entry(inventory_tab,textvariable=self.query).pack(fill="x",padx=5,pady=(5,4))
        self.tree = self.scroll_tree(inventory_tab)
        self.tree.bind("<<TreeviewSelect>>",self.catalogue_preview)
        self.query.trace_add("write", self.change_catalogue_query)
        self.zones_button = ttk.Button(layers_tab,text="Полигоны…",style="Toolbar.TButton",
                                       command=self.open_zone_dialog,state="disabled")
        self.zones_button.pack(fill="x",padx=5,pady=(5,4))
        self.silk_button = ttk.Button(layers_tab,text="Шелкография…",style="Toolbar.TButton",
                                      command=self.open_silk_dialog,state="disabled")
        self.silk_button.pack(fill="x",padx=5,pady=(0,4))
        self.layer_tree = self.scroll_tree(layers_tab, "browse")
        self.layer_tree.bind("<ButtonRelease-1>",self.layer_change)
        self.layer_tree.bind("<space>",self.layer_change)
        self.card_name = label(nav,"",10,INK,True,anchor="w",wraplength=223,justify="left")
        self.card_name.pack(fill="x",padx=11,pady=(9,1))
        self.card_description = label(nav,"",9,MUTED,anchor="w")
        self.card_description.pack(fill="x",padx=11)
        self.card_preview = tk.Canvas(nav,height=123,background=FIELD,highlightthickness=0)
        self.card_preview.pack(fill="x",padx=9,pady=(3,9))
        self.card_scene = None
        self.card_preview.bind("<Configure>",lambda _:self.paint_card())

        desk = panel(body)
        desk.pack(fill="both",expand=True)
        tools = panel(desk,height=44)
        tools.pack(fill="x")
        tools.pack_propagate(False)
        self.title = label(tools,"",11,INK,True)
        self.title.pack(side="left",padx=(12,12))
        self.count = label(tools,"",9,MUTED)
        self.count.pack(side="left")
        self.zoom = ttk.Button(tools,text="100%",style="View.TButton",command=lambda:self.canvas.fit())
        self.zoom.pack(side="right",padx=8)
        label(tools,"Сетка, мм",9,MUTED).pack(side="right",padx=(5,9))
        self.grid = ttk.Combobox(tools,width=12,state="readonly")
        self.grid.pack(side="right")
        self.grid.bind("<<ComboboxSelected>>",self.change_grid)
        self.probe_buttons = {}
        for name,title in (("measure","Измерение"),("net","Цепь")):
            button = ttk.Button(tools,text=title,style="View.TButton",command=lambda mode=name:self.toggle_probe(mode))
            button.pack(side="right",padx=(2,5))
            self.probe_buttons[name] = button
        exchange = panel(desk, HEADER)
        exchange.pack(fill="x", pady=(0, 1))
        self.export_dsn_button = ttk.Button(exchange,text="Экспорт DSN + DO…",style="Toolbar.TButton",
                                            command=self.export_dsn,state="disabled")
        self.import_ses_button = ttk.Button(exchange,text="Импорт SES…",style="Toolbar.TButton",
                                            command=self.import_ses,state="disabled")
        self.clear_routes_button = ttk.Button(exchange,text="Удалить все трассы…",style="Toolbar.TButton",
                                              command=self.clear_routes,state="disabled")
        self.preview_3d_button = ttk.Button(exchange,text="3D-просмотр",style="Toolbar.TButton",
                                            command=self.open_3d,state="disabled")
        self.statistics_button = ttk.Button(exchange,text="Информация о плате",style="Toolbar.TButton",
                                            command=self.open_statistics,state="disabled")
        self.contacts_button = ttk.Button(exchange,text="Примыкания меди…",style="Toolbar.TButton",
                                          command=self.open_contact_dialog,state="disabled")
        for button in (self.export_dsn_button,self.import_ses_button,self.preview_3d_button,self.statistics_button,
                       self.contacts_button):
            button.pack(side="left",padx=2,pady=5)
        self.clear_routes_button.pack(side="right",padx=2,pady=5)
        self.canvas = BoardCanvas(desk,self.zoom,on_left_click=self.clear_component_search)
        self.canvas.view_changed = self.store.set_board_view
        self.canvas.pack(fill="both",expand=True)

    @staticmethod
    def scroll_tree(parent, state="browse"):
        box = panel(parent)
        box.pack(fill="both",expand=True)
        tree = ttk.Treeview(box,show="tree",style="Catalogue.Treeview",selectmode=state)
        scroll = ttk.Scrollbar(box,orient="vertical",command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        tree.pack(side="left",fill="both",expand=True)
        return tree

    @staticmethod
    def decimal(value):
        return f"{value:g}".replace(".",",")

    def show_card(self, card, caption=""):
        name = card["design"]["mpn"] if card else ""
        self.card_name.configure(text=caption or name)
        self.card_description.configure(text=card["footprint"]["name"] if card else "")
        self.card_scene = component_scene(card) if card else None
        self.paint_card()

    def paint_card(self):
        canvas, scene = self.card_preview,self.card_scene
        canvas.delete("all")
        if scene:
            w,h = canvas.winfo_width(),canvas.winfo_height()
            scale = max(.1,min((w-12)/scene.width,(h-10)/scene.height,20))
            paint_scene(canvas,scene.items,scale,(w-scale*scene.width)/2,(h-scale*scene.height)/2,scene.colors)

    def update_workspace_view(self, **changes):
        if self.summary is not None:
            self.perform(lambda: self.store.set_board_view(self.summary["id"], **changes))

    def cancel_component_search(self):
        if self.component_search_after is not None:
            self.root.after_cancel(self.component_search_after)
            self.component_search_after = None

    def clear_component_search(self):
        self.cancel_component_search()
        if self.workspace_view.get("component_query"):
            self.update_workspace_view(component_query="")
        elif self.component_query.get():
            self.component_query.set("")

    def change_component_query(self, *_):
        self.cancel_component_search()
        if self.summary is not None and self.component_query.get() != self.workspace_view.get("component_query"):
            self.component_search_after = self.root.after(150,self.search_components)

    def search_components(self):
        self.component_search_after = None
        raw = self.component_query.get()[:COMPONENT_QUERY_LIMIT]
        query = "".join(char if char >= " " else " " for char in raw)
        self.update_workspace_view(component_query=query)

    def submit_component_search(self, _):
        self.cancel_component_search()
        self.search_components()
        if self.board_tree.selection():
            self.board_tree.focus_set()
        return "break"

    def change_catalogue_query(self, *_):
        query = self.query.get()[:1000]
        if query != self.workspace_view.get("query"):
            self.update_workspace_view(query=query)
        self.refresh_catalogue()

    def board_preview(self, event=None):
        selection = self.board_tree.selection()
        ref = selection[0] if selection else None
        if event is not None and ref and ref != self.workspace_view.get("component_ref"):
            self.update_workspace_view(component_ref=ref)

    def catalogue_preview(self, event=None):
        selection = self.tree.selection()
        row = self.library_items.get(selection[0]) if selection else None
        if event is not None and selection:
            card_id = row["id"] if row else None
            if card_id != self.workspace_view.get("card_id"):
                self.update_workspace_view(card_id=card_id)

    def apply_workspace_view(self, project_id, view, *, refresh_card, allow_probe):
        before = self.workspace_view
        query = view["component_query"]
        searched = bool(query.strip() and (self.canvas.view_scope != project_id
                        or view["component_search_request"] != before.get("component_search_request",0)))
        self.workspace_view = view
        self.canvas.apply_view(project_id, view)
        contact = view.get("contact_context")
        if contact is not None and contact["revision"] != self.summary["revision"]:
            contact = None
        if contact != self.canvas.contact_context:
            self.canvas.contact_context = contact
            self.canvas.draw_contact_marker()
        if self.component_search_after is None and self.component_query.get() != query:
            self.component_query.set(query)
        if self.query.get() != view["query"]:
            self.query.set(view["query"])
        ref, card_id = view["component_ref"], view["card_id"]
        if searched:
            self.component_tabs.select(self.component_tab)
        missing = bool(query.strip() and ref not in self.doc.cards)
        if missing != bool(self.component_not_found.winfo_manager()):
            if missing:
                self.component_not_found.pack(fill="x",padx=8,pady=(0,4),before=self.board_tree.master)
            else:
                self.component_not_found.pack_forget()
        highlight = component_highlight(view) if ref in self.doc.cards else None
        self.canvas.select_component(highlight,reveal=searched)
        if refresh_card or ref != before.get("component_ref") or card_id != before.get("card_id"):
            self.tree.selection_remove(self.tree.selection())
            self.board_tree.selection_remove(self.board_tree.selection())
            if ref in self.doc.cards:
                card = self.doc.cards[ref]
                self.board_tree.selection_set(ref)
                self.show_card(card, ref+" · "+card["design"]["mpn"])
            elif card_id is not None:
                if self.tree.exists(card_id):
                    self.tree.selection_set(card_id)
                    self.tree.see(card_id)
                self.show_card(self.store.library.get_component(card_id))
            else:
                self.show_card(None)
        if ref in self.doc.cards and (searched or refresh_card or ref != before.get("component_ref")):
            self.board_tree.focus(ref)
            self.board_tree.see(ref)
        probe = view["probe_mode"] if allow_probe else None
        if probe != self.canvas.probe_mode:
            self.set_probe(probe)

    def perform(self,call,sync=True):
        try:
            value = call()
        except (OSError, ValueError, sqlite3.Error) as err:
            self.store.log_failure("Редактор плат",err)
            messagebox.showerror("Редактор плат",str(err),parent=self.root)
            return None
        if sync:
            self.sync(self.store.state())
        return value

    def new_project(self):
        path = filedialog.asksaveasfilename(parent=self.root,title="Сохранить новую плату",
                                            defaultextension=FILE_EXT,filetypes=FILES,initialfile="Новая плата"+FILE_EXT)
        if path:
            self.perform(lambda:self.store.create(path=path,overwrite=True))

    def open_project(self):
        path = filedialog.askopenfilename(parent=self.root,title="Открыть плату",filetypes=FILES)
        if path:
            self.perform(lambda:self.store.open_file(path))

    def save_project(self,save_as=False):
        if not self.summary:
            return
        key,rev = self.summary["id"],self.summary["revision"]
        path = self.store.file_path(key)
        if not path or save_as:
            target = filedialog.asksaveasfilename(parent=self.root,title="Сохранить плату",filetypes=FILES,
                       defaultextension=FILE_EXT,initialfile=self.summary["title"]+FILE_EXT)
            if not target:
                return
            self.perform(lambda:self.store.save_file(key,rev,target,overwrite=True))
        else:
            self.perform(lambda:self.store.save_file(key,rev))

    def clear_routes(self):
        if not self.summary:
            return
        key, rev = self.summary["id"], self.summary["revision"]
        pending = self.perform(lambda: self.store.clear_board_routes(key, rev), sync=False)
        if pending and any(pending["removed"].values()):
            counts = pending["removed"]
            if messagebox.askokcancel("Удалить все трассы",
                                      f"Будут удалены дорожки ({counts['tracks']}) и переходы ({counts['vias']}).\n"
                                      "Цепи и размещение компонентов сохранятся.", parent=self.root):
                self.perform(lambda: self.store.clear_board_routes(key, rev, preview=False))

    def export_dsn(self):
        if not self.summary:
            return
        key, rev = self.summary["id"], self.summary["revision"]
        attached = self.store.file_path(key)
        path = filedialog.asksaveasfilename(parent=self.root, title="Экспорт DSN и DO",
                                             defaultextension=".dsn", filetypes=[("Specctra DSN", "*.dsn")],
                                             initialdir=str(Path(attached).parent if attached else self.store.exports),
                                             initialfile=f"{Path(attached).stem if attached else 'board'}.dsn",
                                             confirmoverwrite=False)
        if not path:
            return
        target = Path(path)
        existing = [file.name for file in (target, target.with_suffix(".do")) if file.exists()]
        if existing and not messagebox.askokcancel("Заменить файлы трассировки",
                                                   "Заменить существующие файлы?\n" + "\n".join(existing), parent=self.root):
            return
        exported = self.perform(lambda: self.store.export_board_dsn(key, rev, path, overwrite=bool(existing)),
                                 sync=False)
        if exported:
            message = "\n".join((exported["dsn_path"], exported["do_path"], *exported["warnings"]))
            messagebox.showinfo("DSN и DO сохранены", message, parent=self.root)

    def import_ses(self):
        if not self.summary:
            return
        key, rev = self.summary["id"], self.summary["revision"]
        path = filedialog.askopenfilename(parent=self.root, title="Импорт трассировки SES",
                                          filetypes=[("Specctra SES", "*.ses")])
        if not path:
            return
        pending = self.perform(lambda: self.store.import_board_ses(key, rev, path), sync=False)
        if pending is None:
            return
        if pending["errors"]:
            self.show_ses_errors(pending)
            return
        copper = pending["imported"]
        if messagebox.askokcancel("Импорт трассировки SES",
                                  f"Будет заменена разводка цепей из файла ({copper['nets']}).\n"
                                  f"Дорожек {copper['tracks']}, переходов {copper['vias']}.\n"
                                  f"После импорта останется незамкнутых связей {pending['unrouted']}.", parent=self.root):
            result = self.perform(lambda: self.store.import_board_ses(key, rev, path, preview=False,
                                  source_token=pending["source_token"]))
            if result and not result["applied"]:
                self.show_ses_errors(result)

    def show_ses_errors(self, result):
        issues = [issue["message"] for issue in result["issues"] if issue["level"] == "error"]
        details = "\n".join(issues[:4])
        messagebox.showerror("Ошибки импорта SES", f"Проверка платы обнаружила ошибок {result['errors']}.\n{details}",
                             parent=self.root)

    def import_schematic(self):
        path = filedialog.askopenfilename(parent=self.root,title="Импорт схемы",filetypes=HANDOFF)
        if not path:
            return
        if self.summary and not self.doc.components:
            self.perform(lambda:self.store.import_schematic(path,self.summary["id"],self.summary["revision"]))
        else:
            self.perform(lambda:self.store.import_schematic(path))

    def rebuild_schematic(self):
        if not self.summary:
            return
        key,rev = self.summary["id"],self.summary["revision"]
        path = None

        def preview():
            nonlocal path
            try:
                return self.store.rebuild_schematic(key,rev)
            except SchematicSourceUnavailable:
                path = filedialog.askopenfilename(parent=self.root,title="Выбрать исходную схему",filetypes=HANDOFF)
                if path:
                    return self.store.rebuild_schematic(key,rev,path)
                return None

        pending = self.perform(preview,sync=False)
        if pending is None:
            return
        if pending["unchanged"]:
            messagebox.showinfo("Перестроить","Плата соответствует схеме.",parent=self.root)
            return
        if pending.get("errors"):
            errors = [issue["message"] for issue in pending["issues"] if issue["level"] == "error"]
            messagebox.showerror("Проверка перестроения","\n".join(errors[:4]),parent=self.root)
            return
        changes = pending["changes"]
        moved = changes["staged_components"]
        removed = changes["removed_components"]
        copper = changes["removed_copper"]
        plated = changes["plated_mounts"]
        if moved or removed or plated or any(copper.values()) or changes["changed_nets"] or changes["added_nets"] or changes["removed_nets"]:
            def positions(refs):
                return ", ".join(refs[:10]) + (f" и ещё {len(refs)-10}" if len(refs)>10 else "")

            lines = [f"Сохранят места {changes['kept_placements']} корпусов."]
            if moved:
                lines.append(f"Перейдут в раскладку {len(moved)}: {positions(moved)}.")
            if removed:
                lines.append(f"Удалятся со схемой {len(removed)}: {positions(removed)}.")
            if plated:
                lines.append(f"Обновятся крепёжные площадки под пайку у {positions(plated)}.")
            if changes["added_nets"] or changes["changed_nets"] or changes["removed_nets"]:
                lines.append(f"Цепи: новых {len(changes['added_nets'])}, изменённых {len(changes['changed_nets'])}, "
                             f"удалённых {len(changes['removed_nets'])}.")
            if any(copper.values()):
                lines.append(f"Удалится медь затронутых цепей: дорожек {len(copper['tracks'])}, "
                             f"переходов {len(copper['vias'])}, полигонов {len(copper['zones'])}.")
            if not messagebox.askokcancel("Перестроить плату","\n".join(lines),parent=self.root):
                return
        applied = self.perform(lambda:self.store.rebuild_schematic(
            key,rev,path,preview=False,source_token=pending["source_token"]))
        if applied and applied["applied"] and moved:
            self.canvas.fit()

    def change_grid(self,_=None):
        if not self.summary:
            return
        chosen = self.grid.get()
        if chosen == CUSTOM_GRID:
            previous = self.doc.design["custom_grid_mm"] or self.doc.design["grid_mm"]
            entered = simpledialog.askstring("Пользовательская сетка","Шаг сетки, мм",
                                             initialvalue=self.decimal(previous),parent=self.root)
            if entered is None:
                self.set_grid()
                return
            try:
                step = metric(float(entered.replace(",",".")), "Шаг сетки", .001, 50)
            except ValueError:
                messagebox.showerror("Шаг сетки","Введите число от 0,001 до 50 мм.",parent=self.root)
                self.set_grid()
                return
        else:
            step = self.grid_choices.get(chosen)
        if step is not None and step != self.doc.design["grid_mm"]:
            self.perform(lambda:self.store.edit_board(self.summary["id"], self.summary["revision"],
                                                       {"grid_mm":step}, preview=False))
        self.set_grid()

    def set_grid(self):
        current, custom = (self.doc.design[key] for key in ("grid_mm","custom_grid_mm"))
        values = sorted(set(GRID_STEPS) | ({custom} if custom else set()))
        self.grid_choices = {self.decimal(x)+" мм":x for x in values}
        self.grid.configure(values=(*self.grid_choices,CUSTOM_GRID))
        self.grid.set(next(label for label, value in self.grid_choices.items() if value == current))

    def layer_change(self,event):
        if not self.summary:
            return "break"
        layer = self.layer_tree.focus() if getattr(event,"keysym","") == "space" else self.layer_tree.identify_row(event.y)
        if layer:
            shown = set(self.active_layers) ^ {layer}
            self.perform(lambda:self.store.set_board_view(self.summary["id"], sorted(shown)))
        return "break"

    def show_board(self):
        if not self.doc:
            return
        self.canvas.grid = self.doc.design["grid_mm"]
        self.canvas.grid_visible = "grid" in self.active_layers
        scene = board_scene(self.doc,layers=self.active_layers,connections=self.connections,air=self.air,
                            inspectable=True,compact_zones=self.canvas.artwork is not None)
        self.air = getattr(scene,"air",self.air)
        self.canvas.set_scene(scene)

    def set_rows(self):
        choice = self.board_tree.selection()
        self.board_tree.delete(*self.board_tree.get_children())
        for ref, row in self.doc.components.items():
            card = self.doc.cards[ref]
            self.board_tree.insert("","end",iid=ref,text=f"{ref}   {row['value'] or card['design']['mpn']}")
        if choice and self.board_tree.exists(choice[0]):
            self.board_tree.selection_set(choice)
    def set_layer_rows(self):
        layers = view_layers(self.doc.design["layers"])
        palette = {**self.doc.design["colors"], **{key:row["color"] for key,row in self.doc.layers.items()}}
        if list(layers) != list(self.layer_tree.get_children()):
            self.layer_tree.delete(*self.layer_tree.get_children())
            for key in layers:
                self.layer_tree.insert("","end",iid=key,tags=(key,))
        for key,name in layers.items():
            visible = key in self.active_layers
            swatch_color = palette.get(key, "#768b91")
            if swatch_color not in self.layer_swatches:
                swatch = tk.PhotoImage(master=self.root, width=11, height=11)
                swatch.put(swatch_color, to=(1,1,10,10))
                self.layer_swatches[swatch_color] = swatch
            self.layer_tree.item(key,text=("☑  " if visible else "☐  ")+name,
                                 image=self.layer_swatches[swatch_color] if visible else "")
            self.layer_tree.tag_configure(key,foreground=INK if visible else MUTED)

    def sync(self,state):
        if self.pen_width.get() != state["pen_width"]:
            self.pen_width.set(state["pen_width"])
        project = state["project"]
        if project is None:
            self.cancel_component_search()
            self.component_search.configure(state="disabled")
            self.zones_button.configure(state="disabled")
            self.silk_button.configure(state="disabled")
            self.contacts_button.configure(state="disabled")
            if self.zone_dialog is not None and self.zone_dialog.window.winfo_exists():
                self.zone_dialog.observe(None)
            if self.contact_dialog is not None and self.contact_dialog.window.winfo_exists():
                self.contact_dialog.observe(None)
            self.sync_3d(None)
            self.sync_statistics(None)
            return
        changed_board = self.summary is None or project["id"] != self.summary["id"]
        changed_design = changed_board or project["revision"] != self.summary["revision"]
        if changed_design:
            if changed_board:
                self.cancel_component_search()
                self.component_search.configure(state="normal")
            if changed_board and self.dismiss_ink:
                self.dismiss_ink()
            self.summary,self.doc = self.store.document(project["id"])
            self.rebuild_button.configure(state="normal")
            self.export_dsn_button.configure(state="normal")
            self.import_ses_button.configure(state="normal")
            self.preview_3d_button.configure(state="normal")
            self.statistics_button.configure(state="normal")
            self.zones_button.configure(state="normal")
            self.silk_button.configure(state="normal")
            self.contacts_button.configure(state="normal")
            if self.zone_dialog is not None and self.zone_dialog.window.winfo_exists():
                self.zone_dialog.observe(self.summary)
            self.clear_routes_button.configure(state="normal" if self.doc.design["tracks"] or self.doc.design["vias"]
                                               else "disabled")
            report,self.connections = inspect(self.doc)
            self.store.check_schematic_source(self.doc,report)
            self.board_report = report
            if self.contact_dialog is not None and self.contact_dialog.window.winfo_exists():
                self.contact_dialog.observe(self.summary)
            self.air = None
            self.title.configure(text=self.summary["title"])
            status = [f"{len(self.doc.design['placements'])}/{len(self.doc.components)} корпусов"]
            if report["unrouted"]:
                status.append(f"{report['unrouted']} связей")
            if report["errors"]:
                status.append(f"{report['errors']} ошибок")
            self.count.configure(text=" · ".join(status))
            self.set_grid()
            self.set_rows()
        visible = state.get("visible_layers")
        marker = None if visible is None else tuple(visible)
        if changed_design or marker != self.view_marker:
            layers = view_layers(self.doc.design["layers"])
            self.active_layers = [key for key in (DEFAULT_VIEW if visible is None else visible) if key in layers]
            self.view_marker = marker
            self.set_layer_rows()
            self.show_board()
        mode = state["mode"]
        self.apply_workspace_view(project["id"], state["workspace_view"], refresh_card=changed_design,
                                  allow_probe=mode == "sheet" and self.dismiss_ink is None)
        if self.ink_project is not None and mode != "sketch":
            self.dismiss_ink()
        armed = mode == "correction" and self.dismiss_ink is None
        if armed != (self.canvas.mark_at is not None):
            self.arm(armed)
        if mode == "sketch" and self.dismiss_ink is None:
            self.show_sketch()
        self.sync_3d(state["view_3d"])
        self.sync_statistics(state["statistics_window"])

    def sync_3d(self,state):
        if state and state["visible"]:
            if self.preview_3d is None:
                self.preview_3d = Board3DWindow(self.root,self.store,self.close_3d)
            self.preview_3d.sync(self.summary,self.doc,state)
        elif self.preview_3d is not None:
            self.preview_3d.destroy()
            self.preview_3d = None

    def open_3d(self):
        if self.summary:
            self.perform(lambda: self.store.set_board_3d_view(self.summary["id"],visible=True))

    def close_3d(self):
        self.perform(lambda: self.store.set_board_3d_view(self.summary["id"],visible=False))

    def sync_statistics(self,state):
        if state and state["visible"]:
            if self.statistics_window is None:
                self.statistics_window = BoardStatisticsWindow(self.root,self.close_statistics,self.sort_statistics)
            self.statistics_window.sync(self.summary,self.doc,state)
        elif self.statistics_window is not None:
            self.statistics_window.window.destroy()
            self.statistics_window = None

    def open_statistics(self):
        if self.summary:
            self.perform(lambda: self.store.set_board_statistics_window(self.summary["id"],True))

    def close_statistics(self):
        self.perform(lambda: self.store.set_board_statistics_window(self.summary["id"],False))

    def sort_statistics(self, column, descending):
        self.perform(lambda: self.store.set_board_statistics_window(self.summary["id"],sort_by=column,
                                                                   descending=descending))

    def toggle_correction(self):
        if self.summary and self.dismiss_ink is None:
            mode = "correction" if self.canvas.mark_at is None else "sheet"
            self.perform(lambda:self.store.select(self.summary["id"],mode=mode))

    def arm(self,on):
        if on:
            self.set_probe(None)
        self.canvas.mark_at = self.open_correction if on else None
        self.canvas.configure(cursor="crosshair" if on or self.canvas.probe_mode else "")
        self.correction_button.configure(style="Accent.TButton" if on else "TButton")

    def set_probe(self,mode):
        self.canvas.set_probe_mode(mode)
        for name,button in self.probe_buttons.items():
            button.configure(style="Accent.TButton" if name == mode else "View.TButton")

    def clear_tools(self):
        if self.summary and self.workspace_view.get("probe_mode") is not None:
            self.store.set_board_view(self.summary["id"], probe_mode=None)
            self.workspace_view = {**self.workspace_view, "probe_mode": None}
        self.set_probe(None)
        if self.summary and self.canvas.mark_at is not None:
            self.perform(lambda:self.store.close_ink_mode(self.summary["id"],"correction"))

    def toggle_probe(self,mode):
        if self.doc is not None and self.dismiss_ink is None:
            if self.canvas.mark_at is not None:
                self.perform(lambda:self.store.close_ink_mode(self.summary["id"],"correction"))
            self.update_workspace_view(probe_mode=None if mode == self.canvas.probe_mode else mode)

    def open_sketch(self):
        if self.summary:
            self.perform(lambda:self.store.select(self.summary["id"],mode="sketch"))

    def show_sketch(self):
        if not self.summary or self.dismiss_ink:
            return
        self.clear_tools()
        project,rev = self.summary["id"],self.summary["revision"]
        self.ink_project = project
        key = uuid4().hex

        def close():
            self.ink_project = None
            self.store.close_ink_mode(project,"sketch")

        self.show_ink_dialog("Эскиз платы",self.summary["title"],"Отправить",
                             lambda strokes,texts,images:self.store.submit_sketch(
                                 project,rev,strokes,key,texts=texts,images=images),
                             on_close=close)

    def open_correction(self,sx,sy):
        if not self.summary or self.dismiss_ink:
            return
        ox,oy = self.canvas.scene.origin
        x,y = xy((ox+sx,oy-sy),"Отметка")
        project,rev = self.summary["id"],self.summary["revision"]
        context = snapshot(self.doc,self.summary["title"],x,y,scene=self.canvas.scene)
        self.perform(lambda:self.store.close_ink_mode(project,"correction"),sync=False)
        self.arm(False)
        key = uuid4().hex
        self.show_ink_dialog("Правка платы",context["sheet_title"],"Скорректировать",
                             lambda strokes,texts,images:self.store.submit_board_correction(
                                 project,rev,x,y,strokes,key,texts=texts,images=images,context=context),
                             context=context,detail=f"{x:.2f} · {y:.2f} мм")

    def poll(self):
        state = self.store.state()
        self.sync(state)
        if state["event_id"] != self.event_id:
            self.event_id = state["event_id"]
            self.log.delete(*self.log.get_children())
            for row in self.store.events(1000)["items"]:
                when = datetime.fromisoformat(row["at"]).astimezone().strftime("%H:%M:%S")
                self.log.insert("","end",image=self.icons[row["level"]],values=(when,row["message"]))
        events = self.store.library.events(1)
        marker = events[0] if events else None
        if marker != self.catalogue_event:
            self.catalogue_event = marker
            self.refresh_catalogue()
        self.poll_request = self.root.after(450,self.poll)

    def print_dialog(self):
        if not self.summary:
            return
        project = self.summary
        window = tk.Toplevel(self.root,background=PAGE)
        window.title("Печать платы")
        window.transient(self.root)
        box = panel(window)
        box.pack(fill="both",expand=True,padx=10,pady=10)
        options = {**{k:v["name"] for k,v in self.doc.layers.items()}, **LAYER_NAMES}
        layer = tk.StringVar(window,value=options["top"])
        mirror, negative, holes = (tk.BooleanVar(window,value=v) for v in (
            cam.output_layer(self.doc,"top")["mirror"],False,True))
        layer_menu = ttk.Combobox(box,textvariable=layer,state="readonly",values=list(options.values()),width=26)
        layer_menu.pack(fill="x",padx=12,pady=10)
        keys = list(options)
        artwork = self.doc
        layer_menu.bind("<<ComboboxSelected>>",
                        lambda _:mirror.set(cam.output_layer(artwork,keys[layer_menu.current()])["mirror"]))
        for var, title in ((mirror,"Зеркало"),(negative,"Негатив"),(holes,"Отверстия")):
            ttk.Checkbutton(box,text=title,variable=var).pack(anchor="w",padx=14,pady=2)
        actions = panel(box)
        actions.pack(fill="x",padx=12,pady=12)

        def output(to_printer):
            args = {"project_id":project["id"],"expected_revision":project["revision"],
                    "layers":[keys[layer_menu.current()]],
                    "mirror":mirror.get(),"negative":negative.get(),"holes":holes.get(),"open_dialog":to_printer}
            if to_printer:
                args["owner"] = self.root.winfo_id()
            else:
                path = filedialog.asksaveasfilename(parent=window,defaultextension=".svg",filetypes=[("SVG","*.svg")])
                if not path:
                    return
                args.update(path=path,overwrite=True)
            self.perform(lambda:cam.export_print(self.store,**args))
        ttk.Button(actions,text="Сохранить SVG…",command=lambda:output(False)).pack(side="left",padx=(0,5))
        ttk.Button(actions,text="Печать…",style="Accent.TButton",command=lambda:output(True)).pack(side="right")

    def export_dialog(self):
        if self.summary:
            dialog = getattr(self,"export_window",None)
            if dialog is not None and dialog.window.winfo_exists():
                dialog.window.lift()
                return
            self.export_window = BoardExportDialog(self)

    def open_zone_dialog(self):
        if self.summary is None:
            return
        if self.zone_dialog is not None and self.zone_dialog.window.winfo_exists():
            self.zone_dialog.window.lift()
        else:
            self.zone_dialog = BoardZoneDialog(self)

    def open_contact_dialog(self):
        if self.summary is None:
            return
        if self.contact_dialog is None or not self.contact_dialog.window.winfo_exists():
            self.contact_dialog = BoardContactDialog(self)
        self.contact_dialog.window.deiconify()
        self.contact_dialog.window.lift()

    def show_contact(self, row, revision):
        canvas = self.canvas
        scene = canvas.scene
        if scene is None:
            return False
        zoom = 14
        scale = max(.01, min((canvas.winfo_width() - 44) / scene.width,
                             (canvas.winfo_height() - 36) / scene.height)) * zoom
        x, y = row["at"]
        ox, oy = scene.origin
        pan = [(scene.width / 2 - (x - ox)) * scale, (scene.height / 2 - (oy - y)) * scale]
        context = {"id": row["id"], "revision": revision, "layer": row["layer"], "at": row["at"]}
        value = self.perform(lambda: self.store.set_board_view(self.summary["id"],
                             visible=[row["layer"], "outline", "drill", "refs"], zoom=zoom,
                             pan=pan, contact_context=context))
        return value is not None

    def open_silk_dialog(self):
        project = self.summary
        if project is None:
            return
        labels = layout_silkscreen(self.doc)["labels"]
        window = tk.Toplevel(self.root,background=PAGE)
        window.title("Библиотечные подписи")
        window.transient(self.root)
        box = panel(window)
        box.pack(fill="both",expand=True,padx=10,pady=10)
        query = tk.StringVar(window,value=self.workspace_view.get("component_ref") or "")
        search = ttk.Entry(box,textvariable=query,width=36)
        search.pack(fill="x",pady=(0,6))
        tree = self.scroll_tree(box)

        def selected(_=None):
            choice = tree.selection()
            shown = not choice or labels[choice[0]].get("visible",True)
            toggle.configure(text="Скрыть" if shown else "Показать",state="normal" if choice else "disabled")

        def filter_labels(*_):
            term = query.get().strip().casefold()
            tree.delete(*tree.get_children())
            for key,row in sorted(labels.items()):
                caption = f"{key}   {row['text']}"
                if term in caption.casefold():
                    suffix = "" if row.get("visible",True) else "   · скрыта"
                    tree.insert("","end",iid=key,text=caption+suffix)
            children = tree.get_children()
            if children:
                tree.selection_set(children[0])
            selected()

        def change_visibility():
            choice = tree.selection()
            if not choice:
                return
            key = choice[0]
            visible = not labels[key].get("visible",True)
            window.destroy()
            self.perform(lambda: self.store.edit_board(project["id"],project["revision"],
                         {"silk_labels":{key:{"visible":visible}}},preview=False))

        toggle = ttk.Button(box,command=change_visibility)
        toggle.pack(anchor="e",pady=(6,0))
        tree.bind("<<TreeviewSelect>>",selected)
        query.trace_add("write",filter_labels)
        filter_labels()
        window.grab_set()
        search.focus_set()

    def close(self):
        self.cancel_component_search()
        if self.poll_request is not None:
            self.root.after_cancel(self.poll_request)
        if self.dismiss_ink:
            self.dismiss_ink()
        if self.preview_3d is not None:
            self.perform(lambda: self.store.set_board_3d_view(self.summary["id"],visible=False),sync=False)
            self.sync_3d(None)
        if self.statistics_window is not None:
            self.perform(lambda: self.store.set_board_statistics_window(self.summary["id"],False),sync=False)
        self.root.destroy()
