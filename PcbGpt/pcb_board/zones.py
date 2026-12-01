from collections import defaultdict
from dataclasses import dataclass
from math import cos, hypot, pi, radians, sin

from .geometry_runtime import geometry


MARGIN = .003
AREA_EPSILON = 1e-8
CLEARANCE_SEGMENTS = 24


@dataclass
class Island:
    zone: str
    layer: str
    net: str
    index: int
    area: object
    anchors: tuple

    @property
    def key(self):
        return ("zone", self.zone, self.index)


@dataclass
class Contact:
    item: object
    land: object
    config: dict
    spokes: list


@dataclass
class ZoneFill:
    islands: list
    contacts: list
    dropped: list
    issues: list
    boundary: object
    trimmed_mm2: float


def shape_axis(points, geo):
    return geo.Point(points[0]) if points[0] == points[1] else geo.LineString(points)


def physical(shape, geo):
    if shape.panel:
        return geo.Polygon(shape.points)
    return shape_axis(shape.points,geo).buffer(shape.radius,quad_segs=16)


def clearance_buffer(shape, distance):
    # Round GEOS buffers use chords. Enlarge the offset so the chords respect the requested gap.
    factor = cos(pi/(2*CLEARANCE_SEGMENTS))
    return shape.buffer(distance/factor,quad_segs=CLEARANCE_SEGMENTS)


def copper_clearance(item, shape, gap, geo):
    if item.panel:
        return clearance_buffer(shape,gap)
    return clearance_buffer(shape_axis(item.points,geo),item.radius+gap)


def polygons(area):
    if area.is_empty:
        return
    if area.geom_type == "Polygon":
        yield area
    elif hasattr(area,"geoms"):
        for part in area.geoms:
            yield from polygons(part)


def join_area(first, second):
    return first.intersection(second).area > AREA_EPSILON


def line_parts(area):
    if area.geom_type == "LineString" and area.length > MARGIN:
        yield area
    elif hasattr(area,"geoms"):
        for part in area.geoms:
            yield from line_parts(part)


def branches(land, cfg, safe, field, inner_field, other_openings, reach, geo):
    half = cfg["spoke_width_mm"]/2
    center = land.centroid
    if inner_field.is_empty or not land.covers(center.buffer(half)):
        return []
    x0,y0,x1,y1 = land.bounds
    length = hypot(x1-x0,y1-y0)/2 + cfg["gap_mm"] + 2*half + 2*reach + MARGIN
    result = []
    for index in range(cfg["spokes"]):
        angle = (cfg["angle"]+360*index/cfg["spokes"]) % 360
        heading = radians(angle)
        tip = (center.x+length*cos(heading),center.y+length*sin(heading))
        ray = geo.LineString((center.coords[0],tip))
        spans = list(line_parts(ray.intersection(inner_field)))
        if not spans:
            continue
        first = min(min(ray.project(geo.Point(span.coords[0])),ray.project(geo.Point(span.coords[-1])))
                    for span in spans)
        # Reach into a part of the field wide enough to accept the entire spoke.
        end = ray.interpolate(first+MARGIN)
        stroke = geo.LineString((center.coords[0],end.coords[0])).buffer(half,cap_style="flat")
        if stroke.area <= AREA_EPSILON:
            continue
        copper = stroke.intersection(safe).difference(other_openings)
        if stroke.difference(copper.union(land)).area > AREA_EPSILON:
            continue
        pieces = [piece for piece in polygons(copper) if join_area(piece,land) and join_area(piece,field)]
        if pieces:
            result.append((angle,geo.union_all(pieces)))
    return result


def contact_config(board, zone, item):
    if item.key[0] == "via":
        return ({**zone["thermal"],"mode":"solid"} | zone["thermal_by_kind"].get("via",{})
                | zone["via_connections"].get(item.key[1],{}))
    logical = ".".join(item.key[1:3])
    return (zone["thermal"] | zone["thermal_by_kind"].get(board.pads[item.key[1:]]["kind"],{})
            | zone["connections"].get(logical,{}) | zone["connections"].get(item.name,{}))


def gap_to_keepout(zone, name):
    return max(zone["keepout_clearance_mm"],zone["keepout_clearances_mm"].get(name,0))


