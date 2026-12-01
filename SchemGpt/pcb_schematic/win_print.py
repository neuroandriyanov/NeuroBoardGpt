"""Print pages using the Windows common printer dialog and GDI."""

import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import os

from LibGpt.pcb_library.geometry import LibraryError

from .drawing import COLORS
from .model import PAPER


class PrintDialog(c.Structure):
    _fields_ = [("size",w.DWORD),("owner",w.HWND),("mode",w.HGLOBAL),("names",w.HGLOBAL),("dc",w.HDC),
                ("flags",w.DWORD),("first",w.WORD),("last",w.WORD),("minimum",w.WORD),("maximum",w.WORD),
                ("copies",w.WORD),("instance",w.HINSTANCE),("custom",c.c_ssize_t),
                ("print_hook",w.LPVOID),("setup_hook",w.LPVOID),("print_name",w.LPCWSTR),("setup_name",w.LPCWSTR),
                ("print_template",w.HGLOBAL),("setup_template",w.HGLOBAL)]


class PrintModeHeader(c.Structure):
    _fields_ = [("name",w.WCHAR*32),("spec",w.WORD),("driver",w.WORD),("size",w.WORD),("extra",w.WORD),
                ("fields",w.DWORD),("orientation",c.c_short),("paper",c.c_short),("length",c.c_short),("width",c.c_short)]


class DocumentInfo(c.Structure):
    _fields_ = [("size",c.c_int),("name",w.LPCWSTR),("output",w.LPCWSTR),("data_type",w.LPCWSTR),("flags",w.DWORD)]


class BitmapHeader(c.Structure):
    _fields_ = [("size",w.DWORD),("width",w.LONG),("height",w.LONG),("planes",w.WORD),("bits",w.WORD),
                ("compression",w.DWORD),("image_size",w.DWORD),("x_density",w.LONG),("y_density",w.LONG),
                ("colors_used",w.DWORD),("colors_important",w.DWORD)]


@dataclass
class RasterPage:
    image: object
    width: float
    height: float


PD_PAGE_NUMBERS = 0x0002
PD_NO_SELECTION = 0x0004
PD_NO_PAGE_NUMBERS = 0x0008
PD_RETURN_DC = 0x0100
PD_RETURN_DEFAULT = 0x0400
PD_DRIVER_COPIES = 0x40000
PD_HIDE_PRINT_TO_FILE = 0x100000
DM_ORIENTATION = 0x1
DM_PAPER_SIZE = 0x2
DM_PAPER_LENGTH = 0x4
DM_PAPER_WIDTH = 0x8
DM_FORM_NAME = 0x10000
DC_PAPERS = 2
DC_PAPERSIZE = 3
PRINT_ERRORS = {0x1007:"В Windows нет установленных принтеров.", 0x1008:"У Windows нет принтера по умолчанию."}


def signature(dll, name, result, *args):
    call = getattr(dll,name)
    call.argtypes,call.restype = args,result
    return call


def print_pages(scenes, papers, title, selected=0, *, owner=0, monochrome=True):
    if os.name != "nt":
        raise LibraryError("Системная печать доступна в Windows.")
    if not scenes or len(scenes) != len(papers) or not 0 <= selected < len(scenes):
        raise LibraryError("Листы для печати отсутствуют.")
    common, kernel, gdi = c.WinDLL("comdlg32"),c.WinDLL("kernel32"),c.WinDLL("gdi32",use_last_error=True)
    dialog = signature(common,"PrintDlgW",w.BOOL,c.POINTER(PrintDialog))
    error = signature(common,"CommDlgExtendedError",w.DWORD)
    free = signature(kernel,"GlobalFree",w.HGLOBAL,w.HGLOBAL)
    delete_dc = signature(gdi,"DeleteDC",w.BOOL,w.HDC)
    if owner:
        user = c.WinDLL("user32")
        owner = signature(user,"GetAncestor",w.HWND,w.HWND,w.UINT)(owner,2) or owner
    setup = PrintDialog(size=c.sizeof(PrintDialog),owner=owner,flags=PD_RETURN_DEFAULT)
    try:
        if dialog(c.byref(setup)):
            preferred_paper(kernel,setup,papers[selected])
        setup.flags = PD_RETURN_DC | PD_NO_SELECTION | PD_DRIVER_COPIES | PD_HIDE_PRINT_TO_FILE
        setup.flags |= PD_NO_PAGE_NUMBERS if len(scenes)==1 else PD_PAGE_NUMBERS
        setup.first = setup.last = selected+1
        setup.minimum,setup.maximum,setup.copies = 1,len(scenes),1
        if not dialog(c.byref(setup)):
            code = error()
            if code:
                raise LibraryError(PRINT_ERRORS.get(code,f"Не удалось открыть окно принтера Windows (0x{code:04X})."))
            return 0
        if setup.flags & PD_PAGE_NUMBERS:
            selected_scenes = scenes[max(0,setup.first-1):min(len(scenes),setup.last)]
        else:
            selected_scenes = scenes
        return spool(gdi,setup.dc,selected_scenes,title,monochrome)
    finally:
        if setup.dc:
            delete_dc(setup.dc)
        for handle in (setup.mode,setup.names):
            if handle:
                free(handle)


