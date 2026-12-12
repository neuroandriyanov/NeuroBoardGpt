from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from itertools import chain
from math import atan2, ceil, cos, floor, hypot, log10, radians, sin, tau
from pathlib import Path

from neuroboard.workspace import PAIR, check_pair

from LibGpt.pcb_library.geometry import LibraryError
from SchemGpt.pcb_schematic.ink_image import pillow

from .checks import drill_data
from .model import metric, transform
from .view import footprint_bounds, layer_data


MIN_ZOOM, MAX_ZOOM = .25, 14
DEFAULT_VIEW_3D = {"azimuth": 28, "elevation": 52, "zoom": 1, "pan": [0, 0], "thickness_mm": 1.5}
VIEW_3D_FIELDS = {
    "azimuth": {"type": "number", "minimum": -360, "maximum": 360, "description": "Поворот вокруг оси Z, градусы."},
    "elevation": {"type": "number", "minimum": -90, "maximum": 90, "description": "Подъём камеры, градусы. 90 — сверху, −90 — снизу."},
    "zoom": {"type": "number", "minimum": MIN_ZOOM, "maximum": MAX_ZOOM},
    "pan": {**PAIR, "description": "Сдвиг [X, Y] в долях ширины и высоты поля."},
    "thickness_mm": {"type": "number", "minimum": .1, "maximum": 20},
}
BACKGROUND = "#142028"
FACE_LIMIT = 65_000


def checked_camera(changes):
    if changes.keys() - VIEW_3D_FIELDS.keys():
        raise LibraryError("Неизвестный параметр 3D-вида.")
    result = {}
    for key, title in (("azimuth", "Поворот"), ("elevation", "Подъём камеры"),
                       ("zoom", "Масштаб"), ("thickness_mm", "Толщина текстолита")):
        if key in changes:
            field = VIEW_3D_FIELDS[key]
            result[key] = metric(changes[key], title, field["minimum"], field["maximum"])
    if "pan" in changes:
        check_pair(changes["pan"], "Сдвиг 3D-вида", limit=16)
        result["pan"] = list(changes["pan"])
    return result


def hole_ring(axis, diameter):
    (x, y), (u, v) = axis
    r = diameter/2
    angle = atan2(v-y, u-x)
    if (x, y) == (u, v):
        return tuple((x+r*cos(tau*i/12), y+r*sin(tau*i/12)) for i in range(12))
    return tuple((cx+r*cos(theta+tau*i/12), cy+r*sin(theta+tau*i/12))
                 for cx, cy, theta in ((u, v, angle-tau/4), (x, y, angle+tau/4)) for i in range(7))


def wall_edges(ring, *, inner):
    pairs = tuple(zip(ring, (*ring[1:], ring[0])))
    ccw = sum(x*v-y*u for (x, y), (u, v) in pairs) > 0
    sign = 1 if ccw != inner else -1
    for (x, y), (u, v) in pairs:
        length = hypot(u-x, v-y)
        if length:
            yield (x, y), (u, v), sign*(v-y)/length, sign*(x-u)/length, inner


def surface_images(board, bounds, outer, holes):
    _, image = pillow()
    from PIL import ImageDraw

    left, bottom, right, top = bounds
    unit = 2400/max(right-left, top-bottom)
    size = ceil((right-left)*unit)+1, ceil((top-bottom)*unit)+1
    mask = image.new("L", size)

    def pixel(point):
        x, y = point
        return (x-left)*unit, (top-y)*unit

    outline = ImageDraw.Draw(mask)
    outline.polygon(list(map(pixel, outer)), fill=255)
    for ring in holes:
        outline.polygon(list(map(pixel, ring)), fill=0)
    data = layer_data(board)
    textures = []
    for side in ("bottom", "top"):
        texture = image.new("RGBA", size, "#236447" if side == "top" else "#205b43")
        draw = ImageDraw.Draw(texture)
        for layer, default in ((side, "#367858"), (f"silk_{side}", "#dfe8da")):
            for shape in data[layer]:
                kind = shape.key[0] if shape.key else None
                color = default
                if layer == side and kind == "pad":
                    color = "#d4ae66"
                if layer == side and kind == "via" and not board.via_tented(board.design["vias"][shape.key[1]],side):
                    color = "#c5a269"
                points = list(map(pixel, shape.points))
                if shape.panel:
                    draw.polygon(points, fill=color)
                elif points[0] == points[1]:
                    x, y = points[0]
                    r = shape.radius*unit
                    draw.ellipse((x-r,y-r,x+r,y+r), fill=color)
                else:
                    draw.line(points, fill=color, width=max(1,round(2*shape.radius*unit)), joint="curve")
        texture.putalpha(mask)
        textures.append(texture)
    return tuple(textures), unit


