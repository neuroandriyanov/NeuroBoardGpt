from collections import defaultdict
from math import cos, dist, hypot, sin, tau

from LibGpt.pcb_library.geometry import rectangle
from SchemGpt.pcb_schematic.drawing import Scene

from .checks import Connections, Geometry, copper, drill_data, mask_data, pad_geometry, pad_name, ratsnest, stencil_pad
from .model import SURFACES, placed_shape, transform


BASE_PALETTE = {
    "outline": "#769c98", "paper": "#12191d", "grid": "#4a6067",
    "air": "#42636a", "label": "#c0d4d5", "hole": "#12191d", "drill_outline": "#c0d4d5",
    "print": "#000000", "white": "#ffffff", "keepouts": "#9a8152", "keepout_fill": "#312b24",
}
VIEW_OVERLAYS = {"drill": "Отверстия", "keepouts": "Зоны запрета меди", "airwires": "Нити связей",
                 "refs": "Обозначения", "grid": "Сетка"}
DEFAULT_VIEW = ("outline", "top", "bottom", "silk_top", "drill", "keepouts", "airwires", "refs", "grid")
COMPONENT_SELECTION_COLOR = "#ffda70"
COMPONENT_SEARCH_COLOR = "#ff3131"
PANEL_STROKE_MM = .012


def component_highlight(view):
    ref = view["component_ref"]
    if ref is None:
        return None
    color = COMPONENT_SEARCH_COLOR if view["component_query"].strip() else COMPONENT_SELECTION_COLOR
    return {"ref": ref, "color": color}


def view_layers(layers):
    return {**{row["id"]:row["name"] for row in layers}, **LAYER_NAMES, **VIEW_OVERLAYS}
LAYER_NAMES = {
    "mask_top": "Верхняя маска", "mask_bottom": "Нижняя маска",
    "silk_top": "Верхняя шелкография", "silk_bottom": "Нижняя шелкография",
    "paste_top": "Верхняя паста", "paste_bottom": "Нижняя паста",
    "outline": "Контур",
}


def footprint_bounds(card):
    fp = card["footprint"]
    xs, ys = [], []
    for p in fp["pads"] + fp["holes"]:
        corners = rectangle(p["x"], p["y"], p["width"], p.get("height", p["width"]), p.get("angle_deg", 0))
        xs.extend(x for x, _ in corners)
        ys.extend(y for _, y in corners)
    for path in fp["silkscreen"]:
        xs.extend(p[0] for p in path["points"])
        ys.extend(p[1] for p in path["points"])
    return min(xs), min(ys), max(xs), max(ys)


def arrange(board, refs, at, width, gap, *, snap=True):
    result = {}
    left, y = at
    x, row_height = left, 0
    step = board.design["grid_mm"] if snap else .001
    gap = max(gap, step)
    for ref in refs:
        a, b, c, d = footprint_bounds(board.cards[ref])
        w, h = c-a+gap, d-b+gap+2.5
        if x != left and x+w > left+width:
            x, y, row_height = left, y-row_height, 0
        place_x = round(round((x-a+gap/2)/step)*step, 6)
        place_y = round(round((y-d-gap/2-2.5)/step)*step, 6)
        result[ref] = {"x": place_x, "y": place_y, "rotation": 0, "side": "top"}
        x, row_height = x+w, max(h, row_height)
    return result


def ordered_staging_refs(board):
    refs = [ref for ref in board.components if ref not in board.design["placements"]]
    unplaced = set(refs)
    order = {ref: i for i, ref in enumerate(refs)}
    links = Connections()
    sheets = {ref: board.components[ref].get("sheet_index", 0) for ref in refs}
    for net in board.nets.values():
        if net["class"].casefold() in ("power", "ground"):
            continue
        owners = {ref for ref, _ in net["pads"] if ref in unplaced}
        if not 2 <= len(owners) <= 6:
            continue
        groups = defaultdict(list)
        for ref in sorted(owners, key=order.get):
            groups[sheets[ref]].append(ref)
        for row in groups.values():
            for ref in row[1:]:
                links.join(row[0], ref)
    clusters = defaultdict(list)
    for ref in refs:
        clusters[sheets[ref], links.root(ref)].append(ref)
    rows = sorted(clusters.values(), key=lambda row: (sheets[row[0]], order[row[0]]))
    return [ref for row in rows for ref in row]


