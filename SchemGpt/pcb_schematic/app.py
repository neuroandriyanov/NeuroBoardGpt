from datetime import datetime
from pathlib import Path
from sqlite3 import Error as DatabaseError
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from uuid import uuid4

from neuroboard.theme import (ACCENT, HEADER, INK, LINE, MUTED, PAGE, label, panel,
                              status_image, styles, workspace_header)
from LibGpt.pcb_library.geometry import LibraryError
from LibGpt.pcb_library.taxonomy import CATEGORIES, TYPE_LABELS

from .component_preview import SymbolThumbnail
from .component_search import COMPONENT_QUERY_LIMIT
from .corrections import snapshot
from .drawing import COLORS, render
from .ink_image import MAX_IMAGES, MAX_IMAGE_BYTES, encode_clipboard, grab_clipboard, pillow
from .ink_text import FONT_PX, LINE_PX, checked_texts, lines_for
from .mcp import native_print
from .model import ESKD_STAMPS, PAPER, unit_symbols
from .net_highlight import highlight_items, net_at
from .report_dialog import show_statistics
from .reports import REPORTS
from .store import FILE_EXT, PEN_MAX, PEN_MIN, SKETCH_HEIGHT, SKETCH_WIDTH


DESK = PAGE
TITLES = {"eskd_auto":"ЕСКД · автоматически", "eskd_1":"ЕСКД · форма 1", "eskd_2a":"ЕСКД · форма 2а",
          "standard":"Полный", "compact":"Компактный", "none":"Без штампа"}
ORIENTATIONS = {"landscape":"Альбомная", "portrait":"Книжная"}
SCHEMATIC_FILES = [("Схемы PCB",f"*{FILE_EXT}")]
NET_HIGHLIGHT_COLORS = {**COLORS, "wire": "#bd3c14", "port": "#bd3c14", "symbol": "#bd3c14"}


def paint_scene(canvas,items,scale,left,top,colors=COLORS,*,tags=()):
    anchors = {"start":"w","middle":"center","end":"e"}
    for kind,*values in items:
        if kind == "path":
            points,tone,stroke,closed,fill = values
            pixels = [coord for x,y in points for coord in (left+scale*x,top+scale*y)]
            if closed:
                canvas.create_polygon(pixels,fill=colors[tone] if fill else "",outline=colors[tone],
                                      width=max(1,scale*stroke),joinstyle="round",tags=tags)
            else:
                canvas.create_line(pixels,fill=colors[tone],width=max(1,scale*stroke),capstyle="round",
                                   joinstyle="round",tags=tags)
        elif kind == "dot":
            x,y,radius,tone = values
            px,py,r = left+x*scale,top+y*scale,radius*scale
            canvas.create_oval(px-r,py-r,px+r,py+r,fill=colors[tone],outline="",tags=tags)
        else:
            x,y,value,height,tone,anchor,bold = values
            canvas.create_text(left+x*scale,top+y*scale,text=value,fill=colors[tone],anchor=anchors[anchor],
                               font=("Segoe UI",-max(5,round(height*scale)),"bold" if bold else "normal"),tags=tags)


class SheetCanvas(tk.Canvas):
    def __init__(self, parent, zoom_label):
        super().__init__(parent, background=DESK, highlightthickness=0, takefocus=True)
        self.scene = None
        self.zoom_label = zoom_label
        self.zoom = 1
        self.pan = (0,0)
        self.drag = None
        self.mark_at = None
        self.view_scope = None
        self.view_changed = None
        self.view_request = None
        self.component_bounds = None
        self.net_highlight = None
        self.hover_highlight = None
        self.bind("<Configure>", lambda _: self.request_draw())
        self.bind("<Motion>", self.hover_net)
        self.bind("<Leave>", self.leave_net)
        self.bind("<MouseWheel>",self.zoom_at)
        self.bind("<Button-4>",self.zoom_at)
        self.bind("<Button-5>",self.zoom_at)
        for button in (1, 2, 3):
            self.bind(f"<ButtonPress-{button}>", self.start_pan)
            self.bind(f"<B{button}-Motion>", self.move_pan)
            self.bind(f"<ButtonRelease-{button}>", lambda _: setattr(self, "drag", None))
        self.bind("<Double-Button-1>",self.double_click)

    def double_click(self,event):
        if self.mark_at is None:
            self.fit()
        else:
            self.start_pan(event)

    def fit(self, *, notify=True):
        self.pan = 0,0
        self.zoom = 1
        self.draw()
        if notify:
            self.notify_view()

    def apply_view(self, scope, view):
        if self.view_scope != scope:
            self.leave_net()
            if self.view_request is not None:
                self.after_cancel(self.view_request)
                self.view_request = None
            self.view_scope = scope
        zoom, pan = view["zoom"], tuple(view["pan"])
        if self.view_request is None and (zoom, pan) != (self.zoom, self.pan):
            self.zoom, self.pan = zoom, pan
            self.request_draw()
        self.show_net(view.get("net_highlight"))

    def show_net(self, highlight):
        if self.net_highlight != highlight:
            if self.hover_highlight != highlight:
                self.hover_highlight = None
            self.net_highlight = highlight
            self.draw_net_highlight()

    def hover_net(self, event):
        if self.scene is None or self.drag is not None or self.mark_at is not None:
            return
        scale, (left, top) = self.transform()
        x, y = (event.x - left) / scale, (event.y - top) / scale
        name = None
        if 0 <= x <= self.scene.width and 0 <= y <= self.scene.height:
            name = net_at(self.scene, x, y, min(2, 5 / scale))
        if name is None:
            self.leave_net()
        elif not self.hover_highlight or self.hover_highlight["name"] != name:
            self.hover_highlight = {"name": name, "at": [round(x, 2), round(y, 2)]}
            self.publish_net(self.hover_highlight)

    def leave_net(self, _=None):
        if self.hover_highlight is not None and self.net_highlight == self.hover_highlight:
            self.publish_net(None)
        self.hover_highlight = None

    def publish_net(self, highlight):
        if self.view_scope is not None and self.view_changed is not None:
            try:
                highlight = self.view_changed(self.view_scope, net_highlight=highlight)["net_highlight"]
            except (DatabaseError, LibraryError):
                self.hover_highlight = None
                return
        self.show_net(highlight)

    def draw_net_highlight(self):
        self.delete("net-highlight")
        if self.scene is not None and self.net_highlight is not None:
            items = self.scene.net_items.get(self.net_highlight["name"], ())
            scale, (left, top) = self.transform()
            paint_scene(self, highlight_items(items), scale, left, top, NET_HIGHLIGHT_COLORS,
                        tags=("net-highlight",))

    def notify_view(self):
        if self.view_scope is not None and self.view_changed is not None:
            if self.view_request is not None:
                self.after_cancel(self.view_request)
            self.view_request = self.after(160, self.publish_view)

    def publish_view(self):
        self.view_request = None
        self.view_changed(self.view_scope, zoom=self.zoom, pan=list(self.pan))

    def transform(self):
        w,h = self.winfo_width(), self.winfo_height()
        scale = max(.01,min((w-44)/self.scene.width,(h-36)/self.scene.height))*self.zoom
        return scale, ((w-scale*self.scene.width)/2+self.pan[0],(h-scale*self.scene.height)/2+self.pan[1])

    def start_pan(self,event):
        self.focus_set()
        self.leave_net()
        if self.mark_at is not None and event.num == 1:
            self.drag = None
            if self.scene is not None:
                scale,(left,top) = self.transform()
                x,y = (event.x-left)/scale,(event.y-top)/scale
                if 0<=x<=self.scene.width and 0<=y<=self.scene.height:
                    self.mark_at(x,y)
            return "break"
        self.drag = event.x,event.y

    def move_pan(self,event):
        if self.drag is not None:
            dx,dy = self.drag
            self.pan = self.pan[0]+event.x-dx,self.pan[1]+event.y-dy
            self.drag = event.x,event.y
            self.request_draw()
            self.notify_view()

    def zoom_at(self,event):
        if self.scene is None:
            return
        old = self.zoom
        direction = getattr(event,"delta",0) > 0 or event.num == 4
        self.zoom = min(14,max(.55,old*(1.19 if direction else 1/1.19)))
        if self.zoom == old:
            return
        ratio = self.zoom/old
        x,y = event.x-self.winfo_width()/2, event.y-self.winfo_height()/2
        self.pan = self.pan[0]*ratio + x*(1-ratio), self.pan[1]*ratio + y*(1-ratio)
        self.request_draw()
        self.notify_view()

    def request_draw(self):
        self.draw()

    def component_box(self):
        scale, (left, top) = self.transform()
        x0, y0, x1, y1 = self.component_bounds
        return left + x0 * scale, top + y0 * scale, left + x1 * scale, top + y1 * scale

    def show_component(self, bounds, *, reveal=False):
        changed = self.component_bounds != bounds
        self.component_bounds = bounds
        if reveal and bounds is not None:
            x0, y0, x1, y1 = self.component_box()
            width, height = self.winfo_width(), self.winfo_height()
            if not (12 <= x0 <= x1 <= width - 12 and 12 <= y0 <= y1 <= height - 12):
                self.pan = self.pan[0] + (width - x0 - x1) / 2, self.pan[1] + (height - y0 - y1) / 2
                self.request_draw()
                self.notify_view()
                return
        if changed:
            self.draw_component_highlight()

    def draw_component_highlight(self):
        tag = "component_highlight"
        self.delete(tag)
        if self.scene is not None and self.component_bounds is not None:
            x0, y0, x1, y1 = self.component_box()
            self.create_rectangle(x0 - 5, y0 - 5, x1 + 5, y1 + 5, outline="#c63845", width=2, tags=tag)

    def draw(self):
        self.delete("all")
        if self.scene is None:
            return
        scale,(left,top) = self.transform()
        right,bottom = left+scale*self.scene.width,top+scale*self.scene.height
        self.create_rectangle(left+3,top+4,right+3,bottom+4,fill="#c4d1dc",outline="")
        self.create_rectangle(left,top,right,bottom,fill=COLORS["paper"],outline="#cbd9e1")
        if scale*5 >= 9:
            dx = 5*scale
            start_x = max(1,int((0-left)/dx))
            start_y = max(1,int((0-top)/dx))
            end_x = min(int(self.scene.width/5),int((self.winfo_width()-left)/dx)+1)
            end_y = min(int(self.scene.height/5),int((self.winfo_height()-top)/dx)+1)
            for x in range(start_x,end_x):
                for y in range(start_y,end_y):
                    px,py = left+x*dx,top+y*dx
                    self.create_oval(px-.65,py-.65,px+.65,py+.65,fill="#d4e2e8",outline="")
        paint_scene(self,self.scene.items,scale,left,top)
        self.draw_net_highlight()
        self.zoom_label.configure(text=f"{self.zoom:.0%}")
        self.draw_component_highlight()


