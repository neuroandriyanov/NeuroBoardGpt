from collections import defaultdict
from html import escape
from math import cos, pi, radians, sin

from .model import ESKD_STAMPS, STAMPS, choice, drawing_area, sheet_style, size, stamp_area


COLORS = {"frame":"#8d9fa8", "wire":"#11766c", "symbol":"#193449", "ref":"#132e44", "value":"#567487",
          "pin":"#536e7a", "port":"#0b6a61", "note":"#385364", "stamp":"#324e5d", "paper":"#fcfefd"}


class Scene:
    def __init__(self, width, height, *, colors=None):
        self.width, self.height = width, height
        self.colors = COLORS if colors is None else colors
        self.items = []
        self.net_items = defaultdict(list)

    def line(self, points, tone="symbol", stroke=0.22, *, closed=False, fill=False, net=None):
        item = ("path",tuple(points),tone,stroke,closed,fill)
        self.items.append(item)
        if net is not None:
            self.net_items[net].append(item)

    def rect(self, x, y, w, h, tone="frame", stroke=0.22):
        self.line(((x,y),(x+w,y),(x+w,y+h),(x,y+h)),tone,stroke,closed=True)

    def dot(self, x, y, radius, tone="wire", *, net=None):
        item = ("dot",x,y,radius,tone)
        self.items.append(item)
        if net is not None:
            self.net_items[net].append(item)

    def text(self, x, y, value, height=2.05, tone="note", anchor="start", bold=False):
        if value:
            self.items.append(("text",x,y,value,height,tone,anchor,bold))

    def svg(self, *, monochrome=False):
        lines = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}mm" height="{self.height}mm" '
                 f'viewBox="0 0 {self.width} {self.height}" role="img" '
                 'font-family="Segoe UI, Arial, sans-serif" stroke-linecap="round" stroke-linejoin="round">',
                  f'<rect width="100%" height="100%" fill="{getattr(self, "background", "#ffffff")}"/>']
        for kind,*values in self.items:
            if kind == "path":
                points,tone,width,closed,fill = values
                coordinates = " ".join(f"{x:.4f},{y:.4f}" for x,y in points)
                tag = "polygon" if closed else "polyline"
                ink = "#162330" if monochrome else self.colors[tone]
                lines.append(f'<{tag} points="{coordinates}" fill="{ink if fill else "none"}" stroke="{ink}" stroke-width="{width}"/>')
            elif kind == "dot":
                x,y,radius,tone = values
                lines.append(f'<circle cx="{x}" cy="{y}" r="{radius}" fill="{self.colors[tone] if not monochrome else "#162330"}"/>')
            elif kind == "region":
                rings,tone = values
                paths = " ".join("M " + " ".join(f"{x:.4f},{y:.4f}" for x,y in ring) + " Z" for ring in rings)
                ink = "#162330" if monochrome else self.colors[tone]
                lines.append(f'<path d="{paths}" fill="{ink}" fill-rule="evenodd"/>')
            else:
                x,y,value,height,tone,anchor,bold = values
                ink = "#162330" if monochrome else self.colors[tone]
                lines.append(f'<text x="{x:.4f}" y="{y:.4f}" font-size="{height}" fill="{ink}" text-anchor="{anchor}" '
                             f'dominant-baseline="central" font-weight="{700 if bold else 400}">{escape(value)}</text>')
        return "\n".join([*lines,"</svg>"])


def border(scene, sheet, summary, doc, style, sheet_number):
    w,h = scene.width,scene.height
    left,top,right,bottom = drawing_area(sheet, style)
    scene.rect(left,top,right-left,bottom-top,stroke=.42 if style in ESKD_STAMPS else .28)
    if style == "none":
        return
    x,y,r,b = stamp_area(sheet, style)
    if style in ESKD_STAMPS:
        eskd_block(scene, x,y,sheet,summary,doc,style,sheet_number)
        return
    cw,ch = r-x,b-y
    scene.rect(x,y,cw,ch,"stamp",.25)
    scene.line(((x,y+8),(w-7,y+8)),"stamp",.17)
    scene.line(((w-25,y),(w-25,h-7)),"stamp",.17)
    scene.text(x+2,y+4,shorten(summary["title"],45 if style == "standard" else 35),
               2.7 if style == "standard" else 2.1,"stamp",bold=True)
    scene.text(w-16,y+4,sheet["format"],2,"stamp","middle")
    scene.text(w-16,y+11,f"{sheet_number} / {len(doc.sheets)}",1.8,"stamp","middle")
    secondary = " · ".join(filter(None,(sheet["title"],doc.design["drawing_number"],doc.design["revision_mark"])))
    scene.text(x+2,y+11,shorten(secondary,62 if style == "standard" else 43),1.85,"stamp")
    if style == "standard":
        scene.line(((x,y+15),(w-7,y+15)),"stamp",.17)
        scene.text(x+2,y+18.4,doc.design["author"],1.85,"stamp")


