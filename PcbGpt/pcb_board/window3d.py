from queue import Empty, SimpleQueue
from threading import Event, Thread
import tkinter as tk
from tkinter import messagebox, ttk

from neuroboard.theme import BUTTON, FIELD, INK, MUTED, PAGE, PANEL, label, panel
from SchemGpt.pcb_schematic.ink_image import pillow

from . import view3d


class Board3DWindow:
    def __init__(self, root, store, close):
        self.store = store
        self.window = tk.Toplevel(root, background=PAGE)
        self.window.title("3D-просмотр платы")
        self.window.geometry(f"{min(1150,root.winfo_screenwidth()-64)}x{min(760,root.winfo_screenheight()-90)}")
        self.window.minsize(580,380)
        self.window.protocol("WM_DELETE_WINDOW", close)
        self.window.bind("<Escape>", lambda _: close())
        self.camera = dict(view3d.DEFAULT_VIEW_3D)
        self.key = self.scene = self.frame = self.overview = self.photo = None
        self.cancel = Event()
        self.board = self.project = None
        self.pending = {}
        self.drag = None
        self.request = None
        self.open_request = None
        self.busy = False
        self.ready = False
        self.results = SimpleQueue()
        self.collect_id = self.preview_id = self.settle_id = self.save_id = None

        bar = panel(self.window,PANEL)
        bar.pack(fill="x")
        self.title = label(bar,"3D-просмотр",12,INK,True)
        self.title.pack(side="left",padx=12,pady=9)
        self.print_button = ttk.Button(bar,text="Печать…",command=self.print_view,state="disabled")
        self.print_button.pack(side="right",padx=(6,12),pady=6)
        ttk.Button(bar,text="Вписать",command=self.fit).pack(side="right",padx=5,pady=6)
        self.thickness = tk.StringVar(bar,value="1.5")
        style = ttk.Style(bar)
        style.configure("Board3D.TSpinbox",fieldbackground=FIELD,foreground=INK,insertcolor=INK,
                        background=BUTTON,arrowcolor=INK,padding=(6,5))
        control = ttk.Spinbox(bar,from_=.1,to=20,increment=.1,width=6,textvariable=self.thickness,
                              command=self.change_thickness,style="Board3D.TSpinbox")
        control.pack(side="right",padx=(0,6))
        label(bar,"Текстолит, мм",10,MUTED).pack(side="right",padx=(8,5))
        control.bind("<Return>", self.change_thickness)
        control.bind("<FocusOut>", self.change_thickness)
        self.window.bind("<Control-0>",lambda _: self.fit())
        self.window.bind("<Control-p>",lambda _: self.print_view())

        self.status = label(self.window,"",10,MUTED)
        self.status.pack(side="bottom",anchor="w",padx=12,pady=5)
        body = panel(self.window,view3d.BACKGROUND)
        body.pack(fill="both",expand=True)
        self.rulers = [tk.Canvas(body,width=52,background=PANEL,highlightthickness=0) for _ in range(2)]
        self.rulers[0].pack(side="left",fill="y")
        self.rulers[1].pack(side="right",fill="y")
        self.canvas = tk.Canvas(body,background=view3d.BACKGROUND,highlightthickness=0)
        self.canvas.pack(fill="both",expand=True)
        self.image_item = self.canvas.create_image(0,0,anchor="nw")
        self.canvas.bind("<Configure>",lambda _: self.preview_and_settle())
        self.canvas.bind("<MouseWheel>",lambda event: self.zoom_at(event, 1.16 ** (event.delta/120)))
        self.canvas.bind("<Button-4>",lambda event: self.zoom_at(event,1.16))
        self.canvas.bind("<Button-5>",lambda event: self.zoom_at(event,1/1.16))
        for button in (1,3):
            self.canvas.bind(f"<ButtonPress-{button}>",self.start_drag)
            self.canvas.bind(f"<B{button}-Motion>",lambda event,b=button: self.move_drag(event,b))
            self.canvas.bind(f"<ButtonRelease-{button}>",self.end_drag)

    def sync(self, summary, board, state):
        key = summary["id"], summary["revision"]
        new_scene = self.key != key
        if new_scene:
            self.save_camera()
            self.cancel.set()
            self.cancel = Event()
            self.key,self.project,self.board = key,summary,board
            self.scene = self.frame = self.overview = self.photo = None
            self.ready = False
            self.canvas.itemconfigure(self.image_item,image="")
            self.print_button.state(["disabled"])
            self.status.configure(text="Подготовка 3D-вида…")
            self.window.title(f"3D-просмотр · {summary['title']}")
            self.title.configure(text=summary["title"])
            self.store.report_board_3d(*key,state="loading")
        camera = {name: self.pending.get(name,state[name]) for name in view3d.VIEW_3D_FIELDS}
        changed = self.camera != camera
        if new_scene or self.camera["thickness_mm"] != camera["thickness_mm"]:
            self.thickness.set(f"{camera['thickness_mm']:g}")
        self.camera = camera
        if self.open_request != state["request"]:
            self.open_request = state["request"]
            self.window.deiconify()
            self.window.lift()
        if new_scene:
            self.queue_render(False)
        elif changed:
            self.preview_and_settle()

    def change_thickness(self,_=None):
        if not self.project:
            return
        try:
            thickness = view3d.checked_camera({"thickness_mm":float(self.thickness.get().replace(",","."))})
        except ValueError:
            self.thickness.set(f"{self.camera['thickness_mm']:g}")
            self.window.bell()
            return
        if thickness["thickness_mm"] != self.camera["thickness_mm"]:
            self.update_camera(thickness)
        self.thickness.set(f"{self.camera['thickness_mm']:g}")

    def fit(self):
        zoom = view3d.fit_zoom(self.scene,self.camera,*self.size()) if self.scene is not None else 1
        self.update_camera({"zoom":zoom,"pan":[0,0]})

    def size(self):
        return self.canvas.winfo_width(),self.canvas.winfo_height()

    @staticmethod
    def pan_bounds(pan):
        return [max(-16,min(16,value)) for value in pan]

    def zoom_at(self,event,factor):
        width,height = self.size()
        old = self.camera["zoom"]
        zoom = min(view3d.MAX_ZOOM,max(view3d.MIN_ZOOM,old*factor))
        if zoom != old:
            px,py = self.camera["pan"]
            x,y = event.x/width-.5,event.y/height-.5
            pan = self.pan_bounds((x+(px-x)*zoom/old,y+(py-y)*zoom/old))
            self.update_camera({"zoom":zoom,"pan":pan})
        return "break"

    def start_drag(self,event):
        self.drag = event.x,event.y

    def move_drag(self,event,button):
        if self.drag is None:
            return
        dx,dy = event.x-self.drag[0],event.y-self.drag[1]
        self.drag = event.x,event.y
        if button == 1:
            azimuth = (self.camera["azimuth"]+dx*.45+180)%360-180
            elevation = max(-90,min(90,self.camera["elevation"]+dy*.35))
            self.update_camera({"azimuth":azimuth,"elevation":elevation},orbit=True)
        else:
            width,height = self.size()
            px,py = self.camera["pan"]
            self.update_camera({"pan":self.pan_bounds((px+dx/width,py+dy/height))})

    def end_drag(self,_):
        self.drag = None
        self.preview_and_settle()

    def update_camera(self, changes, *, orbit=False):
        changes = view3d.checked_camera(changes)
        self.camera.update(changes)
        self.pending.update(changes)
        if self.save_id is not None:
            self.window.after_cancel(self.save_id)
        self.save_id = self.window.after(170,self.save_camera)
        if orbit and self.scene is not None:
            self.queue_render(True)
        self.preview_and_settle()

    def save_camera(self):
        if self.save_id is not None:
            self.window.after_cancel(self.save_id)
            self.save_id = None
        if self.pending and self.project:
            self.store.set_board_3d_view(self.project["id"],**self.pending)
            self.pending.clear()

    def preview_and_settle(self):
        if self.preview_id is None:
            self.preview_id = self.window.after_idle(self.cached_preview)
        if self.settle_id is not None:
            self.window.after_cancel(self.settle_id)
        self.settle_id = self.window.after(145,self.settled)

    def settled(self):
        self.settle_id = None
        if self.key is not None:
            self.queue_render(self.drag is not None)

    def queue_render(self, fast):
        self.request = fast
        self.start_work()

    def start_work(self):
        if self.busy or self.request is None or self.key is None:
            return
        key,scene,board = self.key,self.scene,self.board
        size,camera,fast = self.size(),dict(self.camera),self.request
        if min(size) < 2:
            return
        self.request = None
        self.busy = True
        cancel = self.cancel

        def worker():
            try:
                model = scene if scene is not None else view3d.prepare_scene(board,self.store.library,cancelled=cancel.is_set)
                if cancel.is_set():
                    self.results.put((key,None,None,camera,None))
                    return
                supersample = 2 if not fast and max(size) <= 1440 else 1
                frame = view3d.render_frame(model,camera,tuple(value*supersample for value in size),fast=fast)
                if supersample > 1:
                    _, image = pillow()
                    frame = frame.resize(size,image.Resampling.LANCZOS)
                self.results.put((key,model,frame,camera,None))
            except Exception as error:
                self.results.put((key,None,None,camera,str(error)))

        Thread(target=worker,daemon=True).start()
        self.collect_id = self.window.after(18,self.collect)

    def collect(self):
        self.collect_id = None
        try:
            key,scene,frame,camera,error = self.results.get_nowait()
        except Empty:
            self.collect_id = self.window.after(18,self.collect)
            return
        self.busy = False
        if key == self.key and (frame is not None or error is not None):
            if error is not None:
                self.status.configure(text=error)
                self.store.report_board_3d(*key,state="error",message=error[:400])
                self.request = None
            else:
                self.scene = scene
                self.frame = frame,camera
                if (self.overview is None or not self.same_pose(self.overview[1],camera) or
                        camera["zoom"] < self.overview[1]["zoom"]):
                    self.overview = self.frame
                self.present(frame)
                self.draw_rulers()
                if not self.ready:
                    self.ready = True
                    self.print_button.state(["!disabled"])
                    x,y,u,v = scene.bounds
                    self.status.configure(text=f"{u-x:g} × {v-y:g} мм   ·   Вращение левой кнопкой   ·   Сдвиг правой   ·   Масштаб колесом")
                    self.store.report_board_3d(*key,state="ready",modeled_components=scene.modeled_components,
                                               simplified_components=scene.component_count-scene.modeled_components)
                if self.camera != camera or self.size() != frame.size:
                    self.cached_preview()
        self.start_work()

    def cached_preview(self):
        self.preview_id = None
        if self.scene is None or self.frame is None:
            return
        frame,old_camera = self.frame
        width,height = self.size()
        if min(width,height) < 2:
            return
        if self.same_pose(old_camera,self.camera):
            scale,x,y = view3d.frame_mapping(self.scene,self.camera,width,height)
            old,ox,oy = view3d.frame_mapping(self.scene,old_camera,*frame.size)
            ratio = old/scale
            if (self.overview is not self.frame and self.same_pose(self.overview[1],self.camera) and
                    (ox-x*ratio < -1 or oy-y*ratio < -1 or ox+(width-x)*ratio > frame.width+1 or
                     oy+(height-y)*ratio > frame.height+1)):
                frame,overview_camera = self.overview
                old,ox,oy = view3d.frame_mapping(self.scene,overview_camera,*frame.size)
                ratio = old/scale
            _,image = pillow()
            preview = frame.transform((width,height),image.Transform.AFFINE,
                (ratio,0,ox-x*ratio,0,ratio,oy-y*ratio),image.Resampling.BILINEAR,fillcolor=view3d.BACKGROUND)
            self.present(preview)
        self.draw_rulers()

    @staticmethod
    def same_pose(a,b):
        return all(a[name] == b[name] for name in ("azimuth","elevation","thickness_mm"))

    def present(self, frame):
        if self.photo is None or (self.photo.width(),self.photo.height()) != frame.size:
            from PIL import ImageTk

            self.photo = ImageTk.PhotoImage(frame,master=self.canvas)
            self.canvas.itemconfigure(self.image_item,image=self.photo)
        else:
            self.photo.paste(frame)

    def draw_rulers(self):
        width,height = self.size()
        scale,_,center = view3d.frame_mapping(self.scene,self.camera,width,height)
        ticks = view3d.ruler_ticks(height,scale,center)
        for i,ruler in enumerate(self.rulers):
            x,direction = (51,-1) if i == 0 else (0,1)
            anchor = "e" if i == 0 else "w"
            ruler.delete("all")
            ruler.create_line(x,0,x,height,fill="#4b6269")
            ruler.create_text(x+11*direction,13,text="мм",anchor=anchor,fill=MUTED,font=("Segoe UI",9))
            for y,number in ticks:
                ruler.create_line(x,y,x+(4 if number is None else 9)*direction,y,fill=MUTED)
                if number is not None:
                    ruler.create_text(x+12*direction,y,text=number,anchor=anchor,fill=INK,font=("Segoe UI",9))

    def print_view(self):
        if not self.ready:
            return
        self.change_thickness()
        self.save_camera()
        width,height = self.size()
        factor = 2100/max(width,height)
        try:
            frame = view3d.image_with_rulers(self.scene,self.camera,max(320,round(width*factor)),max(320,round(height*factor)))
            view3d.print_image(frame,f"{self.project['title']} · 3D",owner=self.window.winfo_id())
        except (OSError,ValueError) as error:
            messagebox.showerror("Печать 3D-вида",str(error),parent=self.window)

    def destroy(self):
        self.cancel.set()
        self.save_camera()
        for callback in (self.collect_id,self.preview_id,self.settle_id):
            if callback is not None:
                self.window.after_cancel(callback)
        self.window.destroy()