class InkCanvas(tk.Canvas):
    def __init__(self,parent,*,context=None,pen_width,zoom_text,changed,request_text):
        super().__init__(parent,background=DESK, highlightthickness=0,takefocus=True,cursor="pencil")
        self.context = context
        self.pen_width = pen_width
        self.zoom_text = zoom_text
        self.changed = changed
        self.items = []
        self.request_text = request_text
        self.text_mode = False
        self.pointer = (24,24)
        self.erased = []
        self.stroke = None
        self.ink = None
        self.selected_picture = None
        self.picture_drag = None
        self.picture_handles = ()
        self.photo_images = []
        self.zoom = 1
        self.pan = (0,0)
        self.drag = None
        self.bind("<Configure>",lambda _: self.draw())
        self.bind("<ButtonPress-1>",self.begin)
        self.bind("<B1-Motion>",self.move)
        self.bind("<ButtonRelease-1>",self.end)
        self.bind("<Control-ButtonPress-1>",self.select_picture)
        self.bind("<Motion>",self.remember_pointer)
        for shortcut in ("<Control-v>","<Shift-Insert>","<<Paste>>"):
            self.bind(shortcut,self.paste)
        self.bind("<MouseWheel>",self.zoom_at)
        self.bind("<Button-4>",self.zoom_at)
        self.bind("<Button-5>",self.zoom_at)
        for button in (2,3):
            self.bind(f"<ButtonPress-{button}>",self.start_pan)
            self.bind(f"<B{button}-Motion>",self.move_pan)
            self.bind(f"<ButtonRelease-{button}>",self.end_pan)

    def paper(self):
        w,h = self.winfo_width(),self.winfo_height()
        scale = max(.01,min((w-32)/SKETCH_WIDTH,(h-26)/SKETCH_HEIGHT))*self.zoom
        return (w-SKETCH_WIDTH*scale)/2+self.pan[0],(h-SKETCH_HEIGHT*scale)/2+self.pan[1],scale

    def fit(self):
        self.zoom = 1
        self.pan = (0,0)
        self.zoom_text.set("100%")
        self.draw()

    def zoom_at(self,event):
        if self.stroke is not None or self.picture_drag is not None:
            return
        delta = getattr(event,"delta",0)
        steps = delta/120 if delta else {4:1,5:-1}.get(getattr(event,"num",None),0)
        zoom = max(.4,min(5,self.zoom*1.2**steps))
        ratio = zoom/self.zoom
        x,y = event.x-self.winfo_width()/2,event.y-self.winfo_height()/2
        self.pan = self.pan[0]*ratio + x*(1-ratio),self.pan[1]*ratio + y*(1-ratio)
        self.zoom = zoom
        self.zoom_text.set(f"{zoom:.0%}")
        self.draw()

    def start_pan(self,event):
        if self.stroke is None and self.picture_drag is None:
            self.drag = event.x,event.y
            self.configure(cursor="fleur")

    def move_pan(self,event):
        if self.drag is not None:
            x,y = self.drag
            self.pan = self.pan[0]+event.x-x,self.pan[1]+event.y-y
            self.drag = event.x,event.y
            self.draw()

    def end_pan(self,_event):
        self.drag = None
        self.configure(cursor="crosshair" if self.text_mode else "pencil")

    def point(self,event,clamp=False):
        x,y,s = self.paper()
        px,py = (event.x-x)/s,(event.y-y)/s
        if clamp:
            return min(max(0,px),SKETCH_WIDTH),min(max(0,py),SKETCH_HEIGHT)
        return (px,py) if 0<=px<=SKETCH_WIDTH and 0<=py<=SKETCH_HEIGHT else None

    def begin(self,event):
        if not self.text_mode and self.start_picture_drag(event):
            return
        at = self.point(event)
        if at is None or self.drag is not None:
            return
        self.pointer = at
        self.focus_set()
        if self.text_mode:
            self.request_text(at)
            return
        self.stroke = {"width":self.pen_width.get(),"points":[at]}
        self.items.append(self.stroke)
        self.ink = self.draw_stroke(self.stroke)
        self.changed()

    def move(self,event):
        if self.picture_drag is not None:
            self.move_picture(event)
            return
        if self.stroke is None:
            return
        points = self.stroke["points"]
        at = self.point(event,clamp=True)
        if at == points[-1]:
            return
        points.append(at)
        self.coords(self.ink,*self.pixels(points))

    def end(self,event):
        self.move(event)
        self.stroke = self.ink = None
        if self.picture_drag is not None:
            self.picture_drag = None
            self.configure(cursor="pencil")

    def remember_pointer(self,event):
        at = self.point(event)
        if at is not None:
            self.pointer = at
        if not (self.text_mode or self.stroke is not None or self.drag or self.picture_drag):
            cursor = {"move":"fleur","resize":"size_nw_se"}.get(self.picture_handle(event),"pencil")
            if self.cget("cursor") != cursor:
                self.configure(cursor=cursor)

    def set_text_mode(self,enabled):
        self.text_mode = enabled
        self.configure(cursor="crosshair" if enabled else "pencil")

    @property
    def strokes(self):
        return [item for item in self.items if "points" in item]

    @property
    def texts(self):
        return [item for item in self.items if "text" in item]

    @property
    def pictures(self):
        return [item for item in self.items if "image" in item]

    @property
    def images(self):
        return [{key:item[key] for key in ("at","width","png_base64")} for item in self.pictures]

    def add_text(self,at,value):
        note = checked_texts([*self.texts,{"at":list(at),"text":value}])[-1]
        self.items.append(note)
        self.redraw_ink()

    def paste(self,_event=None,*,image_only=False):
        try:
            picture = grab_clipboard()
        except (LibraryError,OSError) as error:
            if image_only:
                messagebox.showerror("Вставить",str(error),parent=self.winfo_toplevel())
                return "break"
            picture = None
        if picture is not None:
            try:
                self.add_picture(picture)
            except LibraryError as error:
                messagebox.showerror("Вставить",str(error),parent=self.winfo_toplevel())
            return "break"
        if image_only:
            messagebox.showinfo("Вставить","В буфере обмена нет картинки.",parent=self.winfo_toplevel())
            return "break"
        try:
            value = self.clipboard_get()
        except tk.TclError:
            return "break"
        if value.strip():
            try:
                self.add_text(self.pointer,value)
            except LibraryError as error:
                messagebox.showerror("Текст",str(error),parent=self.winfo_toplevel())
        return "break"

    def add_picture(self,image):
        pictures = self.pictures
        if len(pictures)>=MAX_IMAGES:
            raise LibraryError(f"В один рисунок можно вставить до {MAX_IMAGES} картинок.")
        remaining = MAX_IMAGE_BYTES-sum(item["bytes"] for item in pictures)
        image,png,size = encode_clipboard(image,remaining)
        ratio = image.height/image.width
        width = min(image.width,SKETCH_WIDTH*.75,SKETCH_HEIGHT*.75/ratio)
        item = {"image":image,"png_base64":png,"bytes":size,"width":width,
                "at":[(SKETCH_WIDTH-width)/2,(SKETCH_HEIGHT-width*ratio)/2]}
        self.items.append(item)
        self.selected_picture = item
        self.focus_set()
        self.redraw_ink()

    @staticmethod
    def picture_box(item):
        x,y = item["at"]
        width = item["width"]
        image = item["image"]
        return x,y,width,width*image.height/image.width

    def select_picture(self,event):
        self.selected_picture = None
        at = self.point(event)
        if at is not None:
            for picture in reversed(self.pictures):
                x,y,w,h = self.picture_box(picture)
                if x<=at[0]<=x+w and y<=at[1]<=y+h:
                    self.selected_picture = picture
                    break
        self.focus_set()
        self.draw()
        return "break"

    def picture_handle(self,event):
        for kind,x,y in self.picture_handles:
            if abs(event.x-x)<=8 and abs(event.y-y)<=8:
                return kind
        return None

    def start_picture_drag(self,event):
        kind = self.picture_handle(event)
        if kind is None:
            return False
        self.picture_drag = kind,self.point(event,clamp=True),self.picture_box(self.selected_picture)
        self.configure(cursor="fleur" if kind=="move" else "size_nw_se")
        self.focus_set()
        return True

    def move_picture(self,event):
        kind,start,(x,y,w,h) = self.picture_drag
        px,py = self.point(event,clamp=True)
        dx,dy = px-start[0],py-start[1]
        item = self.selected_picture
        if kind == "move":
            item["at"] = [max(0,min(SKETCH_WIDTH-w,x+dx)),max(0,min(SKETCH_HEIGHT-h,y+dy))]
        else:
            # Project the mouse motion onto the diagonal to keep the aspect ratio.
            width = w*(1+(w*dx+h*dy)/(w*w+h*h))
            maximum = min(SKETCH_WIDTH-x,(SKETCH_HEIGHT-y)*w/h)
            item["width"] = max(min(12,maximum),min(maximum,width))
        self.draw()

    def undo(self):
        if self.items:
            self.items.pop()
        elif self.erased:
            self.items = self.erased.pop()
        else:
            return
        self.redraw_ink()

    def clear_ink(self):
        if self.items:
            self.erased.append(self.items)
            self.items = []
            self.redraw_ink()

    def redraw_ink(self):
        self.stroke = self.ink = None
        self.picture_drag = None
        if not any(item is self.selected_picture for item in self.items):
            self.selected_picture = None
        self.changed()
        self.draw()

    def pixels(self,points):
        x,y,s = self.paper()
        data = [coord for px,py in points for coord in (x+px*s,y+py*s)]
        if len(data)==2:
            data.extend((data[0]+.01,data[1]))
        return data

    def draw_stroke(self,stroke):
        ink = "#a12e53" if self.context else "#233c4f"
        return self.create_line(*self.pixels(stroke["points"]),fill=ink,width=max(1,stroke["width"]*self.paper()[2]),
                                capstyle="round",joinstyle="round")

    def draw_picture(self,picture,left,top,scale):
        _,pil = pillow()
        from PIL import ImageTk

        x,y,w,h = self.picture_box(picture)
        l,t = round(left+x*scale),round(top+y*scale)
        r,b = max(l+1,round(left+(x+w)*scale)),max(t+1,round(top+(y+h)*scale))
        cl,ct = max(0,l),max(0,t)
        cr,cb = min(self.winfo_width(),r),min(self.winfo_height(),b)
        if cl>=cr or ct>=cb:
            return
        src = picture["image"]
        sx,sy = src.width/(r-l),src.height/(b-t)
        crop = ((cl-l)*sx,(ct-t)*sy,min(src.width,(cr-l)*sx),min(src.height,(cb-t)*sy))
        visible = src.resize((cr-cl,cb-ct),pil.Resampling.BILINEAR,box=crop)
        photo = ImageTk.PhotoImage(visible,master=self)
        self.photo_images.append(photo)
        self.create_image(cl,ct,image=photo,anchor="nw")

    def draw(self):
        self.delete("all")
        self.photo_images.clear()
        self.picture_handles = ()
        x,y,s = self.paper()
        w,h = SKETCH_WIDTH*s,SKETCH_HEIGHT*s
        self.create_rectangle(x+3,y+4,x+w+3,y+h+4,fill="#c4d1dc",outline="")
        self.create_rectangle(x,y,x+w,y+h,fill="#fff",outline=LINE)
        if self.context:
            paint_scene(self,self.context["items"],s,x,y)
            for bounds in ((0,0,self.winfo_width(),y),(0,y,x,y+h),
                           (x+w,y,self.winfo_width(),y+h),(0,y+h,self.winfo_width(),self.winfo_height())):
                self.create_rectangle(*bounds,fill=DESK,outline="")
        for picture in self.pictures:
            self.draw_picture(picture,x,y,s)
        if self.context:
            mx,my = self.context["marker"]
            px,py = x+mx*s,y+my*s
            self.create_oval(px-8,py-8,px+8,py+8,outline="#a12e53",width=1.5)
        for stroke in self.strokes:
            ident = self.draw_stroke(stroke)
            if stroke is self.stroke:
                self.ink = ident
        font = ("Segoe UI",-max(1,round(FONT_PX*s)))
        ink = "#a12e53" if self.context else "#233c4f"
        for note in self.texts:
            px,py = note["at"]
            for index,line in enumerate(lines_for(note["text"])):
                self.create_text(x+px*s,y+(py+index*LINE_PX)*s,text=line,font=font,fill=ink,anchor="nw")
        if self.selected_picture is not None:
            px,py,pw,ph = self.picture_box(self.selected_picture)
            l,t,r,b = x+px*s,y+py*s,x+(px+pw)*s,y+(py+ph)*s
            self.create_rectangle(l,t,r,b,outline=ACCENT,dash=(4,3))
            self.picture_handles = (("resize",r,b),("move",l,t))
            for kind,hx,hy in self.picture_handles:
                self.create_rectangle(hx-5,hy-5,hx+5,hy+5,fill=COLORS["paper"],outline=ACCENT,width=2)
                if kind == "resize":
                    self.create_line(hx-2,hy-2,hx+2,hy+2,fill=ACCENT)
                else:
                    self.create_line(hx-3,hy,hx+3,hy,fill=ACCENT)
                    self.create_line(hx,hy-3,hx,hy+3,fill=ACCENT)