def staging(board):
    x0, _, x1, y1 = board.bounds()
    return arrange(board, ordered_staging_refs(board), (x1+8, y1), max(68, (x1-x0)*.9), 2.8, snap=False)


def layer_data(board, placements=None, pads=None, *, include_zone_faces=True):
    from .silkscreen import layout_silkscreen, paths_to_shapes

    placements = board.design["placements"] if placements is None else placements
    result = copper(board, pads)
    result.update({key: [] for key in SURFACES})
    for side, apertures in mask_data(board,placements,pads).items():
        result[f"mask_{side}"] = apertures
    for side, artwork in layout_silkscreen(board)["artwork"].items():
        result[f"silk_{side}"].extend(artwork)
    for ref, place in placements.items():
        card = board.cards[ref]
        side = place["side"]
        for pad in card["footprint"]["pads"]:
            shape = placed_shape(place, pad)
            opening = stencil_pad(board,shape)
            if opening and min(opening["width"],opening["height"]) > 0:
                pin = (ref,pad["number"])
                result[f"paste_{side}"].append(pad_geometry(("pad",*pin), None, pad_name(pin), opening))
        if ref not in board.design["placements"]:
            result[f"silk_{side}"].extend(paths_to_shapes(card["footprint"]["silkscreen"],place,0,ref))
    if include_zone_faces:
        from .zones import zone_faces
        for layer, shape in zone_faces(board):
            result[layer].append(shape)
    return result


def line_shape(a, b, width):
    return Geometry((), None, "", (a, b), width/2)


def draw_geometry(scene, geometry, project, tone):
    points = tuple(project(p) for p in geometry.points)
    if geometry.panel:
        scene.line(points, tone, PANEL_STROKE_MM, closed=True, fill=True)
    elif points[0] == points[1]:
        scene.dot(*points[0], geometry.radius, tone)
    else:
        scene.line(points, tone, 2*geometry.radius)


def project_rings(area, project):
    return tuple(tuple(project(p) for p in ring.coords[:-1]) for ring in (area.exterior,*area.interiors))


