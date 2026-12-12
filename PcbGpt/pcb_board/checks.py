from collections import defaultdict
from dataclasses import dataclass
from math import floor, hypot

from LibGpt.pcb_library.geometry import axis_gap, drill_axis, edges, mask_opening, paste_opening, rectangle, rectangle_gap

from .contours import contains as inside
from .model import placed_shape

EPS = 1e-7
# Board coordinates are rounded to a millionth of a millimeter at each endpoint.
ANGLE_TOLERANCE = .0000021


@dataclass
class Geometry:
    key: tuple
    net: str | None
    name: str
    points: tuple
    radius: float = 0
    clearance: float = 0
    panel: bool = False
    text_anchor_x: float | None = None

    def bounds(self):
        x, y = zip(*self.points)
        r = self.radius
        return min(x)-r, min(y)-r, max(x)+r, max(y)+r


def pad_geometry(key, net, name, shape):
    center = (shape["x"], shape["y"])
    if shape["shape"] == "circle":
        return Geometry(key, net, name, (center, center), shape["width"]/2)
    return Geometry(key, net, name, tuple(rectangle(*center, shape["width"], shape["height"], shape["angle_deg"])),
                    panel=True)


def pad_name(key):
    ref, num, *occurrence = key
    return f"{ref}.{num}[{occurrence[0]}]" if occurrence else f"{ref}.{num}"


def separation(a, b):
    if a.panel and b.panel:
        return rectangle_gap(a.points, b.points)
    if not a.panel and not b.panel:
        return axis_gap(*a.points, *b.points) - a.radius - b.radius
    panel, line = (a, b) if a.panel else (b, a)
    if any(inside(panel.points,p) for p in line.points):
        return -line.radius
    return min(axis_gap(*line.points, *edge) for edge in edges(panel.points)) - line.radius


def edge_distance(shape, profile, cutouts=()):
    if not all(inside(profile,p) for p in shape.points):
        return -1
    for ring in cutouts:
        if any(inside(ring,p) for p in shape.points) or (shape.panel and inside(shape.points,ring[0])):
            return -1
    segments = edges(shape.points) if shape.panel else [shape.points]
    boundary = [edge for ring in (profile,*cutouts) for edge in edges(ring)]
    return min(axis_gap(*a,*b) for a in segments for b in boundary) - shape.radius


def drill_data(board, placements=None, pads=None):
    placements = board.design["placements"] if placements is None else placements
    pads = board.pads if pads is None else pads
    for key, pad in pads.items():
        if pad["kind"] == "tht":
            yield (("pad", *key), pad_name(key), pad["net"], drill_axis(pad), pad["drill"], True)
    for ref, place in placements.items():
        for index, hole in enumerate(board.cards[ref]["footprint"]["holes"], 1):
            hole = placed_shape(place, hole)
            yield (("hole", ref, index), f"{ref} · отверстие {index}", None, drill_axis(hole), hole["drill"], False)
    for key, via in board.design["vias"].items():
        yield (("via", key), key, via["net"], (via["at"], via["at"]), board.via_style(via)["drill_mm"], True)
    for key, hole in board.design["holes"].items():
        yield (("hole", key), key, None, (hole["at"], hole["at"]), hole["drill_mm"], False)


def mask_data(board, placements=None, pads=None):
    pads = board.pads if pads is None else pads
    settings = board.design["fabrication"]
    result = {"top":[], "bottom":[]}
    for key, pad in pads.items():
        opening = mask_opening(pad,settings)
        shape = pad_geometry(("pad",*key),pad["net"],pad_name(key),opening)
        for side in result.keys() & set(pad["layers"]):
            result[side].append(shape)
    for key,via in board.design["vias"].items():
        radius = board.via_style(via)["diameter_mm"]/2+settings["mask_expansion_mm"]
        aperture = Geometry(("via",key),via["net"],key,(via["at"],via["at"]),radius)
        for side in result:
            if not board.via_tented(via,side):
                result[side].append(aperture)
    for key,name,net,axis,size,plated in drill_data(board,placements,pads):
        if not plated:
            aperture = Geometry(key,net,name,axis,size/2+settings["mask_expansion_mm"])
            for side in result:
                result[side].append(aperture)
    return result