def preferred_paper(kernel, setup, sheet):
    if not setup.mode or not setup.names:
        return
    lock = signature(kernel,"GlobalLock",w.LPVOID,w.HGLOBAL)
    unlock = signature(kernel,"GlobalUnlock",w.BOOL,w.HGLOBAL)
    mode_ptr,names_ptr = lock(setup.mode),lock(setup.names)
    try:
        if not mode_ptr or not names_ptr:
            return
        devnames = (w.WORD*4).from_address(names_ptr)
        device,port = (c.wstring_at(names_ptr+devnames[i]*c.sizeof(w.WCHAR)) for i in (1,2))
        mode = PrintModeHeader.from_address(mode_ptr)
        form = paper_id(device,port,sheet["format"],mode_ptr)
        if form is not None:
            mode.fields = (mode.fields & ~(DM_PAPER_LENGTH | DM_PAPER_WIDTH | DM_FORM_NAME)) | DM_PAPER_SIZE
            mode.paper = form
            mode.width = mode.length = 0
        mode.orientation = 2 if sheet["orientation"] == "landscape" else 1
        mode.fields |= DM_ORIENTATION
    finally:
        if names_ptr:
            unlock(setup.names)
        if mode_ptr:
            unlock(setup.mode)


def paper_id(device, port, format, mode_ptr):
    spooler = c.WinDLL("winspool.drv")
    caps = signature(spooler,"DeviceCapabilitiesW",c.c_int,w.LPCWSTR,w.LPCWSTR,w.WORD,w.LPVOID,w.LPVOID)
    count = caps(device,port,DC_PAPERS,None,mode_ptr)
    if count <= 0 or caps(device,port,DC_PAPERSIZE,None,mode_ptr) != count:
        return None
    ids,widths = (w.WORD*count)(),(w.POINT*count)()
    if caps(device,port,DC_PAPERS,ids,mode_ptr) != count or caps(device,port,DC_PAPERSIZE,widths,mode_ptr) != count:
        return None
    width,height = (side*10 for side in PAPER[format])
    return next((ident for ident,p in zip(ids,widths) if abs(p.x-width)<=5 and abs(p.y-height)<=5),None)


def require_print(result):
    if result <= 0:
        raise LibraryError("Windows не завершила печать.")


def spool(gdi, dc, scenes, title, mono):
    start_doc = signature(gdi,"StartDocW",c.c_int,w.HDC,c.POINTER(DocumentInfo))
    start_page = signature(gdi,"StartPage",c.c_int,w.HDC)
    end_page = signature(gdi,"EndPage",c.c_int,w.HDC)
    finish = signature(gdi,"EndDoc",c.c_int,w.HDC)
    abort = signature(gdi,"AbortDoc",c.c_int,w.HDC)
    job = DocumentInfo(c.sizeof(DocumentInfo),title,None,None,0)
    c.set_last_error(0)
    started = start_doc(dc,c.byref(job))
    if started == -3 or (started <= 0 and c.get_last_error() in (63,1223)):
        return 0
    require_print(started)
    try:
        draw = GdiDrawing(gdi,dc)
        for scene in scenes:
            require_print(start_page(dc))
            draw.page(scene,mono)
            require_print(end_page(dc))
        require_print(finish(dc))
    except BaseException:
        abort(dc)
        raise
    return len(scenes)