def board_scene(board, *, layers=None, view=True, connections=None, mirror=False, negative=False, holes=True, air=None,
                inspectable=False, compact_zones=False):
    """Build vector artwork, with ring-based copper pours for the live canvas when requested."""
    shown = set(layers if layers is not None else (DEFAULT_VIEW if view else ("top",)))
    x0, y0, x1, y1 = board.bounds()
    stage = staging(board) if view else {}
    place = board.design["placements"]
    palette = {**BASE_PALETTE, **board.design["colors"], **{k: v["color"] for k, v in board.layers.items()}}
    placements = {**place, **stage}
    pads = {**board.pads, **board.placed_pads(stage)} if stage else board.pads
    left, right, low, high = x0, x1, y0, y1
    boxes = {}
    if view:
        for ref, location in placements.items():
            a, b, c, d = footprint_bounds(board.cards[ref])
            corners = [transform(location, x, y) for x in (a,c) for y in (b,d)]
            xs, ys = zip(*corners)
            xmin,ymin,xmax,ymax = min(xs),min(ys),max(xs),max(ys)
            left, right = min(left,xmin-2), max(right,xmax+2)
            low, high = min(low,ymin-2), max(high,ymax+3)
            if inspectable:
                boxes[ref] = xmin,ymin,xmax,ymax
    scene = Scene(right-left, high-low, colors=palette)
    scene.origin = (left, high)
    if view:
        scene.background = palette["paper"]

    def project(p):
        x = right-p[0] if mirror else p[0]-left
        return x, high-p[1]

    contours = [[project(p) for p in ring] for ring in (board.design["outline"],*board.cutouts.values())]
    if view and "keepouts" in shown and board.design["keepouts"]:
        from .geometry_runtime import geometry
        from .zones import polygons
        geo = geometry()
        boundary = geo.Polygon(board.design["outline"])
        visible_copper = shown.intersection(board.layers)
        for row in board.design["keepouts"].values():
            if not row.get("visible",True):
                continue
            if visible_copper and "layers" in row and visible_copper.isdisjoint(row["layers"]):
                continue
            region = geo.Polygon(row["outline"]).intersection(boundary)
            for piece in polygons(region):
                ring = [project(p) for p in list(piece.exterior.coords)[:-1]]
                scene.line(ring, "keepout_fill", .05, closed=True, fill=True)
                scene.line(ring, "keepouts", .12, closed=True)
            if not region.is_empty:
                spot = region.representative_point()
                scene.text(*project((spot.x,spot.y)),row["label"],1.7,"keepouts","middle")
    if not view and negative:
        scene.line(contours[0], "print", .01, closed=True, fill=True)
        for ring in contours[1:]:
            scene.line(ring, "white", .01, closed=True, fill=True)
    if view and "airwires" in shown:
        if air is None:
            locations = {key: (pad["x"], pad["y"]) for key, pad in pads.items()}
            air = ratsnest(board, locations, connections or Connections())
        scene.air = air
        for wire in air:
            scene.line((project(wire["from"]), project(wire["to"])), "air", .09)
    data = layer_data(board, placements, pads)
    regions = defaultdict(list)
    if compact_zones:
        from .zones import fill_zones
        scene.zone_rings = {}
        for island in fill_zones(board)[0]:
            if island.layer in shown:
                projected = project_rings(island.area,project)
                regions[island.layer].append(projected)
                scene.zone_rings[island.key] = projected
    show_drills = holes and (not view or "drill" in shown)
    drill_rows = list(drill_data(board, placements, pads)) if show_drills or (view and inspectable) else ()
    if view and inspectable:
        drills = {key:(size,round(size+dist(*axis),6)) for key,_,_,axis,size,plated in drill_rows if plated}
        scene.probe_data = ({layer:data[layer] for layer in board.layers if layer in shown},
                            boxes,drills,getattr(scene,"air",[]),board.design["outline"],drill_rows if show_drills else ())
    # Paste and mask openings sit beneath copper. Keep top copper above the inner stack.
    stack = [*SURFACES, *reversed(board.layers), "outline"]
    stack = [key for key in stack if not key.startswith("silk_")] + ["silk_bottom","silk_top"]
    original = [key for key in layers] if not view and layers is not None else stack
    for layer in original:
        if layer not in shown:
            continue
        if layer == "outline":
            for ring in contours:
                scene.line(ring, "outline" if view else ("white" if negative else "print"), .15, closed=True)
            continue
        for shape in data[layer]:
            if compact_zones and shape.key and shape.key[0] == "zone":
                continue
            if view and "refs" not in shown and layer in ("silk_top","silk_bottom") and shape.key[2:] == ("reference",):
                continue
            draw_geometry(scene, shape, project, layer if view else ("white" if negative else "print"))
        for rings in regions[layer]:
            scene.items.append(("region", rings, layer))
    if show_drills:
        for _, _, _, points, size, plated in drill_rows:
            draw_geometry(scene, line_shape(*points, size), project, "hole" if view else ("print" if negative else "white"))
            if view and not plated and points[0] == points[1]:
                cx,cy = project(points[0])
                radius = size/2
                angles = (tau*i/32 for i in range(32))
                ring = [(cx+radius*cos(angle),cy+radius*sin(angle)) for angle in angles]
                scene.line(ring,"drill_outline",.15,closed=True)
    if view and "refs" in shown:
        for ref, where in stage.items():
            if not {where["side"], f"silk_{where['side']}"} & shown:
                continue
            a, b, c, d = footprint_bounds(board.cards[ref])
            high_y = max(transform(where,x,y)[1] for x in (a,c) for y in (b,d))
            scene.text(*project((where["x"], high_y+1.1)), ref, 1.1, "label", "middle")
    return scene