def stencil_pad(board, pad):
    settings = board.design["fabrication"]
    if pad.get("paste", pad["kind"] == "tht" and not settings["paste_smd_only"]):
        return paste_opening(pad,settings)
    return None


def copper(board, pads=None):
    result = {key: [] for key in board.layers}
    clearances = {key: board.design["trace_styles"][board.rule(key)["trace"]]["clearance_mm"] for key in board.nets}
    pads = board.pads if pads is None else pads
    for key, pad in pads.items():
        shape = pad_geometry(("pad", *key), pad["net"], pad_name(key), pad)
        shape.clearance = board.component_clearances.get(key[0],{}).get("pad_clearance_mm",clearances.get(shape.net,0))
        for layer in pad["layers"]:
            result[layer].append(shape)
    for key, track in board.design["tracks"].items():
        style = board.track_style(track)
        for a, b, width in board.track_segments(track):
            result[track["layer"]].append(Geometry(("track", key), track["net"], key, (a, b),
                                                  width/2, max(style["clearance_mm"], clearances[track["net"]])))
    for key, via in board.design["vias"].items():
        radius = board.via_style(via)["diameter_mm"]/2
        shape = Geometry(("via", key), via["net"], key, (via["at"], via["at"]), radius, clearances[via["net"]])
        for layer in result:
            result[layer].append(shape)
    return result


class Spatial:
    def __init__(self, step):
        self.step = step
        self.bins = defaultdict(list)

    def cells(self, bounds, margin):
        x0, y0, x1, y1 = bounds
        step = self.step
        return [(x, y) for x in range(floor((x0-margin)/step), floor((x1+margin)/step)+1)
                for y in range(floor((y0-margin)/step), floor((y1+margin)/step)+1)]

    def add(self, index, bounds):
        for cell in self.cells(bounds, 0):
            self.bins[cell].append(index)

    def close(self, bounds, margin):
        return sorted({i for cell in self.cells(bounds, margin) for i in self.bins.get(cell, ())})


class Connections:
    def __init__(self):
        self.parent = {}

    def root(self, key):
        parent = self.parent
        parent.setdefault(key, key)
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    def join(self, a, b):
        self.parent[self.root(a)] = self.root(b)


def connect_numbered_pads(board, connections):
    for key, pad in board.pads.items():
        if len(key) > 2 and pad["net"] is not None:
            # Multiple physical lands may be the same contact inside the component.
            connections.join(("pad",*key[:2]),("pad",*key))


def fixed_connections(board, by_layer):
    connections = Connections()
    connect_numbered_pads(board,connections)
    x0,y0,x1,y1 = board.bounds()
    for shapes in by_layer.values():
        index = Spatial(max(4,(x1-x0)/64,(y1-y0)/64))
        for i, item in enumerate(shapes):
            if item.net is None:
                continue
            bounds = item.bounds()
            for j in index.close(bounds,EPS):
                other = shapes[j]
                if item.key != other.key and item.net == other.net and separation(item,other) < EPS:
                    connections.join(item.key,other.key)
            index.add(i,bounds)
    return connections


def ratsnest(board, locations, connections):
    by_number = defaultdict(list)
    for key, pos in locations.items():
        by_number[key[:2]].append(pos)
    result = []
    for name, net in board.nets.items():
        groups = defaultdict(list)
        for ref, number in net["pads"]:
            points = by_number.get((ref, number))
            if points:
                groups[connections.root(("pad", ref, number))].extend(points)
        work = list(groups.values())
        if len(work) < 2:
            continue

        # Prim's algorithm over the endpoints of the currently disconnected islands.
        def nearest(a, b):
            return min((hypot(p[0]-q[0], p[1]-q[1]), p, q) for p in a for q in b)

        start = work.pop()
        pending = {i: nearest(start, group) for i, group in enumerate(work)}
        while pending:
            index = min(pending, key=pending.get)
            _, a, b = pending.pop(index)
            result.append({"net": name, "from": a, "to": b})
            for i in pending:
                pending[i] = min(pending[i], nearest(work[index], work[i]))
    return result


