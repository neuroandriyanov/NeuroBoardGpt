from math import hypot

from .drawing import Scene, render
from .model import number, size, transform


WIDTH = 1200
HEIGHT = 800
STATUSES = ("queued", "received", "needs_clarification", "applied")


def hit(doc, sheet, x, y):
    pins = sorted((hypot(x-pin["at"][0],y-pin["at"][1]),key)
                  for key,pin in doc.pins.items() if pin["sheet"]==sheet)
    if pins and pins[0][0]<=1.25:
        if len(pins)>1 and pins[1][0]-pins[0][0]<=.4:
            return None
        _,(ref,unit,pin) = pins[0]
        return {"kind":"pin","ref":ref,"unit":unit,"pin":pin}
    components = []
    for ref,unit,placement,symbol,_ in doc.units:
        if placement["sheet"] != sheet:
            continue
        shape = [transform(placement,*point) for path in symbol["graphics"] for point in path["points"]]
        if shape:
            xx,yy = zip(*shape)
            if min(xx)-1<=x<=max(xx)+1 and min(yy)-1<=y<=max(yy)+1:
                components.append({"kind":"component","ref":ref,"unit":unit})
    if components:
        return components[0] if len(components)==1 else None
    nearest = {}
    for segment in doc.segments[sheet]:
        a,b = segment["a"],segment["b"]
        xx = min(max(x,min(a[0],b[0])),max(a[0],b[0]))
        yy = min(max(y,min(a[1],b[1])),max(a[1],b[1]))
        distance = hypot(x-xx,y-yy)
        name = segment["name"]
        nearest[name] = min(distance,nearest.get(name,distance))
    choices = sorted((distance,name) for name,distance in nearest.items() if distance<=1.1)
    if choices and (len(choices)==1 or choices[1][0]-choices[0][0]>.4):
        return {"kind":"net","name":choices[0][1]}
    return None


def snapshot(summary, doc, sheet, x, y, *, scene=None):
    row = doc.sheets[sheet]
    w,h = size(row)
    x,y = round(number(x,"X отметки",0,w),3),round(number(y,"Y отметки",0,h),3)
    # An 84 × 56 mm view gives the pen a consistent scale at every sheet zoom.
    width,height = 84,56
    left = max(0,min(w-width,x-width/2))
    top = max(0,min(h-height,y-height/2))
    right,bottom = left+width,top+height
    scale = WIDTH/width
    context = Scene(WIDTH,HEIGHT)

    def project(point):
        return (round((point[0]-left)*scale,2),round((point[1]-top)*scale,2))

    def intersects(x0,y0,x1,y1):
        return x1>=left and x0<=right and y1>=top and y0<=bottom

    if scene is None:
        scene = render(summary, doc, sheet)
    for kind,*values in scene.items:
        if kind == "path":
            points,tone,stroke,closed,fill = values
            xs,ys = zip(*points)
            if intersects(min(xs),min(ys),max(xs),max(ys)):
                context.line([project(p) for p in points],tone,stroke*scale,closed=closed,fill=fill)
        elif kind == "dot":
            px,py,radius,tone = values
            if intersects(px-radius,py-radius,px+radius,py+radius):
                context.dot(*project((px,py)),radius*scale,tone)
        else:
            px,py,value,font,tone,anchor,bold = values
            span = len(value)*font*.64
            offset = span*{"start":0,"middle":.5,"end":1}[anchor]
            if intersects(px-offset,py-font,px-offset+span,py+font):
                context.text(*project((px,py)),value,font*scale,tone,anchor,bold)
    marker = project((x,y))
    return {"anchor":{"x":x,"y":y,"target":hit(doc,sheet,x,y)},"sheet_title":row["title"],
            "view":{"x":round(left,3),"y":round(top,3),"width":width,"height":height},
            "marker":marker,"items":context.items}