def component_scene(card):
    a, b, c, d = footprint_bounds(card)
    scene = Scene(c-a+2, d-b+2, colors={**BASE_PALETTE, "top": "#b25953", "silk": "#34785f"})
    def project(point):
        return point[0]-a+1, d-point[1]+1
    fp = card["footprint"]
    for row in fp["pads"]:
        draw_geometry(scene, pad_geometry((), None, "", row), project, "top")
        if "drill" in row:
            scene.dot(*project((row["x"], row["y"])), row["drill"]/2, "hole")
    for hole in fp["holes"]:
        scene.dot(*project((hole["x"], hole["y"])), hole["drill"]/2, "hole")
    for row in fp["silkscreen"]:
        scene.line([project(p) for p in row["points"]], "silk", row["width_mm"], closed=row["closed"])
    return scene


def snapshot(board, title, x, y, layers=None, *, air=None, scene=None):
    """Crop the live inspectable scene, or build one for an MCP submission."""
    from SchemGpt.pcb_schematic.corrections import WIDTH, HEIGHT
    if scene is None:
        if air is None and "airwires" in (layers if layers is not None else DEFAULT_VIEW):
            from .checks import inspect
            report, _ = inspect(board, include_air=True)
            air = report["airwires"]
        scene = board_scene(board, layers=layers, air=air)
    ox, oy = scene.origin
    width, height = 84, 56
    sx, sy = x-ox, oy-y
    left, top = max(0, min(scene.width-width, sx-width/2)), max(0, min(scene.height-height, sy-height/2))
    right, bottom = left+width, top+height
    scale = WIDTH/width
    view = Scene(WIDTH, HEIGHT)

    def project(p):
        return ((p[0]-left)*scale, (p[1]-top)*scale)

    def intersects(xmin, ymin, xmax, ymax):
        return xmin <= right and xmax >= left and ymin <= bottom and ymax >= top

    drawn_zones = set()
    for kind, *values in scene.items:
        if kind == "path":
            pts, _, stroke, closed, filled = values
            xs, ys = zip(*pts)
            if intersects(min(xs), min(ys), max(xs), max(ys)):
                view.line([project(p) for p in pts], "symbol", stroke*scale, closed=closed, fill=filled)
        elif kind == "region":
            _, layer = values
            if layer in drawn_zones:
                continue
            drawn_zones.add(layer)
            # The viewport groups pours into rings. Reuse the faces already available for probing.
            for shape in scene.probe_data[0][layer]:
                if not shape.key or shape.key[0] != "zone":
                    continue
                xmin, ymin, xmax, ymax = shape.bounds()
                if intersects(xmin-ox, oy-ymax, xmax-ox, oy-ymin):
                    view.line([project((px-ox,oy-py)) for px,py in shape.points], "symbol", PANEL_STROKE_MM*scale,
                              closed=True, fill=True)
        elif kind == "dot":
            px, py, radius, _ = values
            if left <= px <= right and top <= py <= bottom:
                view.dot(*project((px,py)), radius*scale, "wire")
        else:
            px,py,value,h,_,anchor,bold = values
            if left <= px <= right and top <= py <= bottom:
                view.text(*project((px,py)), value, h*scale, "ref", anchor, bold)
    nearest = min(board.pads.values(), key=lambda pad: hypot(x-pad["x"],y-pad["y"]), default=None)
    obj = None
    if nearest is not None and hypot(x-nearest["x"],y-nearest["y"]) <= 2:
        obj = {"kind":"pad","ref":nearest["ref"],"number":nearest["number"]}
    return {"anchor":{"x":round(x,3),"y":round(y,3),"target":obj}, "sheet_title":title,
            "view":{"x":ox+left,"y":oy-top-height,"width":width,"height":height,"axis":"xy_up"},
            "marker":project((sx, sy)), "items":view.items}
