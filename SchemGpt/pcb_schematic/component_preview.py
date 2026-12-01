from math import cos, radians, sin
import tkinter as tk

from neuroboard.theme import ACCENT, FIELD, INK, LINE, MUTED


class SymbolThumbnail(tk.Canvas):
    def __init__(self,parent,**options):
        super().__init__(parent,background=FIELD,highlightthickness=1,highlightbackground=LINE,**options)
        self.symbol = None
        self.bind("<Configure>",lambda _event: self.draw())

    def show(self,symbol):
        self.symbol = symbol
        self.draw()

    def draw(self):
        self.delete("all")
        if not self.symbol:
            return
        paths = self.symbol["graphics"]
        positions = [tuple(p) for path in paths for p in path["points"]]
        pins, names, numbers = [], [], []
        for pin in self.symbol["pins"]:
            angle = radians(pin["angle_deg"])
            dx,dy = round(cos(angle)),round(sin(angle))
            x,y = pin["x"],pin["y"]
            end = x+dx*pin["length"], y+dy*pin["length"]
            positions.extend(((x,y),end))
            pins.append(((x,y),end,pin["electrical"]=="no_connect"))
            mx,my = (x+end[0])/2,(y+end[1])/2
            numbers.append((mx if dx else mx-.7,my+.75 if dx else my,pin["number"],"s" if dx else "e"))
            if pin.get("show_name",True) and pin["name"] != pin["number"]:
                anchor = {0:"w",90:"s",180:"e",270:"n"}[pin["angle_deg"]]
                px,py = end[0]+dx*.65,end[1]+dy*.72
                names.append((px,py,pin["name"],anchor))
                span = len(pin["name"])*.60
                left,right = (0,span) if dx>0 else (-span,0) if dx<0 else (-span/2,span/2)
                positions.extend(((px+left,py-1.0),(px+right,py+1.0)))
        if not positions:
            return
        xs,ys = zip(*positions)
        lo,hi = min(xs),max(xs)
        bottom,top = min(ys),max(ys)
        width,height = self.winfo_width(),self.winfo_height()
        scale = max(.1,min((width-29)/max(4,hi-lo),(height-26)/max(4,top-bottom),30))

        def screen(point):
            x,y = point
            return width/2+(x-(lo+hi)/2)*scale,height/2-(y-(top+bottom)/2)*scale

        for path in paths:
            points = path["points"]
            if path["closed"]:
                points = [*points,points[0]]
            self.create_line(*(value for point in points for value in screen(point)),width=2,
                             fill=INK,capstyle="round",joinstyle="round")
        for a,b,unused in pins:
            x,y = screen(a)
            color = MUTED if unused else ACCENT
            self.create_line(x,y,*screen(b),width=1.55,fill=color)
            if unused:
                self.create_line(x-2,y-2,x+2,y+2,fill=color)
                self.create_line(x-2,y+2,x+2,y-2,fill=color)
            else:
                self.create_oval(x-1.7,y-1.7,x+1.7,y+1.7,outline=color,fill=FIELD)
        if scale >= 3.4:
            font_size = max(7,min(17,round(1.30*scale)))
            for text_group,color in ((numbers,MUTED),(names,INK)):
                for x,y,value,anchor in text_group:
                    self.create_text(*screen((x,y)),text=value,anchor=anchor,fill=color,font=("Segoe UI",-font_size))