def shorten(value, limit):
    return value if len(value) <= limit else value[:limit-1].rstrip()+"…"


def eskd_block(scene, x,y,sheet,summary,doc,style,sheet_number):
    def hline(row,start,end):
        scene.line(((x+start,y+row),(x+end,y+row)),"stamp",.19)

    def vline(col,start,end):
        scene.line(((x+col,y+start),(x+col,y+end)),"stamp",.19)

    def cell(col,row,value,height=1.85,bold=False):
        scene.text(x+col,y+row,value,height,"stamp","middle",bold)

    design = doc.design
    small = style == "eskd_2a"
    height = 15 if small else 55
    scene.rect(x,y,185,height,"stamp",.42)
    for col in (7,17,40,55,65):
        vline(col,0,height)
    for row in range(5,height,5):
        hline(row,0,65)
    for col,value in zip((3.5,12,28.5,47.5,60),("Изм.","Лист","№ докум.","Подп.","Дата")):
        cell(col,height-2.5 if small else 22.5,value,1.65)
    if small:
        vline(165,0,15)
        vline(175,0,15)
        hline(5,165,185)
        cell(115,7.5,shorten(design["drawing_number"],46),3.2,True)
        cell(170,2.5,"Вер.")
        cell(180,2.5,"Лист")
        cell(170,10,design["revision_mark"],2.05)
        cell(180,10,str(sheet_number),2.05)
    else:
        vline(175,0,15)
        hline(5,175,185)
        hline(15,65,185)
        vline(135,15,55)
        hline(40,65,185)
        hline(20,135,185)
        hline(35,135,185)
        for col in (140,145):
            vline(col,20,35)
        for col in (150,167):
            vline(col,15,35)
        vline(155,35,40)
        for row,value in zip((27.5,32.5,37.5,42.5,47.5,52.5),
                             ("Разраб.","Пров.","Т. контр.","","Н. контр.","Утв.")):
            cell(12,row,value,1.55)
        cell(28.5,27.5,shorten(design["author"],16),1.75)
        cell(120,7.5,shorten(design["drawing_number"],52),3.05,True)
        cell(180,2.5,"Вер.")
        cell(180,10,design["revision_mark"],2.1)
        cell(100,25,shorten(summary["title"],37),3.05,True)
        cell(100,32,shorten(sheet["title"],54),2.25)
        for col,value in zip((142.5,158.5,176),("Лит.","Масса","Масштаб")):
            cell(col,17.5,value,1.7)
        cell(145,37.5,f"Лист {sheet_number}")
        cell(170,37.5,f"Листов {len(doc.sheets)}")
    scene.text(scene.width-7,8,f"Формат {sheet['format']}",1.8,"stamp","end")


def wires(scene, segments):
    gaps = {}
    for seg in segments:
        a,b = seg["a"],seg["b"]
        if a[0] == b[0]:
            continue
        a,b = sorted((a,b))
        hops = sorted({p[0] for p in seg["hops"]})
        y = a[1]
        line = [a]
        for left,x,right in zip([a[0],*hops[:-1]],hops,[*hops[1:],b[0]]):
            r = min(.92,(x-left)*.46,(right-x)*.46)
            line.extend((x+r*cos(pi-n*pi/12), y-r*sin(pi-n*pi/12)) for n in range(13))
            if r >= .45:
                gaps.setdefault(x,[]).append((y-r-.34,y-r+.34,y))
        line.append(b)
        scene.line(line,"wire",.26,net=seg["name"])
    for seg in segments:
        (x,y),(nx,ny) = seg["a"],seg["b"]
        if x != nx:
            continue
        start,end = sorted((y,ny))
        low = start
        for left,right,cross in sorted(gaps.get(x,())):
            if not start < cross < end or right <= low:
                continue
            if low < left:
                scene.line(((x,low),(x,left)),"wire",.26,net=seg["name"])
            low = right
        if low < end:
            scene.line(((x,low),(x,end)),"wire",.26,net=seg["name"])