class Editor:
    def __init__(self,root,store):
        self.root,self.store = root,store
        self.summary = self.doc = None
        self.sheet_ids = []
        self.event_id = self.catalogue_event = None
        self.poll_request = None
        self.sheet_id = self.mode = None
        self.workspace_view = {}
        self.component_search_marker = None
        self.dismiss_ink = self.sketch_project = None
        self.pen_width = tk.IntVar(root,value=store.ink_pen_width())
        self.library_items = {}
        self.card_units = {}
        root.title("SchemGpt — Редактор схем")
        ww,hh = root.winfo_screenwidth(),root.winfo_screenheight()
        w,h = min(1450,ww-60),min(920,hh-90)
        root.geometry(f"{w}x{h}+{max(8,(ww-w)//2)}+{max(8,(hh-h)//2-15)}")
        root.minsize(970,560)
        root.configure(background=PAGE)
        root.protocol("WM_DELETE_WINDOW",self.close)
        styles(root)
        self.make_header()
        self.make_log()
        self.make_workspace()
        root.bind("<Control-p>",lambda _: self.print_dialog())
        root.bind("<Control-n>",lambda _: self.new_project())
        root.bind("<Control-o>",lambda _: self.open_project())
        root.bind("<Control-s>",lambda _: self.save_project())
        root.bind("<Control-Shift-S>",lambda _: self.save_project(save_as=True))
        root.bind("<Control-0>",lambda _: self.sheet_canvas.fit())
        root.bind("<Control-f>",self.focus_component_search)
        root.bind("<Escape>",lambda _: self.escape())
        self.refresh_catalogue()
        if self.store.state()["project"] is None:
            self.store.create("Новая схема")
        self.poll()

    def make_header(self):
        bar = workspace_header(self.root, "SCHEMGPT", "Редактор схем")
        for title,command in (("Новая схема",self.new_project),("Открыть",self.open_project),("Сохранить",self.save_project)):
            ttk.Button(bar,text=title,width=0,style="Toolbar.TButton",command=command).pack(side="left",padx=(0,5))
        ttk.Button(bar,text="Печать…",width=0,style="Toolbar.TButton",command=self.print_dialog).pack(side="right",padx=(0,17))
        self.sketch_button = ttk.Button(bar,text="Эскиз",width=0,style="Toolbar.Accent.TButton",command=self.request_sketch)
        self.sketch_button.pack(side="right",padx=(0,9))
        self.correction_button = ttk.Button(bar,text="Правка",width=0,style="Toolbar.TButton",command=self.toggle_correction)
        self.correction_button.pack(side="right",padx=(0,6))
        for title, command in (
            ("Заказ…", lambda: self.export_report("order")),
            ("Пайка…", lambda: self.export_report("soldering")),
            ("Статистика", self.show_statistics),
        ):
            ttk.Button(bar, text=title, width=0, style="Toolbar.TButton", command=command).pack(side="right", padx=(0, 5))

    def make_log(self):
        self.icons = {
            "info":status_image(self.root,"#267b86",[(7,4),(7,7),(7,8),(7,9),(7,10)]),
            "warning":status_image(self.root,"#ad7128",[(7,4),(7,5),(7,6),(7,7),(7,10)]),
            "error":status_image(self.root,"#af4953",[(5,5),(6,6),(7,7),(8,8),(9,9),(5,9),(6,8),(8,6),(9,5)]),
        }
        box = panel(self.root)
        box.pack(side="bottom",fill="x",padx=14,pady=(0,12))
        self.log = ttk.Treeview(box,columns=("time","message"),show="tree headings",height=3,takefocus=False)
        self.log.heading("#0",text="")
        self.log.column("#0",width=37,stretch=False)
        self.log.heading("time",text="Время",anchor="w")
        self.log.column("time",width=90,stretch=False)
        self.log.heading("message",text="Событие",anchor="w")
        self.log.column("message",width=500,stretch=True)
        scroll = ttk.Scrollbar(box,orient="vertical",command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        self.log.pack(fill="x",expand=True)

    def make_workspace(self):
        work = panel(self.root,PAGE)
        work.pack(fill="both",expand=True,padx=14,pady=(12,9))
        nav = panel(work,width=248)
        nav.pack(side="left",fill="y",padx=(0,10))
        nav.pack_propagate(False)
        label(nav,"Компоненты",12,INK,True).pack(anchor="w",padx=13,pady=(13,8))
        self.query = tk.StringVar()
        search = ttk.Entry(nav,textvariable=self.query)
        search.pack(fill="x",padx=12,pady=(0,7))
        self.query.trace_add("write", self.change_catalogue_query)
        tree_frame = panel(nav)
        tree_frame.pack(fill="both",expand=True,padx=4)
        self.tree = ttk.Treeview(tree_frame,show="tree",style="Catalogue.Treeview",selectmode="browse")
        scroll = ttk.Scrollbar(tree_frame,orient="vertical",command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        self.tree.pack(side="left",fill="both",expand=True)
        self.tree.bind("<<TreeviewSelect>>",self.catalogue_preview)
        self.card_panel = panel(nav)
        self.card_name = label(self.card_panel,"",10,INK,True,anchor="w",wraplength=220,justify="left")
        self.card_name.pack(fill="x",padx=3)
        self.card_label = label(self.card_panel,"",9,MUTED,anchor="w",wraplength=220,justify="left")
        self.card_label.pack(fill="x",padx=3,pady=(1,5))
        self.card_section = ttk.Combobox(self.card_panel,state="readonly",style="Schematic.TCombobox")
        self.card_section.bind("<<ComboboxSelected>>",lambda _:self.choose_card_section())
        self.card_preview = SymbolThumbnail(self.card_panel,height=155,cursor="hand2")
        self.card_preview.bind("<Double-Button-1>",lambda _:self.enlarge_symbol())
        desk = panel(work)
        desk.pack(fill="both",expand=True)
        controls = panel(desk,height=43)
        controls.pack(fill="x")
        controls.pack_propagate(False)
        self.sheet_title = label(controls,"",10,INK,True,width=15,anchor="w")
        self.sheet_title.pack(side="left",padx=(11,4))
        self.page_format = self.page_option(controls,tuple(PAPER),4,"format")
        self.page_orientation = self.page_option(controls,tuple(ORIENTATIONS.values()),11,"orientation")
        self.page_stamp = self.page_option(controls,tuple(TITLES.values()),19,"stamp")
        self.zoom = ttk.Button(controls,text="100%",style="View.TButton",command=lambda: self.sheet_canvas.fit())
        self.zoom.pack(side="right",padx=8)
        find = panel(desk)
        find.pack(fill="x")
        label(find, "Поиск по схеме", 9, MUTED).pack(side="left", padx=(11, 6), pady=4)
        self.component_query = tk.StringVar(self.root)
        self.component_search = ttk.Entry(find, textvariable=self.component_query, width=18)
        self.component_search.pack(side="left", padx=(0, 5), pady=4)
        self.component_search.bind("<Return>", self.find_component)
        self.component_search.bind("<Escape>", self.clear_component_search)
        ttk.Button(find, text="Найти", style="Toolbar.TButton", command=self.find_component).pack(side="left")
        self.component_search_status = label(find, "", 9, MUTED)
        self.component_search_status.pack(side="left", padx=8)
        self.make_sheet_tabs(desk)
        self.sheet_canvas = SheetCanvas(desk,self.zoom)
        self.sheet_canvas.view_changed = lambda scope, **view: self.store.set_schematic_view(*scope, **view)
        self.sheet_canvas.pack(fill="both",expand=True)

    def page_option(self,controls,values,width,field):
        picker = ttk.Combobox(controls,values=values,width=width,state="readonly",style="Schematic.TCombobox")
        picker.pack(side="left",padx=(0,6))
        picker.bind("<<ComboboxSelected>>",lambda _:self.change_page(field,picker.get()))
        for event in ("<MouseWheel>","<Button-4>","<Button-5>"):
            picker.bind(event,lambda _:"break")
        return picker

    def make_sheet_tabs(self,desk):
        rail = panel(desk,HEADER)
        rail.pack(side="bottom",fill="x")
        self.tab_scroll = ttk.Scrollbar(rail,orient="horizontal")
        self.tab_canvas = tk.Canvas(rail,height=33,background=HEADER,highlightthickness=0,
                                    xscrollcommand=self.tab_scroll.set)
        self.tab_canvas.pack(fill="x",expand=True,padx=(4,0))
        self.tab_scroll.configure(command=self.tab_canvas.xview)
        self.tab_frame = panel(self.tab_canvas,HEADER)
        self.tab_menu = tk.Menu(self.root, tearoff=False, background=HEADER, foreground=INK,
                                activebackground=LINE, activeforeground=INK)
        self.tab_canvas.create_window((0,0),window=self.tab_frame,anchor="nw")
        self.tab_frame.bind("<Configure>",self.prep_tab_scroll)
        self.tab_canvas.bind("<Configure>",self.prep_tab_scroll)

    def prep_tab_scroll(self,_event=None):
        width = self.tab_frame.winfo_reqwidth()
        self.tab_canvas.configure(scrollregion=(0,0,width,self.tab_frame.winfo_reqheight()))
        if width > self.tab_canvas.winfo_width():
            self.tab_scroll.pack(fill="x")
        else:
            self.tab_scroll.pack_forget()

    def show_tabs(self):
        for child in self.tab_frame.winfo_children():
            child.destroy()
        position = 0
        for key,row in self.doc.sheets.items():
            style = "Active.Sheet.TButton" if key == self.sheet_id else "Sheet.TButton"
            title = row["title"] if len(row["title"])<=23 else row["title"][:22]+"…"
            button = ttk.Button(self.tab_frame,text=title,style=style,command=lambda k=key:self.choose_sheet(k))
            button.pack(side="left",padx=(0,3),pady=(3,1))
            button.bind("<Double-Button-1>",lambda _event,k=key:self.rename_sheet(k))
            button.bind("<Button-3>",lambda event,k=key:self.sheet_menu(event,k))
            if key == self.sheet_id:
                position = sum(child.winfo_reqwidth()+3 for child in self.tab_frame.winfo_children()[:-1])
        ttk.Button(self.tab_frame,text="+",width=3,style="Sheet.TButton",command=self.add_sheet).pack(side="left",pady=(3,1))
        self.tab_frame.update_idletasks()
        self.tab_canvas.xview_moveto(position/max(1,self.tab_frame.winfo_reqwidth()))

    def sheet_menu(self,event,key):
        self.tab_menu.delete(0,"end")
        self.tab_menu.add_command(label="Переименовать",command=lambda:self.rename_sheet(key))
        self.tab_menu.add_command(label="Удалить",command=lambda:self.delete_sheet(key),
                                  state="normal" if len(self.sheet_ids)>1 else "disabled")
        try:
            self.tab_menu.tk_popup(event.x_root,event.y_root)
        finally:
            self.tab_menu.grab_release()

    def refresh_catalogue(self):
        open_rows = {row for row in self.library_items if self.tree.exists(row) and self.tree.item(row,"open")}
        query = self.query.get()
        categories = {key:i for i,key in enumerate(CATEGORIES)}
        kinds = {kind:i for labels in TYPE_LABELS.values() for i,kind in enumerate(labels)}
        entries = sorted(self.store.library.list_components(query),
                         key=lambda row:(categories[row["category"]],kinds.get(row["component_type"],999),
                                         (row["display_name"] or row["mpn"]).casefold()))
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        self.library_items = {}
        for row in entries:
            cat,kind = row["category"],row["component_type"]
            if not self.tree.exists(cat):
                self.tree.insert("","end",iid=cat,text=CATEGORIES[cat],open=cat in open_rows or bool(query))
                self.library_items[cat] = None
            parent = cat
            if kind:
                parent = f"{cat}/{kind}"
                if not self.tree.exists(parent):
                    self.tree.insert(cat,"end",iid=parent,text=TYPE_LABELS[cat][kind],open=parent in open_rows or bool(query))
                    self.library_items[parent] = None
            self.tree.insert(parent,"end",iid=row["id"],text=row["display_name"] or row["mpn"])
            self.library_items[row["id"]] = row
        if selected and self.tree.exists(selected[0]):
            self.tree.selection_set(selected[0])
        else:
            self.catalogue_preview()

    def update_catalogue_view(self, **changes):
        if self.summary is not None and self.sheet_id is not None:
            view = self.store.set_schematic_view(self.summary["id"], self.sheet_id, **changes)
            self.apply_catalogue_view(view)

    def change_catalogue_query(self, *_):
        query = self.query.get()[:1000]
        if query != self.workspace_view.get("query"):
            self.update_catalogue_view(query=query)
        self.refresh_catalogue()

    def catalogue_preview(self,event=None):
        selected = self.tree.selection()
        row = self.library_items.get(selected[0]) if selected else None
        if event is not None and selected:
            card_id = row["id"] if row else None
            if card_id != self.workspace_view.get("card_id"):
                self.update_catalogue_view(card_id=card_id)

    def apply_catalogue_view(self, view):
        old = self.workspace_view
        self.workspace_view = {key: view[key] for key in ("card_id", "unit_id", "query")}
        if self.query.get() != view["query"]:
            self.query.set(view["query"])
        if old.get("card_id") == view["card_id"] and old.get("unit_id") == view["unit_id"]:
            return
        card_id = view["card_id"]
        if card_id is not None and self.tree.exists(card_id):
            self.tree.selection_set(card_id)
            self.tree.see(card_id)
        else:
            self.tree.selection_remove(self.tree.selection())
        self.show_catalogue_card(card_id, view["unit_id"])

    def show_catalogue_card(self, card_id, unit_id):
        self.card_section.pack_forget()
        self.card_preview.pack_forget()
        if card_id is None:
            self.card_panel.pack_forget()
            self.card_units = {}
            return
        item = self.store.library.get_component(card_id)
        self.card_panel.pack(fill="x",padx=10,pady=(6,8))
        self.card_name.configure(text=item["design"]["mpn"])
        annotations = [item["footprint"]["name"]]
        if item["design"]["symbol"]:
            self.card_units = unit_symbols(item)
            unit_ids = list(self.card_units)
            idx = unit_ids.index(unit_id) if unit_id in self.card_units else 0
            if len(self.card_units)>1:
                self.card_section.configure(values=[f"{key} · {unit['name']}" for key,unit in self.card_units.items()])
                self.card_section.pack(fill="x",padx=2,pady=(0,5))
                self.card_section.current(idx)
            self.card_preview.pack(fill="x")
            self.card_preview.show(self.card_units[unit_ids[idx]])
        else:
            self.card_units = {}
            annotations.append("УГО отсутствует")
        self.card_label.configure(text=" · ".join(annotations))

    def choose_card_section(self):
        idx = max(0,self.card_section.current()) if len(self.card_units)>1 else 0
        self.update_catalogue_view(unit_id=list(self.card_units)[idx])

    def enlarge_symbol(self):
        if not self.card_units:
            return
        window = tk.Toplevel(self.root)
        window.title(self.card_name.cget("text"))
        window.transient(self.root)
        window.geometry("560x390")
        thumb = SymbolThumbnail(window)
        thumb.pack(fill="both",expand=True,padx=12,pady=12)
        thumb.show(self.card_preview.symbol)
        window.bind("<Escape>",lambda _:window.destroy())

    def new_project(self):
        project = self.summary["id"] if self.summary else None
        current = self.store.file_path(project) if project else None
        filename = filedialog.asksaveasfilename(parent=self.root,title="Сохранить новую схему",defaultextension=FILE_EXT,
                                                  initialdir=str(Path(current).parent if current else self.store.root),
                                                  initialfile=f"Новая схема{FILE_EXT}",filetypes=SCHEMATIC_FILES,
                                                  confirmoverwrite=True)
        if not filename:
            return
        self.perform(lambda:self.store.create(path=filename,overwrite=True))

    def open_project(self):
        filename = filedialog.askopenfilename(parent=self.root,title="Открыть схему",filetypes=SCHEMATIC_FILES)
        if filename:
            self.perform(lambda:self.store.open_file(filename))

    def save_project(self,save_as=False):
        if not self.summary:
            return
        project,rev = self.summary["id"],self.summary["revision"]
        current = self.store.file_path(project)
        filename = None
        if save_as or not current:
            # The native save dialog confirms replacement of a file chosen by the user.
            filename = filedialog.asksaveasfilename(parent=self.root,title="Сохранить схему",defaultextension=FILE_EXT,
                                                      initialfile=Path(current).name if current else "",
                                                      filetypes=SCHEMATIC_FILES,confirmoverwrite=True)
            if not filename:
                return
        self.perform(lambda:self.store.save_file(project,rev,filename,overwrite=bool(filename)))

    def show_statistics(self):
        if self.summary:
            stats = self.perform(lambda: self.store.get_statistics(self.summary["id"]))
            if stats is not None:
                show_statistics(self.root, stats)

    def export_report(self, kind):
        if not self.summary:
            return
        project, rev = self.summary["id"], self.summary["revision"]
        title, suffix, _ = REPORTS[kind]
        current = self.store.file_path(project)
        base = Path(current).stem if current else "Схема"
        path = filedialog.asksaveasfilename(
            parent=self.root, title=title, defaultextension=".xlsx",
            initialdir=str(Path(current).parent if current else self.store.exports),
            initialfile=f"{base} — {suffix}.xlsx", filetypes=[("Книга Excel", "*.xlsx")], confirmoverwrite=True,
        )
        if path:
            self.perform(lambda: self.store.export_report(project, rev, kind, path=path))

    def perform(self,command):
        try:
            result = command()
        except (OSError,ValueError) as error:
            project = self.summary["id"] if self.summary else None
            self.store.log("error",str(error),project)
            messagebox.showerror("Редактор схем",str(error),parent=self.root)
            result = None
        self.sync_view(self.store.state())
        return result

    def choose_sheet(self,key):
        if self.sheet_id != key or self.mode == "sketch":
            self.perform(lambda:self.store.select(self.summary["id"],key,mode="sheet"))

    def focus_component_search(self, _event=None):
        self.component_search.focus_set()
        self.component_search.selection_range(0, "end")
        return "break"

    def find_component(self, _event=None):
        if self.summary is not None:
            raw = self.component_query.get()[:COMPONENT_QUERY_LIMIT]
            query = "".join(char if ord(char) >= 32 else " " for char in raw)
            self.perform(lambda: self.store.find_schematic_component(
                self.summary["id"], query, self.sheet_id, next_match=True))
        return "break"

    def clear_component_search(self, _event=None):
        self.component_query.set("")
        self.find_component()
        self.sheet_canvas.focus_set()
        return "break"

    def apply_component_search(self, search):
        marker = (self.summary["id"], search["revision"], search["request"])
        searched = self.component_search_marker != marker
        if searched:
            self.component_search_marker = marker
            self.component_query.set(search["query"])
            match = search["match"]
            if match is not None:
                sheet_title = self.doc.sheets[match["sheet"]]["title"]
                status = f"{match['designation']} · {sheet_title} · {search['index'] + 1}/{search['total']}"
            else:
                status = "Компонент не найден" if search["query"] else ""
            self.component_search_status.configure(text=status)
        match = search["match"]
        bounds = None
        if match is not None and match["sheet"] == self.sheet_id:
            bounds = self.sheet_canvas.scene.component_bounds.get((match["ref"], match["unit"]))
        self.sheet_canvas.show_component(bounds, reveal=searched)

    def add_sheet(self):
        if self.summary:
            self.perform(lambda:self.store.add_sheet(self.summary["id"],self.summary["revision"]))

    def rename_sheet(self,key):
        if key not in self.doc.sheets:
            return
        previous = self.doc.sheets[key]["title"]
        project,rev = self.summary["id"],self.summary["revision"]
        title = simpledialog.askstring("Название листа","Название",parent=self.root,initialvalue=previous)
        if title and title.strip() != previous:
            self.perform(lambda:self.store.set_sheet(project,rev,key,title=title))

    def delete_sheet(self,key):
        if key not in self.doc.sheets or len(self.sheet_ids)<=1:
            return
        title = self.doc.sheets[key]["title"]
        project,rev = self.summary["id"],self.summary["revision"]
        if messagebox.askyesno("Удаление листа",f"Удалить лист «{title}» вместе с его содержимым?",parent=self.root,default="no"):
            self.perform(lambda:self.store.delete_sheet(project,rev,key))

    def change_page(self,field,value):
        if self.doc is None or self.sheet_id is None:
            return
        row = self.doc.sheets[self.sheet_id]
        if field == "stamp":
            value = next((key for key,title in TITLES.items() if title==value),None)
        elif field == "orientation":
            value = next((key for key,title in ORIENTATIONS.items() if title==value),None)
        elif field != "format" or value not in PAPER:
            value = None
        current = row.get("stamp",self.doc.design["stamp"]) if field == "stamp" else row.get(field)
        if value is not None and value != current:
            self.perform(lambda:self.store.set_sheet(self.summary["id"],self.summary["revision"],self.sheet_id,**{field:value}))
        self.update_page_controls()

    def update_page_controls(self):
        row = self.doc.sheets[self.sheet_id]
        stamp = row.get("stamp",self.doc.design["stamp"])
        title = row["title"]
        self.sheet_title.configure(text=title if len(title)<=15 else title[:14]+"…")
        self.page_format.set(row["format"])
        self.page_orientation.set(ORIENTATIONS[row["orientation"]])
        self.page_stamp.set(TITLES[stamp])
        self.page_orientation.configure(state="disabled" if row["format"] == "A4" and stamp in ESKD_STAMPS else "readonly")

    def request_sketch(self):
        if self.summary is not None:
            self.perform(lambda:self.store.select(self.summary["id"],mode="sketch"))

    def open_sketch(self):
        project_id,revision = self.summary["id"],self.summary["revision"]
        self.sketch_project = project_id
        submission_id = uuid4().hex

        def close():
            self.sketch_project = None
            self.store.close_ink_mode(project_id,"sketch")

        self.show_ink_dialog("Эскиз",self.summary["title"],"Отправить",
                             lambda strokes,texts,images:self.store.submit_sketch(
                                 project_id,revision,strokes,submission_id,texts=texts,images=images),
                             on_close=close)

    def escape(self):
        if self.summary is not None and self.sheet_canvas.mark_at is not None:
            self.perform(lambda:self.store.close_ink_mode(self.summary["id"],"correction"))
        elif self.component_query.get():
            self.clear_component_search()

    def toggle_correction(self):
        if self.summary is not None and self.dismiss_ink is None:
            mode = "sheet" if self.sheet_canvas.mark_at is not None else "correction"
            self.perform(lambda:self.store.select(self.summary["id"],mode=mode))

    def set_correction_mode(self,armed):
        if armed:
            self.sheet_canvas.leave_net()
        self.sheet_canvas.mark_at = self.open_correction if armed else None
        self.sheet_canvas.configure(cursor="crosshair" if armed else "")
        self.correction_button.configure(style="Accent.TButton" if armed else "TButton")

    def open_correction(self,x,y):
        project_id,revision = self.summary["id"],self.summary["revision"]
        sheet = self.sheet_id
        context = snapshot(self.summary,self.doc,sheet,x,y,scene=self.sheet_canvas.scene)
        self.perform(lambda:self.store.close_ink_mode(project_id,"correction"))
        submission_id = uuid4().hex
        self.show_ink_dialog("Рукописная правка",context["sheet_title"],"Скорректировать",
                             lambda strokes,texts,images:self.store.submit_correction(
                                 project_id,sheet,revision,x,y,strokes,submission_id,texts=texts,images=images,context=context),
                             context=context,detail=f"{x:.1f} · {y:.1f} мм")

    def show_ink_dialog(self,title,caption,action,save,*,context=None,detail=None,on_close=None):
        dialog = tk.Toplevel(self.root,background=PAGE)
        dialog.withdraw()
        dialog.title(title)
        dialog.transient(self.root)
        dialog.attributes("-topmost",True)
        dialog.minsize(560,385)
        w,h = min(800,self.root.winfo_screenwidth()-90),min(615,self.root.winfo_screenheight()-90)
        left = max(0,self.root.winfo_rootx()+(self.root.winfo_width()-w)//2)
        top = max(0,self.root.winfo_rooty()+(self.root.winfo_height()-h)//2)
        default_geometry = f"{w}x{h}+{left}+{top}"
        try:
            dialog.geometry(self.store.ink_window_geometry() or default_geometry)
        except (OSError,UnicodeError,tk.TclError):
            dialog.geometry(default_geometry)

        heading = panel(dialog)
        heading.pack(fill="x")
        buttons = panel(dialog)
        buttons.pack(side="bottom",fill="x")
        zoom_text = tk.StringVar(dialog,value="100%")
        canvas = InkCanvas(dialog,context=context,pen_width=self.pen_width,zoom_text=zoom_text,
                           changed=lambda: refresh_buttons(),request_text=lambda at:type_text(at))
        canvas.pack(fill="both",expand=True,padx=12,pady=12)
        ttk.Button(heading,textvariable=zoom_text,width=5,style="View.TButton",command=canvas.fit).pack(side="right",padx=9)

        def restore_window():
            try:
                if dialog.state() == "zoomed":
                    dialog.state("normal")
                dialog.geometry(self.store.ink_window_geometry() or default_geometry)
            except (OSError,UnicodeError,tk.TclError) as error:
                messagebox.showerror("Размер и положение окна",str(error),parent=dialog)
                return
            canvas.fit()

        def remember_window():
            dialog.update_idletasks()
            try:
                self.store.set_ink_settings(window_geometry=dialog.geometry())
            except (LibraryError,OSError) as error:
                messagebox.showerror("Размер и положение окна",str(error),parent=dialog)

        ttk.Button(heading,text="Вернуть окно",command=restore_window).pack(side="right",padx=(4,2))
        ttk.Button(heading,text="Запомнить окно",command=remember_window).pack(side="right",padx=2)
        if detail:
            label(heading,detail,9,MUTED).pack(side="right",padx=(8,3))
        label(heading,caption,12,INK,True).pack(side="left",padx=16,pady=12)

        def refresh_buttons():
            state = "normal" if canvas.items else "disabled"
            send.configure(state=state,style="Accent.TButton" if canvas.items else "TButton")
            clear.configure(state=state)
            undo.configure(state="normal" if canvas.items or canvas.erased else "disabled")

        def set_text_mode(on):
            canvas.set_text_mode(on)
            text_button.configure(style="Accent.TButton" if on else "TButton")
            canvas.focus_set()

        text_window = None

        def type_text(at):
            nonlocal text_window
            set_text_mode(False)
            if text_window is not None and text_window.winfo_exists():
                text_window.lift()
                return
            text_window = window = tk.Toplevel(dialog,background=PAGE)
            window.transient(dialog)
            window.attributes("-topmost",True)
            window.title("Текст")
            window.geometry(f"+{dialog.winfo_rootx()+36}+{dialog.winfo_rooty()+54}")
            entry = tk.Text(window,width=44,height=6,wrap="word",undo=True,font=("Segoe UI",11))
            entry.pack(fill="both",expand=True,padx=12,pady=(12,6))

            def insert():
                value = entry.get("1.0","end-1c")
                if value.strip():
                    try:
                        canvas.add_text(at,value)
                    except LibraryError as error:
                        messagebox.showerror("Текст",str(error),parent=window)
                        return
                window.destroy()
                canvas.focus_set()

            ttk.Button(window,text="Добавить",style="Accent.TButton",command=insert).pack(
                side="right",padx=12,pady=(0,10))
            window.bind("<Escape>",lambda _: window.destroy())
            window.bind("<Control-Return>",lambda _: insert())
            entry.focus_set()

        def submit():
            send.configure(state="disabled")
            try:
                save(canvas.strokes,canvas.texts,canvas.images)
            except (LibraryError,OSError,DatabaseError) as error:
                messagebox.showerror(title,str(error),parent=dialog)
                refresh_buttons()
                return
            close()

        def close():
            self.dismiss_ink = None
            dialog.destroy()
            self.sketch_button.state(["!disabled"])
            self.correction_button.state(["!disabled"])
            if on_close:
                on_close()

        undo = ttk.Button(buttons,text="Отменить",command=canvas.undo)
        undo.pack(side="left",padx=(12,5),pady=11)
        clear = ttk.Button(buttons,text="Очистить",command=canvas.clear_ink)
        clear.pack(side="left")
        text_button = ttk.Button(buttons,text="Текст",command=lambda:set_text_mode(not canvas.text_mode))
        text_button.pack(side="left",padx=(5,0))
        ttk.Button(buttons,text="Вставить",command=lambda:canvas.paste(image_only=True)).pack(side="left",padx=(5,0))
        send = ttk.Button(buttons,text=action,style="Accent.TButton",command=submit)
        send.pack(side="right",padx=12,pady=11)
        label(buttons,"Перо",9,MUTED).pack(side="left",padx=(14,5))
        thickness = ttk.Combobox(buttons,state="readonly",width=2,style="Schematic.TCombobox",
                                 values=tuple(range(PEN_MIN,PEN_MAX+1)),textvariable=self.pen_width)
        thickness.pack(side="left")

        def change_thickness(_):
            try:
                self.store.set_ink_settings(pen_width=self.pen_width.get())
            except (LibraryError,OSError) as error:
                self.pen_width.set(self.store.ink_pen_width())
                messagebox.showerror("Перо",str(error),parent=dialog)

        thickness.bind("<<ComboboxSelected>>",change_thickness)
        refresh_buttons()
        self.dismiss_ink = close
        self.sketch_button.state(["disabled"])
        self.correction_button.state(["disabled"])
        dialog.protocol("WM_DELETE_WINDOW",close)
        dialog.bind("<Escape>",lambda _: close())
        dialog.bind("<Control-z>",lambda _: canvas.undo())
        dialog.bind("<Control-0>",lambda _: canvas.fit())
        dialog.deiconify()
        canvas.focus_set()

    def sync_view(self,state):
        if self.pen_width.get() != state["pen_width"]:
            self.pen_width.set(state["pen_width"])
        current = state["project"]
        if current is None:
            return
        old = self.summary or {}
        change = old.get("id") != current["id"] or old.get("revision") != current["revision"]
        if change:
            self.summary,self.doc = self.store.document(current["id"])
            self.sheet_ids = list(self.doc.sheets)
            self.root.title(f"SchemGpt — {self.summary['title']}")
        sheet = state["sheet"] if state["sheet"] in self.doc.sheets else self.sheet_ids[0]
        if change or sheet != self.sheet_id:
            self.sheet_canvas.scene = render(self.summary,self.doc,sheet)
            self.sheet_canvas.draw()
            self.sheet_id = sheet
            self.show_tabs()
            self.update_page_controls()
        self.sheet_canvas.apply_view((current["id"], sheet), state["workspace_view"])
        self.apply_catalogue_view(state["workspace_view"])
        self.apply_component_search(state["component_search"])
        mode = state["mode"]
        self.mode = mode
        if self.sketch_project is not None and (mode != "sketch" or self.sketch_project != current["id"]):
            self.dismiss_ink()
        armed = mode == "correction" and self.dismiss_ink is None
        if armed != (self.sheet_canvas.mark_at is not None):
            self.set_correction_mode(armed)
        if mode == "sketch" and self.dismiss_ink is None:
            self.open_sketch()

    def poll(self):
        state = self.store.state()
        self.sync_view(state)
        if self.event_id != state["event_id"]:
            self.event_id = state["event_id"]
            self.log.delete(*self.log.get_children())
            for row in self.store.events(limit=1000)["items"]:
                when = datetime.fromisoformat(row["at"]).astimezone().strftime("%H:%M:%S")
                self.log.insert("","end",image=self.icons[row["level"]],values=(when,row["message"]))
        events = self.store.library.events(1)
        marker = events[0] if events else None
        if marker != self.catalogue_event:
            self.catalogue_event = marker
            self.refresh_catalogue()
        self.poll_request = self.root.after(480,self.poll)

    def print_dialog(self):
        if self.summary is None:
            return
        self.perform(lambda:native_print(self.store,self.summary["id"],initial=self.sheet_id,owner=self.root.winfo_id()))

    def close(self):
        if self.poll_request is not None:
            self.root.after_cancel(self.poll_request)
        if self.dismiss_ink is not None:
            self.dismiss_ink()
        self.root.destroy()