def region_geometry(board, zone, profile, cutouts, keepouts, geo):
    base_edge = board.design["fabrication"]["min_copper_to_board_edge_mm"]
    edge = max(base_edge,zone["edge_clearance_mm"]) + MARGIN
    opening = max(base_edge,zone["cutout_clearance_mm"]) + MARGIN
    boundary = geo.Polygon(zone["outline"]).intersection(clearance_buffer(profile,-edge))
    obstacles = [clearance_buffer(shape,opening) for shape in cutouts.values()]
    obstacles.extend(clearance_buffer(shape,gap_to_keepout(zone,name)+MARGIN)
                     for name,shape in keepouts.items()
                     if board.copper_forbidden(name,"zone",zone["net"],zone["layer"]))
    return boundary.difference(geo.union_all(obstacles))


def generate_fills(board, ordered, regions, metal, rules, holes, base_clearance, geo, removed):
    computed = defaultdict(list)
    fills = {}
    for name, zone in ordered:
        net, layer = zone["net"], zone["layer"]
        effective = max(base_clearance,rules[net],zone["clearance_mm"])
        outer = regions[name]
        issues = []
        for ref in zone["via_connections"]:
            if board.design["vias"].get(ref,{}).get("net") != net:
                issues.append(("zone_contact_target",f"{name}: переход {ref} отсутствует в цепи {net}.",(name,ref),layer))
        for ref in sorted(zone["keepout_clearances_mm"].keys() - board.design["keepouts"].keys()):
            issues.append(("zone_keepout_target",f"{name}: зона запрета {ref} отсутствует.",(name,ref),layer))
        requested = zone["region_point"]
        if requested is not None:
            point = geo.Point(requested)
            outer = geo.union_all([part for part in polygons(outer) if part.covers(point)])
            if outer.is_empty:
                issues.append(("zone_region_point",f"{name}: точка вне доступной области заливки.",(name,),layer))
        if name in removed:
            outer = outer.difference(removed[name])
        items, shapes, tree, search_gap = metal[layer]
        indexed = list(tree.query(outer.buffer(max(search_gap,effective,zone["track_clearance_mm"])+MARGIN)))
        obstacles = [
            copper_clearance(items[i],shapes[i],max(effective,items[i].clearance,
                             zone["track_clearance_mm"] if items[i].key[0] == "track" else 0)+MARGIN,geo)
            for i in indexed if items[i].net != net
        ]
        obstacles.extend(hole for other,plated,hole in holes
                         if (not plated or other != net) and hole.intersects(outer))
        obstacles.extend(clearance_buffer(shape,max(effective,clearance)+MARGIN)
                         for other,clearance,shape in computed[layer] if other != net and not shape.is_empty)
        safe = outer.difference(geo.union_all(obstacles))
        ancestors = [(items[i],shapes[i]) for i in indexed if items[i].net == net and shapes[i].intersects(outer)]
        contacts = []
        exclusions = {}
        for item,land in ancestors:
            if item.key[0] == "track":
                continue
            config = contact_config(board,zone,item)
            contacts.append(Contact(item,land,config,[]))
            if config["mode"] != "solid":
                exclusions[item.key] = copper_clearance(item,land,config["gap_mm"],geo)
        field = safe.difference(geo.union_all(list(exclusions.values())))
        untrimmed = field.area
        trim = max(zone["min_width_mm"]/2,zone["corner_radius_mm"])
        if trim:
            # Restrict the rounded field to the original safe geometry, including its clearances.
            field = field.buffer(-trim,quad_segs=12).buffer(trim,quad_segs=12).intersection(field)
        clipped_area = max(0,untrimmed-field.area)
        bridges = []
        widths = {}
        opening_keys = tuple(exclusions)
        opening_index = geo.STRtree(list(exclusions.values()))
        for contact in contacts:
            cfg = contact.config
            if cfg["mode"] != "thermal":
                continue
            width = cfg["spoke_width_mm"]
            if width not in widths:
                widths[width] = field.buffer(-width/2,quad_segs=12)
            reach = cfg["gap_mm"]+2*width+2*trim+MARGIN
            x0,y0,x1,y1 = contact.land.bounds
            span = geo.box(x0-reach,y0-reach,x1+reach,y1+reach)
            nearby = [exclusions[key] for index in opening_index.query(span)
                      if (key := opening_keys[index]) != contact.item.key]
            contact.spokes = branches(contact.land,cfg,safe,field,widths[width],geo.union_all(nearby),trim,geo)
            bridges.extend(piece for _,piece in contact.spokes)
        fill = geo.union_all([field,*bridges])
        islands, dropped = [], []
        for index, piece in enumerate(sorted(polygons(fill),key=lambda part:part.bounds)):
            if piece.area < max(zone["min_area_mm2"],AREA_EPSILON):
                dropped.append((piece,"min_area"))
                continue
            anchors = tuple(dict.fromkeys(item.key for item,shape in ancestors if join_area(piece,shape)))
            islands.append(Island(name,layer,net,index,piece,anchors))
        computed[layer].append((net,effective,geo.union_all([piece.area for piece in islands])))
        fills[name] = ZoneFill(islands,contacts,dropped,issues,outer,clipped_area)
    return fills


