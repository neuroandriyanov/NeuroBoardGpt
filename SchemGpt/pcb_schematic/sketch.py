from base64 import b64decode
from io import BytesIO
from math import ceil, cos, hypot, sin, tau
from os import name as platform
from struct import pack
from zlib import compress, crc32

from LibGpt.pcb_library.geometry import LibraryError
from LibGpt.pcb_library.stroke_font import GLYPHS, lettering

from .corrections import HEIGHT, WIDTH
from .ink_image import load_png, pillow
from .ink_text import FONT_PX, LINE_PX, lines_for


def chunk(name, data):
    return pack(">I",len(data))+name+data+pack(">I",crc32(name+data))


def windows_text(w, h, notes):
    import ctypes as c
    from ctypes import wintypes as types

    from .win_print import GdiDrawing, signature

    gdi = c.WinDLL("gdi32")
    create_dc = signature(gdi,"CreateCompatibleDC",types.HDC,types.HDC)
    delete_dc = signature(gdi,"DeleteDC",types.BOOL,types.HDC)
    create_bitmap = signature(gdi,"CreateDIBSection",types.HBITMAP,
                              types.HDC,types.LPVOID,types.UINT,c.POINTER(c.c_void_p),types.HANDLE,types.DWORD)
    flush = signature(gdi,"GdiFlush",types.BOOL)
    dc = create_dc(None)
    if not dc:
        return None
    draw = GdiDrawing(gdi,dc)
    info = c.create_string_buffer(pack("<IiiHHIIiiII",40,w,-h,1,32,0,0,0,0,0,0))
    data = c.c_void_p()
    bitmap = create_bitmap(dc,c.cast(info,c.c_void_p),0,c.byref(data),None,0)
    font = draw.font(-FONT_PX,0,0,0,400,0,0,0,1,0,0,4,0,"Segoe UI")
    try:
        if not bitmap or not font or not data.value:
            return None
        previous_bitmap = draw.select(dc,bitmap)
        previous_font = draw.select(dc,font)
        try:
            c.memset(data,255,w*h*4)
            draw.background(dc,1)
            draw.color(dc,0x222222)
            for note in notes:
                x,y = map(round,note["at"])
                for i,line in enumerate(lines_for(note["text"])):
                    draw.text(dc,x,y+i*LINE_PX,line,len(line.encode("utf-16-le"))//2)
            flush()
            return c.string_at(data,w*h*4)[2::4]
        finally:
            draw.select(dc,previous_font)
            draw.select(dc,previous_bitmap)
    finally:
        if font:
            draw.delete(font)
        if bitmap:
            draw.delete(bitmap)
        delete_dc(dc)


def fallback_text(notes):
    for note in notes:
        x,y = note["at"]
        for i,line in enumerate(lines_for(note["text"])):
            glyphs = "".join(ch if ch in GLYPHS else ch.upper() if ch.upper() in GLYPHS else " "
                             for ch in line)
            if glyphs.strip():
                for path in lettering(glyphs,x,-(y+i*LINE_PX+FONT_PX),FONT_PX,1.5,0,"left"):
                    yield {"width":1.5,"points":[(px,-py) for px,py in path["points"]]}


def ink_layer(w,h,strokes,notes=()):
    data = bytearray(b'\xff')*(w*h)

    def dab(x,y,r,shade):
        for row in range(max(0,round(y-r-1)),min(h,ceil(y+r+1))):
            for col in range(max(0,round(x-r-1)),min(w,ceil(x+r+1))):
                dist = hypot(x-col,y-row)
                opacity = max(0,min(1,r+.55-dist))
                at = row*w+col
                data[at] = min(data[at],round(255-opacity*shade))

    raster = windows_text(w,h,notes) if notes and platform=="nt" else None
    if not raster and notes:
        strokes = [*strokes,*fallback_text(notes)]
    for stroke in strokes:
        points = stroke["points"]
        r = stroke["width"]/2
        shade = stroke.get("shade",221)
        dab(*points[0],r,shade)
        for (x,y),(nx,ny) in zip(points,points[1:]):
            dx,dy = nx-x,ny-y
            steps = max(1,ceil(hypot(dx,dy)))
            for index in range(1,steps+1):
                dab(x+dx*index/steps,y+dy*index/steps,r,shade)
    if raster:
        data[:] = map(min,data,raster)
    return bytes(data)


def background_layer(w,h,strokes):
    try:
        _, image = pillow()
    except LibraryError:
        return ink_layer(w,h,strokes)
    from PIL import ImageDraw

    # Rasterize the board or sheet artwork in one pass. The pen and text keep their own ink layer.
    scale = 2
    raster = image.new("L",(w*scale,h*scale),255)
    draw = ImageDraw.Draw(raster)
    for stroke in sorted(strokes,key=lambda row:row.get("shade",221)):
        points = [(round(x*scale),round(y*scale)) for x,y in stroke["points"]]
        width = max(1,round(stroke["width"]*scale))
        tone = 255-stroke.get("shade",221)
        draw.line(points,fill=tone,width=width,joint="curve")
        radius = (width-1)/2
        for x,y in (points[0],points[-1]):
            draw.ellipse((x-radius,y-radius,x+radius,y+radius),fill=tone)
    return raster.resize((w,h),image.Resampling.LANCZOS).tobytes()


def sketch_png(sketch, *, background=()):
    """Render the drawing, with inserted images beneath the pen and text."""
    w,h = sketch["width"],sketch["height"]
    strokes,notes = sketch["strokes"],sketch.get("texts",[])
    pictures = sketch.get("images",[])
    artwork = background_layer(w,h,background) if background else None
    if pictures:
        _, image = pillow()
        from PIL import ImageChops

        size = w,h
        base = image.frombytes("L",size,artwork).convert("RGBA") if artwork is not None else image.new("RGBA",size,"white")
        for picture in pictures:
            src = load_png(b64decode(picture["png_base64"]))
            x,y = picture["at"]
            left,top = min(w-1,round(x)),min(h-1,round(y))
            width = max(1,round(x+picture["width"])-left)
            height = max(1,round(y+picture["height"])-top)
            base.alpha_composite(src.resize((width,height),image.Resampling.LANCZOS),(left,top))
        data = image.frombytes("L",size,ink_layer(w,h,strokes,notes)).convert("RGB")
        result = ImageChops.multiply(base.convert("RGB"),data)
        stream = BytesIO()
        result.save(stream,"PNG")
        return stream.getvalue()
    data = ink_layer(w,h,strokes,notes)
    if artwork is not None:
        data = bytes(map(min,artwork,data))
    scanlines = b''.join(b'\0'+data[offset:offset+w] for offset in range(0,len(data),w))
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',pack('>2I5B',w,h,8,0,0,0,0))+
            chunk(b'IDAT',compress(scanlines))+chunk(b'IEND',b''))


def correction_png(correction):
    background = []

    def line(points, width, shade=102):
        background.append({"points":points,"width":width,"shade":shade})

    for kind,*values in correction["items"]:
        if kind == "path":
            points,_,width,closed,_ = values
            line([*points,points[0]] if closed else points,max(1,width))
        elif kind == "dot":
            x,y,r,_ = values
            line([(x,y)],2*r)
        else:
            x,y,value,height,_,anchor,bold = values
            label = "".join(char if char in GLYPHS else char.upper() if char.upper() in GLYPHS else " " for char in value)
            if not label.strip():
                continue
            side = {"start":"left","middle":"center","end":"right"}[anchor]
            width = max(1,height*(.115 if bold else .085))
            for path in lettering(label,x,-(y+height/2),height,width,0,side):
                line([(px,-py) for px,py in path["points"]],width,120)

    x,y = correction["marker"]
    marker = {"points":[(x+13*cos(i*tau/24),y+13*sin(i*tau/24)) for i in range(25)],"width":2.3,"shade":146}
    return sketch_png({"width":WIDTH,"height":HEIGHT,"strokes":[marker,*correction["strokes"]],
                       "texts":correction.get("texts",[]),"images":correction.get("images",[])},background=background)