def inspect(board, *, include_air=False, include_connectivity=False):
    settings = board.design["fabrication"]
    issues = []
    dedup = set()
    connections = Connections()
    connect_numbered_pads(board,connections)
    outline = board.design["outline"]
    cutouts = tuple(board.cutouts.values())
    by_layer = copper(board)
    keepouts = {}
    if board.design["keepouts"]:
        from .geometry_runtime import geometry
        geo = geometry()
        keepouts = {key:geo.Polygon(row["outline"]) for key,row in board.design["keepouts"].items()}
        keepout_keys = list(keepouts)
        keepout_index = geo.STRtree(list(keepouts.values()))
    x0, y0, x1, y1 = board.bounds()
    cell = max(4, (x1-x0)/64, (y1-y0)/64)
    clearance = settings["min_copper_gap_mm"]
    search_gap = max(clearance, *(s["clearance_mm"] for s in board.design["trace_styles"].values()),
                     *(v for rule in board.component_clearances.values() for v in rule.values()))
    edge = settings["min_copper_to_board_edge_mm"]

    def issue(code, message, *objects, layer=None, warning=False, **details):
        key = (code, layer, objects)
        if key in dedup:
            return
        dedup.add(key)
        issues.append({"level": "warning" if warning else "error", "code": code, "message": message,
                       "objects": list(objects), **({"layer": layer} if layer else {}), **details})

    for ref in board.components.keys() - board.design["placements"].keys():
        issue("unplaced", f"{ref}: корпус не размещён.", ref, warning=True)

    indexes = {}
    for layer, shapes in by_layer.items():
        index = indexes[layer] = Spatial(cell)
        for i, a in enumerate(shapes):
            bounds = a.bounds()
            if edge_distance(a, outline, cutouts) + EPS < edge:
                issue("copper_edge", f"{a.name}: медь за контуром или слишком близко к краю.", a.name, layer=layer)
            if keepouts:
                nearby = [keepout_keys[j] for j in keepout_index.query(geo.box(*bounds).buffer(EPS))
                          if board.copper_forbidden(keepout_keys[j],a.key[0],a.net,layer)]
                if nearby:
                    a0,a1 = a.points[:2]
                    axis = (geo.Polygon(a.points) if a.panel else
                            geo.Point(a0) if a0 == a1 else geo.LineString(a.points))
                for key in nearby:
                    if keepouts[key].distance(axis) <= a.radius + EPS:
                        label = board.design["keepouts"][key]["label"]
                        issue("copper_keepout",f"{a.name}: медь в запретной зоне «{label}».",
                              a.name,key,layer=layer)
            for j in index.close(bounds, search_gap):
                b = shapes[j]
                if a.key == b.key or (a.key[0] == "pad" and a.key[:3] == b.key[:3]):
                    continue
                gap = separation(a, b)
                if a.net is not None and a.net == b.net:
                    if gap < EPS:
                        connections.join(a.key, b.key)
                    continue
                names = tuple(sorted((a.name, b.name)))
                required_gap = max(clearance,a.clearance,b.clearance)
                if a.key[0] == b.key[0] == "pad" and a.key[1] == b.key[1]:
                    inside_gap = board.component_clearances.get(a.key[1],{}).get("inside_gap_mm")
                    if inside_gap is not None:
                        required_gap = max(clearance,inside_gap)
                if gap < EPS:
                    issue("short", f"{' и '.join(names)}: медь разных цепей соприкасается.", *names, layer=layer)
                elif gap + EPS < required_gap:
                    issue("clearance", f"{' и '.join(names)}: зазор меди {gap:.3f} мм при минимуме {required_gap:g} мм.",
                          *names, layer=layer, actual_mm=round(gap, 6), required_mm=required_gap)
            index.add(i, bounds)

    for key, track in board.design["tracks"].items():
        style, rule = board.track_style(track), board.rule(track["net"])
        if track["layer"] not in rule["layers"]:
            issue("track_layer", f"{key}: слой запрещён правилом цепи.", key)
        minimum = max(settings["min_trace_width_mm"], board.design["trace_styles"][rule["trace"]]["min_width_mm"],
                      style["min_width_mm"])
        for index, (a, b, width) in enumerate(board.track_segments(track), 1):
            if width + EPS < minimum:
                issue("track_width", f"{key}: участок {index} ({width:g} мм) уже минимума {minimum:g} мм.",
                      key, str(index), layer=track["layer"])
            dx, dy = abs(a[0]-b[0]), abs(a[1]-b[1])
            if style["angle"] != "any" and min(dx, dy) > ANGLE_TOLERANCE and (
                style["angle"] == "90" or abs(dx-dy) > ANGLE_TOLERANCE
            ):
                issue("track_angle", f"{key}: угол не соответствует стилю.", key)

    for key, via in board.design["vias"].items():
        style = board.via_style(via)
        if style["drill_mm"] + EPS < settings["via_drill_mm"] or (
            (style["diameter_mm"]-style["drill_mm"])/2 + EPS < settings["via_annular_mm"]
        ):
            issue("via_size", f"{key}: отверстие или контактное кольцо меньше минимума.", key)

    for key, pad in board.pads.items():
        opening = stencil_pad(board,pad)
        if opening and min(opening["width"],opening["height"]) <= 0:
            issue("paste_aperture",f"{pad_name(key)}: уменьшение пасты убирает апертуру.",*key[:2])
    for side, apertures in mask_data(board).items():
        index = Spatial(cell)
        for i, shape in enumerate(apertures):
            bounds = shape.bounds()
            for j in index.close(bounds, settings["min_mask_web_mm"]):
                other = apertures[j]
                gap = separation(shape, other)
                if gap + EPS < settings["min_mask_web_mm"]:
                    issue("mask_web", f"{shape.name} и {other.name}: узкая перемычка маски.",
                          shape.name, other.name, layer=f"mask_{side}", warning=True)
            index.add(i, bounds)
        for key,via in board.design["vias"].items():
            if not board.via_tented(via,side):
                continue
            bore = Geometry(("via",key),via["net"],key,(via["at"],via["at"]),board.via_style(via)["drill_mm"]/2)
            for j in index.close(bore.bounds(),0):
                opening = apertures[j]
                if separation(bore,opening) < -EPS:
                    issue("via_mask_exposed",f"{key}: раскрытие {opening.name} заходит на закрытый переход.",
                          key,opening.name,layer=f"mask_{side}")

    drills = list(drill_data(board))
    holes = Spatial(cell)
    for i, (key, name, net, points, diameter, plated) in enumerate(drills):
        shape = Geometry(key, net, name, points, diameter/2)
        bounds = shape.bounds()
        if not plated and diameter + EPS < settings["min_npth_drill_mm"]:
            issue("drill_size", f"{name}: диаметр монтажного отверстия меньше минимума.", name)
        if edge_distance(shape, outline, cutouts) + EPS < edge:
            issue("drill_edge", f"{name}: отверстие за контуром или слишком близко к краю.", name)
        for j in holes.close(bounds, settings["min_hole_spacing_mm"]):
            _, other, _, axis, width, _ = drills[j]
            gap = axis_gap(*points, *axis) - (diameter+width)/2
            if gap < EPS or gap + EPS < settings["min_hole_spacing_mm"]:
                issue("drill_spacing", f"{name} и {other}: отверстия пересекаются или слишком близки.", name, other)
        holes.add(i, bounds)
        for layer, index in indexes.items():
            for j in index.close(bounds, settings["min_hole_copper_gap_mm"]):
                metal = by_layer[layer][j]
                if key == metal.key or (plated and net is not None and net == metal.net):
                    continue
                if separation(shape, metal) + EPS < settings["min_hole_copper_gap_mm"]:
                    issue("drill_copper", f"{name}: недостаточный зазор отверстия до {metal.name}.",
                          name, metal.name, layer=layer)

    from .zones import fill_zones, gap_to_keepout
    islands, zone_issues = fill_zones(board,by_layer,connections)
    for code, message, objects, layer in zone_issues:
        issue(code, message, *objects, layer=layer, warning=True)
    for island in islands:
        for anchor in island.anchors:
            connections.join(island.key,anchor)

    endpoints, connectivity = {}, {}
    unrouted = 0
    for name, net in sorted(board.nets.items()):
        groups, unplaced = defaultdict(list), []
        for ref, pin in net["pads"]:
            if (ref,pin) in board.pads_by_number:
                groups[connections.root(("pad",ref,pin))].append((ref,pin))
            else:
                unplaced.append((ref,pin))
        endpoints[name] = groups.keys()
        missing = max(0,len(groups)+len(unplaced)-1)
        unrouted += missing
        if missing:
            issue("unrouted", f"{name}: осталось соединений {missing}.", name, warning=True)
        if include_connectivity:
            connectivity[name] = {"unrouted":missing, "groups":list(groups.values()), "unplaced_pads":unplaced}
    for layer, shapes in by_layer.items():
        for a in shapes:
            if a.net is not None and connections.root(a.key) not in endpoints[a.net]:
                issue("isolated_copper", f"{a.name}: участок {a.net} без связи с площадками.", a.name,
                      layer=layer, warning=True)
    for island in islands:
        if keepouts:
            zone = board.design["zones"][island.zone]
            zone_gap = max(zone["keepout_clearance_mm"], *zone["keepout_clearances_mm"].values(), EPS)
            for index in keepout_index.query(island.area, predicate="dwithin", distance=zone_gap+EPS):
                key = keepout_keys[index]
                if not board.copper_forbidden(key, "zone", island.net, island.layer):
                    continue
                region = keepouts[key]
                actual = island.area.distance(region)
                required = gap_to_keepout(zone, key)
                if actual > EPS and actual+EPS >= required:
                    continue
                label = board.design["keepouts"][key]["label"]
                if actual <= EPS:
                    message = f"Заливка {island.zone} касается запретной зоны «{label}» или заходит в неё."
                else:
                    message = f"Зазор заливки {island.zone} до зоны «{label}» {actual:.3f} мм при минимуме {required:g} мм."
                at = geo.shortest_line(island.area, region).coords[0]
                issue("copper_keepout", message, island.zone, key, layer=island.layer,
                      actual_mm=round(actual, 6), required_mm=required, at=[round(value, 6) for value in at])
        if connections.root(island.key) not in endpoints[island.net]:
            issue("isolated_copper",f"{island.zone}: заливка без связи с площадками.",island.zone,
                  str(island.index+1),layer=island.layer,warning=True)
    from .silkscreen import layout_silkscreen
    issues.extend(layout_silkscreen(board)["issues"])
    from .copper_contacts import count_contacts
    issues.extend(count_contacts(board, by_layer)["issues"])
    report = {"issues": issues, "errors": sum(i["level"] == "error" for i in issues),
              "warnings": sum(i["level"] == "warning" for i in issues), "unrouted": unrouted}
    if include_air:
        locations = {key: (pad["x"],pad["y"]) for key,pad in board.pads.items()}
        report["airwires"] = ratsnest(board, locations, connections)
    if include_connectivity:
        report["connectivity"] = connectivity
    return report, connections