def connected_islands(board, fills, copper_connections, geo):
    from .checks import Connections

    connections = Connections()
    connections.parent = copper_connections.parent.copy()
    by_net = defaultdict(list)
    for result in fills.values():
        for island in result.islands:
            by_net[island.layer,island.net].append(island)
            for anchor in island.anchors:
                connections.join(island.key,anchor)
    for items in by_net.values():
        tree = geo.STRtree([item.area for item in items])
        for index, island in enumerate(items):
            adjacent = []
            for other_index in tree.query(island.area,predicate="intersects"):
                if other_index >= index:
                    continue
                other = items[other_index]
                intersection = island.area.intersection(other.area)
                # A shared edge is continuous copper. A single common point is not.
                if intersection.area > AREA_EPSILON or intersection.length > MARGIN:
                    connections.join(island.key,other.key)
                    adjacent.append(other.key)
            island.anchors += tuple(adjacent)
    roots = {connections.root(("pad",*key)) for key,pad in board.pads.items() if pad["net"] is not None}
    return {island.key for result in fills.values() for island in result.islands if connections.root(island.key) in roots}


def zone_issues(name, zone, fill, actual):
    layer = zone["layer"]
    result = list(fill.issues)
    for contact in fill.contacts:
        cfg = contact.config
        if cfg["mode"] != "thermal":
            continue
        count = len(retained_spokes(contact,actual))
        if count < cfg.get("min_spokes",cfg["spokes"]):
            result.append(("zone_thermal",f"{name} · {contact.item.name}: спиц полной ширины {count} из {cfg['spokes']}.",
                           (name,contact.item.name),layer))
    if not fill.islands:
        result.append(("zone_empty",f"{name}: после вычитания зазоров не осталось подходящих островков.",(name,),layer))
    return result


def retained_spokes(contact, actual):
    return [angle for angle,piece in contact.spokes if piece.difference(actual).area <= AREA_EPSILON]