def load_component_model(library, card):
    from LibGpt.pcb_library.preview import read_mesh, read_step

    assets = {item["kind"]: item for item in card.get("assets", ())}
    for kind in ("mesh_3d", "model_3d"):
        asset = assets.get(kind)
        if not asset:
            continue
        try:
            filename, data = library.read_asset(card["id"], kind)
            if sha256(data).hexdigest() != asset["sha256"]:
                continue
            suffix = Path(filename).suffix.lower()
            if suffix in (".stl", ".obj"):
                return read_mesh(filename, data)
            if suffix in (".step", ".stp"):
                return read_step(data)
        except (OSError, ValueError):
            continue
    return ()


def box(bounds, color):
    x, y, z, u, v, w = bounds
    points = ((x,y,z),(u,y,z),(u,v,z),(x,v,z),(x,y,w),(u,y,w),(u,v,w),(x,v,w))
    return tuple((tuple(points[i] for i in ids), color) for ids in
                 ((0,3,2,1),(4,5,6,7),(0,1,5,4),(1,2,6,5),(2,3,7,6),(3,0,4,7)))


def prepare_components(board, library, cancelled):
    detailed, simplified = [[], []], [[], []]
    cache = {}
    count = 0
    for ref, place in board.design["placements"].items():
        if cancelled is not None and cancelled():
            break
        card = board.cards[ref]
        key = card.get("id", ref), card.get("revision")
        if key not in cache:
            mesh = load_component_model(library, card)
            if mesh:
                xs, ys, zs = zip(*(p for face, _ in mesh for p in face))
                floor_z = max(0,min(zs))
                bounds = min(xs), min(ys), floor_z, max(xs), max(ys), max(floor_z+.1,max(zs))
            else:
                x, y, u, v = footprint_bounds(card)
                height = min(12,max(2, .32*min(u-x,v-y))) if card["footprint"].get("mount_type") == "tht" else .9
                bounds = x, y, 0, u, v, height
            prefix = ref.rstrip("0123456789")
            color = (184,145,108) if prefix == "C" else (78,126,132) if prefix == "X" else (57,65,73)
            cache[key] = mesh, box(bounds, color), color
        mesh, proxy, color = cache[key]
        side = int(place["side"] == "top")
        heights = 1 if side else -1
        points = {}

        def world(point):
            if point not in points:
                points[point] = (*transform(place, *point[:2]), heights*point[2])
            return points[point]

        proxy_faces = [(tuple(map(world, face)), rgb) for face, rgb in proxy]
        simplified[side].extend(proxy_faces)
        if not mesh or len(detailed[0])+len(detailed[1])+len(mesh) > FACE_LIMIT:
            detailed[side].extend(proxy_faces)
            continue
        for face, rgb in mesh:
            if rgb == (71,150,168):  # OBJ/STL readers use a single placeholder colour.
                rgb = (176,182,180) if max(p[2] for p in face) <= .16 else color
            detailed[side].append((tuple(map(world, face)), rgb))
        count += 1
    return detailed, simplified, count