def draw_port(scene, port):
    x,y = port["xy"]
    kind,name = port["kind"],port["name"]
    if kind == "ground":
        scene.line(((x,y),(x,y+2.2)),"port")
        for line,half in enumerate((1.8,1.15,.48)):
            at = y+2.2+line*.55
            scene.line(((x-half,at),(x+half,at)),"port")
        if name.upper() != "GND":
            scene.text(x,y+5.1,name,1.7,"port","middle")
        return
    if kind == "power":
        scene.line(((x,y),(x,y-2.4)),"port")
        scene.line(((x-1.55,y-2.4),(x+1.55,y-2.4)),"port")
        scene.text(x,y-3.55,name,1.9,"port","middle",True)
        return
    direction = port["direction"]
    if direction in ("up","down"):
        side = -1 if direction == "up" else 1
        scene.line(((x,y),(x,y+side*2)),"port")
        scene.text(x,y+side*3.2,name,1.8,"port","middle")
        return
    side = 1 if direction == "right" else -1
    if kind == "label":
        scene.text(x+side*.5,y-1.35,name,1.8,"port","start" if side>0 else "end",True)
        return
    span = max(7.5,len(name)*1.22+4.5)
    near = 1.55 if kind in ("input","bidirectional") else 0
    far = 1.55 if kind in ("output","bidirectional") else 0
    scene.line([(x+side*dx,y+dy) for dx,dy in ((0,0),(near,-1.75),(span-far,-1.75),(span,0),
                                                 (span-far,1.75),(near,1.75))],"port",closed=True)
    scene.text(x+side*span/2,y,name,1.8,"port","middle",True)


def draw_symbol(scene, doc, ref, unit_id, placement, symbol, section, selected):
    from .model import transform

    traces = []
    tone = "port" if selected else "symbol"
    for trace in symbol["graphics"]:
        path = [transform(placement,*p) for p in trace["points"]]
        scene.line(path,tone,.25,closed=trace["closed"])
        traces.extend(path)
    for pin in symbol["pins"]:
        key = (ref,unit_id,pin["number"])
        a = doc.pins[key]["at"]
        angle = radians(pin["angle_deg"])
        inner = transform(placement,pin["x"]+pin["length"]*cos(angle),pin["y"]+pin["length"]*sin(angle))
        dx,dy = inner[0]-a[0],inner[1]-a[1]
        b = (inner[0],a[1]) if abs(dx)>=abs(dy) else (a[0],inner[1])
        scene.line((a,b),tone,.20,net=doc.pin_nets.get((ref,pin["number"])))
        traces.append(b)
        mx,my = (a[0]+b[0])/2,(a[1]+b[1])/2
        if pin["electrical"] == "no_connect" or (ref,pin["number"]) in doc.no_connect:
            for flip in (-1,1):
                scene.line(((a[0]-.43,a[1]-.43*flip),(a[0]+.43,a[1]+.43*flip)),"pin",.19)
        elif (ref,pin["number"]) not in doc.pin_nets:
            scene.dot(*a,.33,"pin")
        if abs(dx)>=abs(dy):
            scene.text(mx,my-.7,pin["number"],1.22,"pin","middle")
            if pin.get("show_name",True) and pin["name"] != pin["number"]:
                scene.text(b[0]+(.64 if dx>0 else -.64),b[1],pin["name"],1.34,"pin","start" if dx>0 else "end")
        else:
            scene.text(mx-.65,my,pin["number"],1.22,"pin","end")
            if pin.get("show_name",True) and pin["name"] != pin["number"]:
                scene.text(b[0],b[1]+(.95 if dy>0 else -.95),pin["name"],1.34,"pin","middle")
    left,top = min((x for x,y in traces),default=placement["x"]),min((y for x,y in traces),default=placement["y"])
    right = max((x for x,y in traces),default=placement["x"])
    ref_text = f"{ref}.{unit_id}" if section else ref
    overhead = [doc.pins[(ref,unit_id,pin["number"])]["at"] for pin in symbol["pins"]]
    overhead = [x for x,y in overhead if y < top-.3 and left-.3 <= x <= right+.3]
    x,anchor = (max(overhead)+1.7,"start") if overhead else ((left+right)/2,"middle")
    scene.text(x,top-3.85,ref_text,2.05,"ref",anchor,True)
    scene.text(x,top-1.8,doc.components[ref]["value"],1.65,"value",anchor)
    if hasattr(scene, "component_bounds"):
        xs, ys = zip(*traces, (placement["x"], placement["y"]))
        scene.component_bounds[ref, unit_id] = (min(xs), min(ys), max(xs), max(ys))


def render(summary, doc, sheet_id, *, stamp=None, selected=None):
    sheet = doc.sheets[sheet_id]
    index = list(doc.sheets).index(sheet_id)
    style = sheet_style(sheet if stamp is None else {"stamp":choice(stamp,STAMPS,"Штамп")},doc.design["stamp"],index)
    scene = Scene(*size(sheet))
    scene.component_bounds = {}
    border(scene,sheet,summary,doc,style,index+1)
    content(scene,doc,sheet_id,selected)
    return scene