def fill_zones(board, by_layer=None, connections=None):
    design = board.design
    if not design["zones"]:
        return (), ()
    ready = getattr(board, "_zone_result", None)
    if ready is not None:
        return ready
    from .checks import copper, drill_data, fixed_connections
    geo = geometry()
    if by_layer is None:
        by_layer = copper(board)
    rules = {net: design["trace_styles"][board.rule(net)["trace"]]["clearance_mm"] for net in board.nets}
    base_clearance = design["fabrication"]["min_copper_gap_mm"]
    if connections is None:
        connections = fixed_connections(board,by_layer)
    profile = geo.Polygon(design["outline"])
    cutouts = {name:geo.Polygon(ring) for name,ring in board.cutouts.items()}
    keepouts = {key:geo.Polygon(row["outline"]) for key,row in design["keepouts"].items()}
    holes = []
    for _,_,net,axis,diameter,plated in drill_data(board):
        radius = diameter/2 + design["fabrication"]["min_hole_copper_gap_mm"] + MARGIN
        holes.append((net,plated,clearance_buffer(shape_axis(axis,geo),radius)))
    layers = {zone["layer"] for zone in design["zones"].values()}
    metal = {}
    for layer in layers:
        items = by_layer[layer]
        shapes = [physical(item,geo) for item in items]
        search_gap = max((item.clearance for item in items),default=0)
        metal[layer] = (items,shapes,geo.STRtree(shapes),search_gap)
    ordered = sorted(design["zones"].items(),key=lambda item:(-item[1]["priority"],item[0]))
    regions = {name:region_geometry(board,zone,profile,cutouts,keepouts,geo) for name,zone in ordered}
    fills = generate_fills(board,ordered,regions,metal,rules,holes,base_clearance,geo,{})
    connected = connected_islands(board,fills,connections,geo)
    removed = {}
    for index,(name,zone) in enumerate(ordered):
        if zone["keep_islands"]:
            continue
        isolated = [island.area for island in fills[name].islands if island.key not in connected]
        if not isolated:
            continue
        later = [(regions[other],max(base_clearance,rules[zone["net"]],rules[config["net"]],
                                    zone["clearance_mm"],config["clearance_mm"])+MARGIN)
                 for other,config in ordered[index+1:]
                 if config["layer"] == zone["layer"] and config["net"] != zone["net"]]
        if any(area.distance(region) <= gap for area in isolated for region,gap in later if not region.is_empty):
            removed[name] = geo.union_all(isolated)
    if removed:
        # Let later, foreign-net pours recover copper that an isolated island had reserved.
        provisional = fills
        fills = generate_fills(board,ordered,regions,metal,rules,holes,base_clearance,geo,removed)
        for name in removed:
            fills[name].dropped.extend((island.area,"unconnected") for island in provisional[name].islands
                                       if island.key not in connected)
        connected = connected_islands(board,fills,connections,geo)
    islands, issues = [], []
    for index,(name,zone) in enumerate(ordered):
        fill = fills[name]
        keep = []
        for island in fill.islands:
            if zone["keep_islands"] or island.key in connected:
                keep.append(island)
            else:
                fill.dropped.append((island.area,"unconnected"))
        fill.islands = keep
        islands.extend(keep)
        actual = geo.union_all([island.area for island in keep])
        issues.extend(zone_issues(name,zone,fill,actual))
        for other, peer in ordered[index+1:]:
            if (peer["layer"],peer["priority"]) == (zone["layer"],zone["priority"]) and peer["net"] != zone["net"]:
                if join_area(fill.boundary,fills[other].boundary):
                    issues.append(("zone_priority",f"{name} и {other}: равный приоритет. Первым заполняется {name}.",
                                   (name,other),zone["layer"]))
    ready = tuple(islands), tuple(issues)
    board._zone_fills = fills
    board._zone_connected = connected
    board._zone_metals = metal
    board._zone_result = ready
    return ready


def zone_faces(board):
    from .checks import Geometry
    islands, _ = fill_zones(board)
    if not islands:
        return
    geo = geometry()
    for island in islands:
        area = island.area
        # A Gerber region and a Tk polygon both represent a simple filled face.
        # Triangulation preserves holes without clearing copper that belongs to other objects.
        faces = polygons(geo.constrained_delaunay_triangles(area)) if area.interiors else (area,)
        for face in faces:
            points = tuple((float(x),float(y)) for x,y in list(face.exterior.coords)[:-1])
            yield island.layer, Geometry(island.key,island.net,island.zone,points,panel=True)


def measured_gap(actual, required, obstacle=None, object_id=None):
    return {"required_mm":required,"actual_mm":None if actual.is_empty or obstacle is None
            else round(actual.distance(obstacle),6),**({"object":object_id} if object_id is not None else {})}


def nearest_gap(actual, rows, required, geo):
    if actual.is_empty or not rows:
        return measured_gap(actual,required)
    index = geo.STRtree([shape for _,shape,_ in rows]).nearest(actual)
    name, shape, limit = rows[index]
    return measured_gap(actual,limit,shape,name)


