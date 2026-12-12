from math import cos, isfinite, pi, radians, sin, sqrt
import json
import os
from pathlib import Path
import re
from shutil import which
from struct import iter_unpack, unpack_from
import subprocess
import tkinter as tk

from neuroboard.paths import PROJECT_ROOT
from neuroboard.theme import PAGE

from .geometry import LibraryError, drill_axis, mask_opening, paste_opening, rectangle
from .store import PREVIEW_LAYERS as LAYER_NAMES

BACK = PAGE
GRID = "#2b3e52"
AXIS = "#395165"
INK = "#dbe8f4"
MUTED = "#94aabd"
SILK = "#c7d7e3"
COPPER = "#e9b466"
MASK = "#408375"
PASTE = "#b1accb"
MESH_LIMIT = 24000

def decode_text(data):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1251", errors="replace")


def read_mesh(filename, data):
    default_color = (71, 150, 168)
    faces = []
    colors = []
    if Path(filename).suffix.lower() == ".stl":
        count = unpack_from("<I", data, 80)[0] if len(data) >= 84 else None
        if count is not None and 84+count*50 == len(data):
            if count > MESH_LIMIT:
                raise LibraryError(f"Сетка для просмотра должна содержать до {MESH_LIMIT} треугольников.")
            for values in iter_unpack("<12fH", memoryview(data)[84:]):
                faces.append((values[3:6], values[6:9], values[9:12]))
        else:
            vertices = re.findall(rb"(?m)^\s*vertex\s+(\S+)\s+(\S+)\s+(\S+)", data)
            if len(vertices) % 3 or len(vertices) > MESH_LIMIT*3:
                raise LibraryError("Некорректный STL или превышен лимит треугольников просмотра.")
            points = [tuple(map(float, vertex)) for vertex in vertices]
            faces = [tuple(points[index:index+3]) for index in range(0, len(points), 3)]
    elif Path(filename).suffix.lower() == ".obj":
        points = []
        vertex_colors = []
        for line in decode_text(data).splitlines():
            fields = line.partition("#")[0].split()
            if not fields:
                continue
            if fields[0] == "v":
                if len(fields) < 4 or len(points) >= MESH_LIMIT*3:
                    raise LibraryError("Некорректный OBJ или превышен лимит точек просмотра.")
                points.append(tuple(map(float, fields[1:4])))
                rgb = ()
                if len(fields) == 7:
                    try:
                        rgb = tuple(map(float, fields[4:7]))
                    except ValueError:
                        pass  # The geometry remains valid with unsupported vertex attributes.
                vertex_colors.append(tuple(round(channel * 255) for channel in rgb)
                                     if rgb and all(0 <= channel <= 1 for channel in rgb) else default_color)
            if fields[0] == "f":
                indices = [int(field.split("/")[0]) for field in fields[1:]]
                if len(indices) < 3 or any(i == 0 or abs(i) > len(points) for i in indices):
                    raise LibraryError("Грань OBJ ссылается на неизвестную точку.")
                if len(faces)+len(indices)-2 > MESH_LIMIT:
                    raise LibraryError(f"Сетка для просмотра должна содержать до {MESH_LIMIT} треугольников.")
                polygon = [points[i-1 if i>0 else i] for i in indices]
                faces.extend((polygon[0], polygon[i], polygon[i+1]) for i in range(1, len(polygon)-1))
                first = indices[0]
                colors.extend([vertex_colors[first-1 if first>0 else first]] * (len(polygon)-2))
    if not faces or any(not isfinite(n) or abs(n) > 1e6 for face in faces for point in face for n in point):
        raise LibraryError("В файле нет корректной трёхмерной сетки.")
    return list(zip(faces, colors or [default_color] * len(faces)))