@dataclass
class BoardScene3D:
    bounds: tuple
    textures: tuple
    texture_scale: float
    walls: tuple
    faces: list
    simplified: list
    modeled_components: int
    component_count: int


def prepare_scene(board, library, *, cancelled=None):
    outer = board.design["outline"]
    cutouts = tuple(board.cutouts.values())
    drills = tuple((hole_ring(axis, size), size) for _, _, _, axis, size, _ in drill_data(board))
    bounds = board.bounds()
    textures, unit = surface_images(board, bounds, outer, (*cutouts, *(ring for ring, _ in drills)))
    walls = (*wall_edges(outer, inner=False), *(edge for ring in cutouts for edge in wall_edges(ring, inner=True)),
             *(edge for ring, size in drills if size >= 1.2 for edge in wall_edges(ring, inner=True)))
    detailed, simplified, count = prepare_components(board, library, cancelled)
    return BoardScene3D(bounds, textures, unit, walls, detailed, simplified, count, len(board.design["placements"]))


def frame_mapping(scene, camera, width, height):
    left, bottom, right, top = scene.bounds
    span = max(1, hypot(right-left, top-bottom))
    scale = camera["zoom"]*.91*min(width, height/.81)/span
    px, py = camera["pan"]
    return scale, width*(.5+px), height*(.5+py)


def fit_zoom(scene, camera, width, height):
    unit, _, _ = frame_mapping(scene,{**camera,"zoom":1},width,height)
    x0,y0,x1,y1 = scene.bounds
    ox,oy = (x0+x1)/2,(y0+y1)/2
    z = camera["thickness_mm"]/2
    yaw,elevation = (radians(camera[key]) for key in ("azimuth","elevation"))
    cy,sy,sp,cp = cos(yaw),sin(yaw),sin(elevation),cos(elevation)
    horizontal = vertical = 0

    def include(point, offset):
        nonlocal horizontal,vertical
        x,y,h = point
        x,y = x-ox,y-oy
        horizontal = max(horizontal, abs(x*cy-y*sy))
        vertical = max(vertical, abs((x*sy+y*cy)*sp+(h+offset)*cp))

    for x in (x0,x1):
        for y in (y0,y1):
            include((x,y,0),-z)
            include((x,y,0),z)
    for side, faces in enumerate(scene.simplified):
        for face,_ in faces:
            for point in face:
                include(point,z if side else -z)
    span = max(1e-6,horizontal*unit/width,vertical*unit/height)
    return min(MAX_ZOOM,max(MIN_ZOOM,.46/span))


def paint_depth(frame, faces, surface, surface_depth):
    from .geometry_runtime import geometry
    geometry()
    import numpy as np

    _, image = pillow()
    width, height = frame.size
    pixels = np.array(frame)
    depth = np.full((height, width), -np.inf, dtype=np.float32)
    if surface is not None:
        opaque = np.asarray(surface.getchannel("A")) > 0
        np.copyto(depth, np.asarray(surface_depth, dtype=np.float32)[:, None], where=opaque)
    for corners, rgb in faces:
        # OBJ/STEP faces are triangles. The fallback boxes use convex quads.
        ax, ay, az = corners[0]
        for (bx, by, bz), (cx, cy, cz) in zip(corners[1:], corners[2:]):
            determinant = (bx-ax)*(cy-ay)-(by-ay)*(cx-ax)
            if abs(determinant) < 1e-10:
                continue
            x0 = max(0, ceil(min(ax,bx,cx)-.5))
            x1 = min(width, floor(max(ax,bx,cx)-.5)+1)
            y0 = max(0, ceil(min(ay,by,cy)-.5))
            y1 = min(height, floor(max(ay,by,cy)-.5)+1)
            if x0 >= x1 or y0 >= y1:
                continue
            iy, ix = np.ogrid[y0:y1, x0:x1]
            x, y = ix+.5-ax, iy+.5-ay
            u = (x*(cy-ay)-y*(cx-ax))/determinant
            v = (y*(bx-ax)-x*(by-ay))/determinant
            candidate = az+u*(bz-az)+v*(cz-az)
            local_depth = depth[y0:y1,x0:x1]
            visible = (u >= -1e-8) & (v >= -1e-8) & (u+v <= 1+1e-8) & (candidate > local_depth)
            local_depth[visible] = candidate[visible]
            pixels[y0:y1,x0:x1][visible] = rgb
    return image.fromarray(pixels)