def fill_clearances(board, zone, actual, other_zones, geo):
    layer, net = zone["layer"], zone["net"]
    base_edge = board.design["fabrication"]["min_copper_to_board_edge_mm"]
    edge = max(base_edge,zone["edge_clearance_mm"])
    inner = max(base_edge,zone["cutout_clearance_mm"])
    settings = board.design
    limit = max(settings["fabrication"]["min_copper_gap_mm"],zone["clearance_mm"],
                settings["trace_styles"][board.rule(net)["trace"]]["clearance_mm"])
    track_limit = max(limit,zone["track_clearance_mm"])
    items, shapes, _, _ = board._zone_metals[layer]
    foreign = [(item,shape) for item,shape in zip(items,shapes) if item.net != net]
    tracks = [(item.name,shape,max(track_limit,item.clearance))
              for item,shape in foreign if item.key[0] == "track"]
    pads_and_vias = [(item.name,shape,max(limit,item.clearance))
                     for item,shape in foreign if item.key[0] != "track"]
    cutouts = [(name,geo.Polygon(ring),inner) for name,ring in board.cutouts.items()]
    keepouts = [(name,geo.Polygon(row["outline"]),gap_to_keepout(zone,name))
                for name,row in settings["keepouts"].items() if board.copper_forbidden(name,"zone",net,layer)]
    peers = []
    for name, shape in other_zones.items():
        peer = settings["zones"][name]
        if peer["layer"] == layer and peer["net"] != net and not shape.is_empty:
            peer_limit = settings["trace_styles"][board.rule(peer["net"])["trace"]]["clearance_mm"]
            peers.append((name,shape,max(limit,peer_limit,peer["clearance_mm"])))
    return {"edge":measured_gap(actual,edge,geo.LineString([*settings["outline"],settings["outline"][0]])),
            "cutout":nearest_gap(actual,cutouts,inner,geo),
            "keepout":nearest_gap(actual,keepouts,zone["keepout_clearance_mm"],geo),
            "track":nearest_gap(actual,tracks,track_limit,geo),
            "pad_or_via":nearest_gap(actual,pads_and_vias,limit,geo),
            "zone":nearest_gap(actual,peers,limit,geo)}


def fill_details(board, name, zone, actual, all_areas, geo):
    fill = board._zone_fills[name]
    contacts = []
    for contact in sorted(fill.contacts,key=lambda contact:contact.item.key):
        item, cfg = contact.item, contact.config
        kind = "via" if item.key[0] == "via" else board.pads[item.key[1:]]["kind"]
        data = {"id":list(item.key),"name":item.name,"kind":kind,"mode":cfg["mode"],
                "connected":join_area(actual,contact.land)}
        if cfg["mode"] != "solid":
            data["gap_mm"] = cfg["gap_mm"]
        if cfg["mode"] == "thermal":
            angles = retained_spokes(contact,actual)
            data.update(spokes_requested=cfg["spokes"],min_spokes=cfg.get("min_spokes",cfg["spokes"]),
                        spokes_actual=len(angles),spoke_width_mm=cfg["spoke_width_mm"],spoke_angles=angles)
        contacts.append(data)
    return {"clearances":fill_clearances(board,zone,actual,all_areas,geo),"contacts":contacts,
            "trimmed_mm2":round(fill.trimmed_mm2,6),
            "retained_islands":[{"index":piece.index,"connected":piece.key in board._zone_connected,
                                 "anchors":list(piece.anchors),"area_mm2":round(piece.area.area,6)}
                                for piece in fill.islands],
            "dropped_islands":[{"reason":reason,"area_mm2":round(piece.area,6),"bounds":piece.bounds}
                               for piece,reason in fill.dropped]}


def zone_summary(board, with_rings=False, *, with_details=False, zone_ids=None):
    selected = {name:zone for name,zone in board.design["zones"].items() if zone_ids is None or name in zone_ids}
    grouped = {name:{"area_mm2":0,"islands":0,"layer":zone["layer"],"net":zone["net"]}
               for name,zone in selected.items()}
    for row in fill_zones(board)[0]:
        if row.zone not in grouped:
            continue
        data = grouped[row.zone]
        data["area_mm2"] += row.area.area
        data["islands"] += 1
        if with_rings:
            data.setdefault("rings",[]).append({
                "outer":list(row.area.exterior.coords)[:-1],
                "holes":[list(ring.coords)[:-1] for ring in row.area.interiors],
            })
    if grouped and with_details:
        geo = geometry()
        all_areas = {name:geo.union_all([piece.area for piece in fill.islands])
                     for name,fill in board._zone_fills.items()}
        for name, zone in selected.items():
            grouped[name].update(fill_details(board,name,zone,all_areas[name],all_areas,geo))
    return grouped