def read_step(data):
    node = which("node")
    if os.name == "nt":
        system_arch = os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get("PROCESSOR_ARCHITECTURE", "")
        arch = {"AMD64": "x64", "ARM64": "arm64"}.get(system_arch.upper())
        if arch:
            local = PROJECT_ROOT / ".runtime" / "node"
            candidates = sorted(local.glob(f"node-v*-win-{arch}/node.exe"), reverse=True)
            node = next((str(candidate) for candidate in candidates if candidate.is_file()), node)
    folder = Path(__file__).with_name("step").resolve()
    if node is None or not (folder / "node_modules" / "occt-import-js").is_dir():
        raise LibraryError("Для просмотра STEP запустите setup-library.cmd или приложите сетку STL/OBJ.")
    try:
        process = subprocess.run([node, str(folder / "convert.cjs")], input=data, capture_output=True,
                                 timeout=25, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise LibraryError("STEP-файл слишком сложен для предпросмотра. Приложите упрощённую сетку STL или OBJ.") from None
    if process.returncode:
        errors = decode_text(process.stderr).strip().splitlines()
        raise LibraryError(errors[-1][:200] if errors else "Не удалось прочитать геометрию STEP.")
    model = json.loads(process.stdout)
    faces = [(tuple(tuple(point) for point in face), tuple(rgb)) for face, rgb in model]
    if any(not isinstance(n, (int, float)) or not isfinite(n) or abs(n) > 1e6
           for face, _ in faces for point in face for n in point):
        raise LibraryError("В STEP-файле есть некорректные координаты.")
    return faces


class Preview(tk.Canvas):
    def __init__(self, parent):
        super().__init__(parent, background=BACK, highlightthickness=0)
        self.mode = "footprint"
        self.component = None
        self.symbol_unit = None
        self.mesh = None
        self.layers = dict.fromkeys(LAYER_NAMES, True)
        self.layers["mask"] = False
        self.layers["paste"] = False
        self.message = ""
        self.zoom = 1.0
        self.pan = (0, 0)
        self.rotation = (-0.7, 0.6)
        self.drag = None
        self.frame_request = None
        self.view_changed = None
        self.view_request = None
        self.bind("<Configure>", lambda _: self.request_draw())
        self.bind("<MouseWheel>", self.on_zoom)
        self.bind("<ButtonPress-1>", self.drag_start)
        self.bind("<B1-Motion>", self.drag_move)
        self.bind("<ButtonRelease-1>", lambda _: setattr(self, "drag", None))
        self.bind("<Double-Button-1>", lambda _: self.reset())

    def show(self, mode, component, mesh=None, message="", *, symbol_unit=None):
        if self.view_request is not None:
            self.after_cancel(self.view_request)
            self.view_request = None
        self.mode, self.component, self.mesh, self.message = mode, component, mesh, message
        self.symbol_unit = symbol_unit
        self.reset(notify=False)

    def reset(self, *, notify=True):
        self.zoom = 1.0
        self.pan = (0, 0)
        self.rotation = (-0.7, 0.6)
        self.request_draw()
        if notify:
            self.notify_view()

    def apply_view(self, state):
        if self.view_request is not None:
            return
        self.zoom = state["zoom"]
        self.pan = tuple(state["pan"])
        self.rotation = tuple(state["rotation"])
        self.request_draw()

    def notify_view(self):
        if self.view_changed is not None:
            if self.view_request is not None:
                self.after_cancel(self.view_request)
            self.view_request = self.after(160, self.publish_view)

    def publish_view(self):
        self.view_request = None
        self.view_changed(zoom=self.zoom, pan=list(self.pan), rotation=list(self.rotation))

    def request_draw(self):
        if self.frame_request is None:
            self.frame_request = self.after_idle(self.draw)

    def on_zoom(self, event):
        self.zoom = min(10, max(0.25, self.zoom * (1.15 if event.delta > 0 else 1/1.15)))
        self.request_draw()
        self.notify_view()

    def drag_start(self, event):
        self.drag = (event.x, event.y)

    def drag_move(self, event):
        if self.drag is None:
            return
        dx, dy = event.x-self.drag[0], event.y-self.drag[1]
        if self.mode == "model_3d":
            yaw, pitch = self.rotation
            self.rotation = yaw+0.01*dx, pitch+0.01*dy
        else:
            px, py = self.pan
            self.pan = px+dx, py+dy
        self.drag = (event.x, event.y)
        self.request_draw()
        self.notify_view()

    def draw(self):
        self.frame_request = None
        self.delete("all")
        width, height = self.winfo_width(), self.winfo_height()
        for y in range(16, height, 20):
            for x in range(16, width, 20):
                self.create_rectangle(x, y, x+1, y+1, outline="", fill=GRID)
        if self.component is None or self.message:
            self.create_text(width/2, height/2, text=self.message or "Выберите компонент в библиотеке",
                             fill=MUTED, font=("Segoe UI", 12), width=max(230, width-70), justify="center")
            return
        if self.mode == "footprint":
            self.draw_footprint(width, height)
        elif self.mode == "symbol":
            self.draw_symbol(width, height)
        elif self.mode == "model_3d":
            self.draw_mesh(width, height)

    def world_map(self, points, width, height):
        xs, ys = zip(*points) if points else ((-1, 1), (-1, 1))
        unit = max(0.001, min(max(1,width-145)/max(1,max(xs)-min(xs)),
                          max(1,height-120)/max(1,max(ys)-min(ys))))*self.zoom
        px, py = self.pan
        cx = width/2-(max(xs)+min(xs))/2*unit+px
        cy = height/2+(max(ys)+min(ys))/2*unit+py
        return lambda x,y: (cx+x*unit, cy-y*unit), unit

    def flattened(self, world, points):
        return [value for x, y in points for value in world(x, y)]

    def draw_shape(self, world, pad, color, outline="", stroke=1):
        x, y = pad["x"], pad["y"]
        width, height = pad["width"], pad.get("height", pad["width"])
        if pad["shape"] == "circle":
            self.create_oval(*world(x-width/2, y+width/2), *world(x+width/2, y-width/2),
                             fill=color, outline=outline, width=stroke)
        else:
            points = rectangle(x, y, width, height, pad.get("angle_deg", 0))
            self.create_polygon(self.flattened(world, points), fill=color, outline=outline, width=stroke)

    def draw_drill(self, world, pad):
        if "drill_length" not in pad:
            self.draw_shape(world, dict(pad, width=pad["drill"], shape="circle"), BACK, MUTED)
            return
        radius = pad["drill"]/2
        angle = radians(pad["angle_deg"])
        points = []
        for (cx, cy), start in zip(drill_axis(pad), (angle+pi/2, angle-pi/2)):
            for step in range(13):
                theta = start+step*pi/12
                points.append((cx+radius*cos(theta), cy+radius*sin(theta)))
        self.create_polygon(self.flattened(world, points), fill=BACK, outline=MUTED)

    def draw_footprint(self, width, height):
        geometry = self.component["footprint"]
        config = self.component["profile"]["parameters"]
        default_stroke = config.get("min_silk_line_width_mm", 0.15)
        points = []
        for trace in geometry["silkscreen"]:
            radius = trace.get("width_mm", default_stroke)/2
            points.extend((x+offset, y+offset) for x, y in trace["points"] for offset in (-radius, radius))
        masks = [mask_opening(pad, config) for pad in geometry["pads"]] if self.layers["mask"] else []
        for pad in [*geometry["pads"], *geometry["holes"], *masks]:
            points.extend(rectangle(pad["x"], pad["y"], pad["width"], pad.get("height", pad["width"]),
                                    pad.get("angle_deg", 0)))
        world, unit = self.world_map(points, width, height)
        self.create_line(0, world(0,0)[1], width, world(0,0)[1], fill=AXIS, dash=(3, 6))
        self.create_line(world(0,0)[0], 0, world(0,0)[0], height, fill=AXIS, dash=(3, 6))
        for index, pad in enumerate(geometry["pads"]):
            if self.layers["copper"]:
                self.draw_shape(world, pad, COPPER, "#fac77e")
            if masks:
                self.draw_shape(world, masks[index], "", MASK, 2)
            if self.layers["paste"] and pad.get("paste"):
                self.draw_shape(world, paste_opening(pad, config), "", PASTE, 2)
        if self.layers["silk"]:
            for trace in geometry["silkscreen"]:
                path = trace["points"]+[trace["points"][0]] if trace["closed"] else trace["points"]
                width_px = max(1, trace.get("width_mm", default_stroke)*unit)
                self.create_line(self.flattened(world, path), fill=SILK, width=width_px,
                                 joinstyle=tk.ROUND, capstyle=tk.ROUND, tags=("silkscreen",))
        if self.layers["holes"]:
            for pad in geometry["pads"] + geometry["holes"]:
                if "drill" in pad:
                    self.draw_drill(world, pad)
        if unit >= 7 and (self.layers["copper"] or self.layers["holes"]):
            for pad in geometry["pads"]:
                text_color = INK if "drill" in pad or not self.layers["copper"] else "#362a28"
                self.create_text(*world(pad["x"], pad["y"]), text=pad["number"],
                                 font=("Consolas", 10, "bold"), fill=text_color)
        scale_mm = next((size for size in (10, 5, 2, 1, 0.5, 0.1) if size*unit < 110), 0.1)
        self.create_line(24, height-24, 24+scale_mm*unit, height-24, fill=INK, width=2)
        self.create_text(24, height-39, anchor="w", fill=MUTED, text=f"{scale_mm:g} мм", font=("Consolas", 9))

    def draw_symbol(self, width, height):
        symbol = self.component["design"]["symbol"]
        if "units" in symbol:
            symbol = self.symbol_unit or symbol["units"][0]
        points = [point for trace in symbol["graphics"] for point in trace["points"]]
        legs = []
        for pin in symbol["pins"]:
            angle = radians(pin["angle_deg"])
            x,y = pin["x"],pin["y"]
            end = (x+pin["length"]*cos(angle), y+pin["length"]*sin(angle))
            points.extend([(x,y), end])
            legs.append((pin, end))
        world, _ = self.world_map(points, width, height)
        for trace in symbol["graphics"]:
            path = trace["points"]+[trace["points"][0]] if trace["closed"] else trace["points"]
            self.create_line(self.flattened(world, path), fill=INK, width=2,
                             joinstyle=tk.ROUND, capstyle=tk.ROUND)
        for pin, end in legs:
            x, y = world(pin["x"], pin["y"])
            ex, ey = world(*end)
            unused = pin["electrical"] == "no_connect"
            self.create_line(x, y, ex, ey, fill=MUTED if unused else "#87e2d6", width=2)
            if unused:
                self.create_line(x-3, y-3, x+3, y+3, fill=MUTED)
                self.create_line(x-3, y+3, x+3, y-3, fill=MUTED)
            else:
                self.create_oval(x-3, y-3, x+3, y+3, fill=BACK, outline="#87e2d6", width=1)
            angle = pin["angle_deg"]
            dx, dy = {0: (1, 0), 90: (0, -1), 180: (-1, 0), 270: (0, 1)}[angle]
            number_x, number_y = (x+ex)/2, (y+ey)/2
            if dx:
                self.create_text(number_x, number_y-7, text=pin["number"], fill=MUTED,
                                 anchor="s", font=("Consolas", 9))
            else:
                self.create_text(number_x-8, number_y, text=pin["number"], fill=MUTED,
                                 anchor="e", font=("Consolas", 9))
            if pin.get("show_name", True) and pin["name"] != pin["number"]:
                self.create_text(ex+8*dx, ey+8*dy, text=pin["name"], fill=INK,
                                 anchor={0: "w", 90: "s", 180: "e", 270: "n"}[angle], font=("Segoe UI", 10))

    def draw_mesh(self, width, height):
        yaw, pitch = self.rotation
        cy, sy, cp, sp = cos(yaw), sin(yaw), cos(pitch), sin(pitch)
        vertices = [point for face, _ in self.mesh for point in face]
        bounds = [(min(axis), max(axis)) for axis in zip(*vertices)]
        center = [(low+high)/2 for low, high in bounds]
        span = sqrt(sum((high-low)**2 for low, high in bounds)) or 1
        unit = min(width, height)*0.78/span*self.zoom
        projected = {}

        def rotate(point):
            if point not in projected:
                x,y,z = (value-origin for value, origin in zip(point, center))
                u, v = x*cy-y*sy, x*sy+y*cy
                projected[point] = (u, v*sp+z*cp, v*cp-z*sp)
            return projected[point]

        polygons = []
        for face, rgb in self.mesh:
            points = [rotate(point) for point in face]
            a,b,c = points
            depth = (a[2]+b[2]+c[2])/3
            ux, uy, uz = (q-p for p, q in zip(a, b))
            vx, vy, vz = (q-p for p, q in zip(a, c))
            nx, ny, nz = uy*vz-uz*vy, uz*vx-ux*vz, ux*vy-uy*vx
            normal = sqrt(nx*nx + ny*ny + nz*nz)
            light = 0.54+0.46*abs(nz)/max(1e-20, normal)
            color = "#%02x%02x%02x" % tuple(round(channel*light) for channel in rgb)
            polygon = [coord for x,y,_ in points for coord in (width/2+x*unit, height/2-y*unit)]
            polygons.append((depth,polygon,color))
        for _, polygon, color in sorted(polygons, key=lambda entry: entry[0], reverse=True):
            self.create_polygon(polygon, fill=color, outline=color)