class GdiDrawing:
    def __init__(self,gdi,dc):
        self.gdi = gdi
        self.dc = dc
        self.cap = signature(gdi,"GetDeviceCaps",c.c_int,w.HDC,c.c_int)
        self.select = signature(gdi,"SelectObject",w.HGDIOBJ,w.HDC,w.HGDIOBJ)
        self.delete = signature(gdi,"DeleteObject",w.BOOL,w.HGDIOBJ)
        self.stock = signature(gdi,"GetStockObject",w.HGDIOBJ,c.c_int)
        self.pen = signature(gdi,"CreatePen",w.HPEN,c.c_int,c.c_int,w.COLORREF)
        self.brush = signature(gdi,"CreateSolidBrush",w.HBRUSH,w.COLORREF)
        self.polyline = signature(gdi,"Polyline",w.BOOL,w.HDC,c.POINTER(w.POINT),c.c_int)
        self.polygon = signature(gdi,"Polygon",w.BOOL,w.HDC,c.POINTER(w.POINT),c.c_int)
        self.ellipse = signature(gdi,"Ellipse",w.BOOL,w.HDC,*([c.c_int]*4))
        self.font = signature(gdi,"CreateFontW",w.HFONT,*([c.c_int]*5),*([w.DWORD]*8),w.LPCWSTR)
        self.color = signature(gdi,"SetTextColor",w.COLORREF,w.HDC,w.COLORREF)
        self.background = signature(gdi,"SetBkMode",c.c_int,w.HDC,c.c_int)
        self.extent = signature(gdi,"GetTextExtentPoint32W",w.BOOL,w.HDC,w.LPCWSTR,c.c_int,c.POINTER(w.SIZE))
        self.text = signature(gdi,"TextOutW",w.BOOL,w.HDC,c.c_int,c.c_int,w.LPCWSTR,c.c_int)

    def page(self,scene,mono):
        dc = self.dc
        px,py = (self.cap(dc,i)/25.4 for i in (88,90))
        paper_w,paper_h,margin_x,margin_y = (self.cap(dc,i) for i in (110,111,112,113))
        width,height = (self.cap(dc,i) for i in (8,10))
        if min(px,py,width,height)<=0:
            raise LibraryError("Принтер не сообщил печатную область.")
        actual_size = getattr(scene, "actual_size", False)
        if actual_size and (scene.width*px > width or scene.height*py > height):
            raise LibraryError("Плата не помещается на выбранной бумаге в масштабе 1:1.")
        border = 0 if actual_size else 4
        scaled = min(1,width/(px*(scene.width-2*border)),height/(py*(scene.height-2*border)))
        if scaled < 1 or not paper_w or not paper_h:
            left = (width-scene.width*px*scaled)/2
            top = (height-scene.height*py*scaled)/2
        else:
            left = (paper_w-scene.width*px)/2-margin_x
            top = (paper_h-scene.height*py)/2-margin_y
            # Preserve scale on matching paper while keeping the frame inside the printable region.
            left = max(-border*px,min(left,width-(scene.width-border)*px))
            top = max(-border*py,min(top,height-(scene.height-border)*py))
        sx,sy = px*scaled,py*scaled
        if isinstance(scene, RasterPage):
            self.raster(scene.image, round(left), round(top), round(scene.width*sx), round(scene.height*sy))
            return
        self.background(dc,1)
        cache = {}
        for kind,*values in scene.items:
            if kind == "path":
                points,tone,stroke,closed,filled = values
                ink = self.ink(tone,mono,scene.colors)
                coordinates = (*points,points[0]) if closed and not filled else points
                array = (w.POINT*len(coordinates))(*(w.POINT(round(left+x*sx),round(top+y*sy)) for x,y in coordinates))
                pen = self.resource(cache,("pen",ink,round(stroke*sx)),self.pen,0,max(1,round(stroke*sx)),ink)
                previous = self.select(dc,pen)
                try:
                    if filled:
                        brush = self.resource(cache,("brush",ink),self.brush,ink)
                        before = self.select(dc,brush)
                        self.polygon(dc,array,len(array))
                        self.select(dc,before)
                    else:
                        self.polyline(dc,array,len(array))
                finally:
                    self.select(dc,previous)
            elif kind == "dot":
                x,y,r,tone = values
                ink = self.ink(tone,mono,scene.colors)
                pen = self.select(dc,self.stock(8))
                brush = self.select(dc,self.resource(cache,("brush",ink),self.brush,ink))
                self.ellipse(dc,round(left+(x-r)*sx),round(top+(y-r)*sy),round(left+(x+r)*sx),round(top+(y+r)*sy))
                self.select(dc,brush)
                self.select(dc,pen)
            else:
                x,y,content,h,tone,anchor,bold = values
                pixels = max(1,round(h*sy))
                font = self.resource(cache,("font",pixels,bold),self.font,-pixels,0,0,0,700 if bold else 400,
                                     0,0,0,1,0,0,4,0,"Segoe UI")
                previous = self.select(dc,font)
                count = len(content.encode("utf-16-le"))//2
                extent = w.SIZE()
                self.extent(dc,content,count,c.byref(extent))
                xx = left+x*sx - extent.cx*{"start":0,"middle":.5,"end":1}[anchor]
                self.color(dc,self.ink(tone,mono,scene.colors))
                self.text(dc,round(xx),round(top+y*sy-extent.cy/2),content,count)
                self.select(dc,previous)
        for handle in cache.values():
            self.delete(handle)

    def raster(self, image, x, y, width, height):
        stretch = signature(self.gdi,"StretchDIBits",c.c_int,w.HDC,*([c.c_int]*8),c.c_void_p,
                            c.POINTER(BitmapHeader),w.UINT,w.DWORD)
        pixels = image.convert("RGB").tobytes("raw", "BGRX")
        header = BitmapHeader(c.sizeof(BitmapHeader),image.width,-image.height,1,32)
        require_print(stretch(self.dc,x,y,width,height,0,0,image.width,image.height,
                              c.c_char_p(pixels),c.byref(header),0,0x00CC0020))

    @staticmethod
    def resource(cache,key,create,*args):
        if key not in cache:
            cache[key] = create(*args)
        return cache[key]

    @staticmethod
    def ink(tone,mono,colors=COLORS):
        return 0 if mono else int.from_bytes(bytes.fromhex(colors[tone][1:]),"little")