def render_frame(scene, camera, size, *, fast=False, background=BACKGROUND):
    _, image = pillow()
    from PIL import ImageDraw

    yaw, elevation = (radians(camera[key]) for key in ("azimuth", "elevation"))
    cy, sy, sp, cp = cos(yaw), sin(yaw), sin(elevation), cos(elevation)
    width, height = size
    scale, left, top = frame_mapping(scene, camera, width, height)
    xmin, ymin, xmax, ymax = scene.bounds
    ox, oy = (xmin+xmax)/2, (ymin+ymax)/2
    z = camera["thickness_mm"]/2
    front = int(sp >= 0)
    frame = image.new("RGB", size, background)
    draw = ImageDraw.Draw(frame)

    def project(x, y, z):
        x, y = x-ox, y-oy
        u, v = x*cy-y*sy, x*sy+y*cy
        return left+scale*u, top-scale*(sp*v+cp*z), sp*z-cp*v

    def polygons(side):
        offset = z if side else -z
        projected = {}
        for face, rgb in (scene.simplified if fast else scene.faces)[side]:
            corners = []
            for point in face:
                q = projected.get(point)
                if q is None:
                    x, y, pz = point
                    q = projected[point] = project(x,y,pz+offset)
                corners.append(q)
            xs, ys, _ = zip(*corners)
            if min(xs) >= width or max(xs) < 0 or min(ys) >= height or max(ys) < 0:
                continue
            a,b,c = corners[:3]
            ux,uy,uz = (b[i]-a[i] for i in range(3))
            vx,vy,vz = (c[i]-a[i] for i in range(3))
            nx,ny,nz = uy*vz-uz*vy, uz*vx-ux*vz, ux*vy-uy*vx
            nz /= scale
            normal = hypot(nx,ny,nz)
            light = .64 + .36*abs(nz)/max(1e-20,normal)
            yield corners, tuple(round(v*light) for v in rgb)

    def draw_preview(side):
        def mean_depth(item):
            corners, _ = item
            return sum(p[2] for p in corners)/len(corners)

        for corners, rgb in sorted(polygons(side), key=mean_depth):
            draw.polygon([p[:2] for p in corners], fill=rgb)

    if fast:
        draw_preview(1-front)
    walls = []
    eye_x, eye_y = -cp*sy, -cp*cy
    for a,b,nx,ny,inner in scene.walls:
        facing = nx*eye_x + ny*eye_y
        if facing > 1e-7:
            tone = .75+.25*facing
            base = (73,68,48) if inner else (178,150,87)
            corners = [project(x,y,h) for (x,y),h in ((a,-z),(b,-z),(b,z),(a,z))]
            rgb = tuple(round(value*tone) for value in base)
            if fast:
                draw.polygon([p[:2] for p in corners], fill=rgb)
            else:
                walls.append((corners, rgb))
    surface = surface_depth = None
    if abs(sp) > .001:
        unit = scene.texture_scale
        surface_z = z if front else -z

        def sample(x, y):
            u = (x-left)/scale
            v = ((top-y)/scale - cp*surface_z)/sp
            return (ox-xmin+cy*u+sy*v)*unit, (ymax-oy+sy*u-cy*v)*unit

        x0,y0 = sample(0,0)
        x1,y1 = sample(1,0)
        x2,y2 = sample(0,1)
        surface = scene.textures[front].transform(size, image.Transform.AFFINE,
            (x1-x0,x2-x0,x0,y1-y0,y2-y0,y0), image.Resampling.BILINEAR)
        frame.paste(surface, (0,0), surface)
        if not fast:
            surface_depth = [sp*surface_z-cp*((top-y-.5)/scale-cp*surface_z)/sp for y in range(height)]
    if fast:
        draw_preview(front)
        return frame
    return paint_depth(frame,chain(walls,polygons(1-front),polygons(front)),surface,surface_depth)