def content(scene,doc,sheet_id,selected=None):
    wires(scene,doc.segments[sheet_id])
    for ref,unit,placement,symbol,section in doc.units:
        if placement["sheet"] == sheet_id:
            draw_symbol(scene,doc,ref,unit,placement,symbol,section,selected==ref)
    for xy in doc.junctions[sheet_id]:
        scene.dot(*xy,.48,net=doc.junction_nets[sheet_id].get(xy))
    for port in doc.ports[sheet_id]:
        before = len(scene.items)
        draw_port(scene,port)
        scene.net_items[port["name"]].extend(scene.items[before:])
    for note in doc.notes:
        if note["sheet"] == sheet_id:
            scene.text(*note["at"],note["text"])


def print_scene(summary,doc,sheet_id,physical,style):
    source = doc.sheets[sheet_id]
    index = list(doc.sheets).index(sheet_id)
    scene = Scene(*size(physical))
    border(scene,physical,summary,doc,style,index+1)
    if size(source) == size(physical) and style == sheet_style(source,doc.design["stamp"],index):
        content(scene,doc,sheet_id)
        return scene
    original = Scene(*size(source))
    content(original,doc,sheet_id)
    if not original.items:
        return scene
    bounds = []
    for kind,*values in original.items:
        if kind == "path":
            bounds.extend(values[0])
        elif kind == "dot":
            x,y,r,_ = values
            bounds.extend(((x-r,y-r),(x+r,y+r)))
        else:
            x,y,value,h,_,anchor,_ = values
            width = len(value)*h*.65
            offset = width*{"start":0,"middle":.5,"end":1}[anchor]
            bounds.extend(((x-offset,y-h),(x+width-offset,y+h)))
    xs,ys = zip(*bounds)
    dx,dy = max(1,max(xs)-min(xs)), max(1,max(ys)-min(ys))
    x0,y0,x1,y1 = drawing_area(physical, style)
    block = stamp_area(physical, style)
    y1 = block[1] if block else y1
    width,height = x1-x0-8,y1-y0-9
    scale = min(1,width/dx,height/dy)
    left = x0+4+max(0,(width-scale*dx)/2)-scale*min(xs)
    top = y0+4+max(0,(height-scale*dy)/2)-scale*min(ys)
    for kind,*values in original.items:
        if kind == "path":
            points,tone,stroke,closed,fill = values
            scene.line([(left+x*scale,top+y*scale) for x,y in points],tone,max(.14,stroke*scale),closed=closed,fill=fill)
        elif kind == "dot":
            x,y,r,tone = values
            scene.dot(left+x*scale,top+y*scale,r*scale,tone)
        else:
            x,y,value,h,tone,anchor,bold = values
            scene.text(left+x*scale,top+y*scale,value,h*scale,tone,anchor,bold)
    return scene


def print_html(summary, doc, sheet_ids, *, format=None, orientation=None, stamp=None, monochrome=True):
    from .model import PAPER

    if format is not None:
        choice(format,PAPER,"Формат")
    if orientation is not None:
        choice(orientation,("portrait","landscape"),"Ориентация")
    if stamp is not None:
        choice(stamp,STAMPS,"Штамп")
    styles, pages = {}, []
    for sheet_id in sheet_ids:
        sheet = doc.sheets[sheet_id]
        index = list(doc.sheets).index(sheet_id)
        style = sheet_style(sheet if stamp is None else {"stamp":stamp},doc.design["stamp"],index)
        physical = dict(sheet, format=format or sheet["format"], orientation=orientation or sheet["orientation"])
        if physical["format"] == "A4" and style in ESKD_STAMPS:
            physical["orientation"] = "portrait"
        w,h = size(physical)
        key = f"p{w}x{h}"
        styles[key] = f"@page {key}{{size:{w}mm {h}mm;margin:0}} .{key}{{page:{key};width:{w}mm;height:{h}mm}}"
        svg = print_scene(summary,doc,sheet_id,physical,style).svg(monochrome=monochrome)
        pages.append(f'<section class="{key}">{svg}</section>')
    title = escape(summary["title"])
    return (f'<!doctype html><html lang="ru"><meta charset="utf-8"><title>{title}</title><style>'
            'body{margin:0;background:#e1e9ee} section{background:#fff;margin:12px auto;box-shadow:0 2px 8px #9aabb7}'
            'svg{width:100%;height:100%;display:block} button{display:block;margin:12px auto;padding:8px 18px}'
            '@media print{body{background:white} button{display:none} section{margin:0;box-shadow:none;break-after:page}'
            'section:last-of-type{break-after:auto}}' + "".join(styles.values()) + '</style>'
            '<button onclick="window.print()">Печать</button>' + "".join(pages) +
            '<script>window.addEventListener("load",()=>window.print(),{once:true})</script></html>')