def ruler_ticks(height, scale, center):
    power = 10**floor(log10(44/scale))
    major = next(value*power for value in (1,2,5,10) if value*power*scale >= 44)
    minor = major/5
    first = ceil((center-height+8)/(minor*scale))
    last = floor((center-24)/(minor*scale))
    return [(center-i*minor*scale, f"{i*minor:g}" if i%5 == 0 else None) for i in range(first,last+1)]


def image_with_rulers(scene, camera, width, height):
    _, image = pillow()
    from PIL import ImageDraw, ImageFont

    gutter = max(46, round(width*.045))
    field_width = width-2*gutter
    frame = render_frame(scene,camera,(field_width,height),background="white")
    scale, _, center = frame_mapping(scene,camera,field_width,height)
    result = image.new("RGB", (width,height), "white")
    result.paste(frame, (gutter,0))
    draw = ImageDraw.Draw(result)
    font_size = max(12,round(width/88))
    try:
        font = ImageFont.truetype("segoeui.ttf", font_size)
    except OSError:
        font = ImageFont.load_default(size=font_size)
    ticks = ruler_ticks(height, scale, center)
    for x, direction in ((gutter-1,-1),(width-gutter,1)):
        draw.line((x,0,x,height),fill="#9ba9ab")
        draw.text((x+direction*12,8),"mm",font=font,anchor="lt" if direction>0 else "rt",fill="#34464e")
        for y, number in ticks:
            draw.line((x,y,x+direction*(10 if number is not None else 4),y),fill="#536b74")
            if number is not None:
                draw.text((x+direction*13,y),number,font=font,anchor="lm" if direction>0 else "rm",fill="#34464e")
    return result


def print_image(image, title, *, owner=0):
    from SchemGpt.pcb_schematic.win_print import RasterPage, print_pages

    landscape = image.width >= image.height
    paper_width, paper_height = (277,190) if landscape else (190,277)
    scale = min(paper_width/image.width, paper_height/image.height)
    scene = RasterPage(image, image.width*scale, image.height*scale)
    paper = {"format": "A4", "orientation": "landscape" if landscape else "portrait"}
    return print_pages([scene], [paper], title, owner=owner, monochrome=False)


def export_view(store, project_id, expected_revision, *, path=None, overwrite=False, open_dialog=False,
                width_px=1800, height_px=1200):
    from SchemGpt.pcb_schematic.store import revision
    from .cam import save_payload
    from .model import boolean

    boolean(open_dialog, "Диалог печати")
    for value in (width_px, height_px):
        if type(value) is not int or not 320 <= value <= 2800:
            raise LibraryError("Размер изображения задаётся целым числом от 320 до 2800 пикселей.")
    summary, board = store.document(project_id)
    revision(summary["revision"], expected_revision)
    camera = store.get_board_3d_view(project_id)
    revision(camera["revision"], expected_revision)
    scene = prepare_scene(board,store.library)
    frame = image_with_rulers(scene,camera,width_px,height_px)
    result = {"project_id": project_id, "revision": expected_revision, "thickness_mm": camera["thickness_mm"],
              "width_px": width_px, "height_px": height_px, "modeled_components": scene.modeled_components,
              "simplified_components": scene.component_count-scene.modeled_components}
    if open_dialog:
        return {**result, "printed":print_image(frame,f"{summary['title']} · 3D")}
    buffer = BytesIO()
    frame.save(buffer, format="PNG")
    return {**result,"path":save_payload(store,summary,".3d.png",buffer.getvalue(),path,overwrite)}
