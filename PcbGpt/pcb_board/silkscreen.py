from collections import defaultdict

from LibGpt.pcb_library.stroke_font import lettering

from .checks import Geometry, Spatial, drill_data, mask_data
from .geometry_runtime import geometry
from .model import silk_text_size, transform
from .zones import clearance_buffer, shape_axis


MARGIN = .002


def paths_to_shapes(paths, place, minimum, ref):
    for index,path in enumerate(paths):
        points = tuple(transform(place,*p) for p in path["points"])
        following = points[1:]+points[:1] if path["closed"] else points[1:]
        radius = max(path["width_mm"],minimum)/2
        for a,b in zip(points,following):
            yield Geometry(("silk",ref,index),None,"",(a,b),radius)


def physical(shape, geo):
    if shape.panel:
        return geo.Polygon(shape.points)
    return clearance_buffer(shape_axis(shape.points,geo),shape.radius)


def drawable_parts(item):
    if item.is_empty:
        return
    if item.geom_type == "LineString":
        yield item
    elif hasattr(item,"geoms"):
        for part in item.geoms:
            yield from drawable_parts(part)


def glyph(text, side, angle, height, width, align="center", mirror_x=False):
    reflected = (side == "bottom") != mirror_x
    place = {"x":0,"y":0,"rotation":angle,"side":"bottom" if reflected else "top"}
    paths = [tuple(transform(place,*p) for p in entry["points"])
             for entry in lettering(text,0,0,height,width,0,align)]
    xs,ys = zip(*(p for path in paths for p in path))
    left,right,low,high = min(xs),max(xs),min(ys),max(ys)
    cx,cy = (left+right)/2,(low+high)/2
    centered = [tuple((x-cx,y-cy) for x,y in path) for path in paths]
    return centered,(cx,cy),((right-left+width)/2,(high-low+width)/2)


class SideLayout:
    def __init__(self, geo, board_area, apertures, bodies, settings):
        self.geo = geo
        self.fab = settings
        self.area = board_area
        self.apertures = geo.union_all(apertures)
        self.bodies = dict(bodies)
        self.body_refs = list(self.bodies)
        self.body_tree = geo.STRtree(list(self.bodies.values()))
        self.prints = []
        self.label_index = Spatial(6)
        self.ink = []
        self.ink_bounds = {}
        self.usable_area = clearance_buffer(self.area,-settings["min_silk_to_edge_mm"]-MARGIN)
        geo.prepare(self.usable_area)

    def add_graphics(self, graphics):
        for shape in graphics:
            radius = shape.radius
            if radius not in self.ink_bounds:
                pad_clearance = self.fab["min_silk_to_pad_mm"]+radius+MARGIN
                board_clearance = self.fab["min_silk_to_edge_mm"]+radius+MARGIN
                allowed = clearance_buffer(self.area,-board_clearance).difference(
                    clearance_buffer(self.apertures,pad_clearance))
                self.geo.prepare(allowed)
                self.ink_bounds[radius] = allowed
            allowed = self.ink_bounds[radius]
            a,b = shape.points
            if a == b:
                if allowed.covers(self.geo.Point(a)):
                    self.ink.append(shape)
                continue
            line = self.geo.LineString(shape.points)
            if allowed.covers(line):
                self.ink.append(shape)
                continue
            for part in drawable_parts(line.intersection(allowed)):
                if part.length >= 2*shape.radius:
                    line = tuple((float(x),float(y)) for x,y in part.coords)
                    for a,b in zip(line,line[1:]):
                        self.ink.append(Geometry(shape.key,None,"",(a,b),radius))
        gap = self.fab["min_silk_spacing_mm"]+MARGIN
        obstacles = [clearance_buffer(physical(shape,self.geo),gap) for shape in self.ink]
        self.art_tree = self.geo.STRtree(obstacles)
        self.mask_clearance = clearance_buffer(self.apertures,self.fab["min_silk_to_pad_mm"]+MARGIN)
        self.geo.prepare(self.mask_clearance)

    def available(self, area, own_body=None):
        if (not self.usable_area.covers(area) or self.mask_clearance.intersects(area) or
                len(self.art_tree.query(area,predicate="intersects"))):
            return False
        if any(self.body_refs[i] != own_body for i in self.body_tree.query(area,predicate="intersects")):
            return False
        gap = self.fab["min_silk_spacing_mm"]+MARGIN
        return all(area.distance(self.prints[i]) >= gap for i in self.label_index.close(area.bounds,gap))

    def reserve(self, area):
        self.label_index.add(len(self.prints),area.bounds)
        self.prints.append(area)

    def add_label(self, ref, text, kind, at, width, template, allow_own_body=False):
        x,y = at
        paths,_,(hw,hh) = template
        box = self.geo.box(x-hw,y-hh,x+hw,y+hh)
        if not self.available(box,ref if allow_own_body else None):
            return False
        self.reserve(box)
        for stroke in paths:
            points = [(x+px,y+py) for px,py in stroke]
            for a,b in zip(points,points[1:]):
                self.ink.append(Geometry(("text",ref,kind),None,text,(a,b),width/2,text_anchor_x=x))
        return True

    def add_marking(self, key, row):
        width = row["width_mm"]
        if row["kind"] == "text":
            template = glyph(row["text"],row["side"],row["angle_deg"],row["height_mm"],width)
            return self.add_label(key,row["text"],"board",row["at"],width,template)
        points = tuple(row["points"])
        following = points[1:]+points[:1] if row["closed"] else points[1:]
        strokes = [Geometry(("silk",key,"board"),None,"",(a,b),width/2) for a,b in zip(points,following)]
        area = self.geo.union_all([physical(stroke,self.geo) for stroke in strokes])
        if not self.available(area):
            return False
        self.reserve(area)
        self.ink.extend(strokes)
        return True


def nearby_reference(bounds, size, gap):
    left,low,right,high = bounds
    cx,cy = (left+right)/2,(low+high)/2
    half_w,half_h = size
    return ((cx,high+gap+half_h),(right+gap+half_w,cy),(cx,low-gap-half_h),(left-gap-half_w,cy),
            (right+gap+half_w,high+half_h/2),(left-gap-half_w,high+half_h/2),
            (right+gap+half_w,low-half_h/2),(left-gap-half_w,low-half_h/2),
            (cx-half_w,high+gap+half_h),(cx+half_w,high+gap+half_h),
            (right+gap+half_w,cy-half_h),(right+gap+half_w,cy+half_h))


def source_label(layout, ref, row, marker, place, config):
    text = row["text"]
    height,width = silk_text_size(layout.fab,config,row)
    side = place["side"]
    original_angle = place["rotation"]+row.get("angle_deg",0)*(-1 if side=="bottom" else 1)
    angle = config.get("angle_deg",original_angle % 360)
    mirror = config.get("mirror_x",False)
    template = glyph(text,side,angle,height,width,row.get("align","center"),mirror)
    x,y = transform(place,row["x"],row["y"])
    x,y = x+template[1][0],y+template[1][1]
    if "at" in config:
        x,y = config["at"]
        offsets = [(0,0)]
    elif marker is not None:
        # Move a pin legend away from its pad without sliding it along the pin row.
        dx,dy = row["x"]-marker["x"],row["y"]-marker["y"]
        direction = (0,1 if dy>=0 else -1) if abs(dy)>=abs(dx) else (1 if dx>=0 else -1,0)
        fx,fy = transform({**place,"x":0,"y":0},*direction)
        offsets = [(fx*delta,fy*delta) for delta in (0,.5,1,1.5,2.2,3,4)]
    else:
        offsets = [(0,0),*((dx*r,dy*r) for r in (1.2,2.4,3.6,4.8)
                           for dx,dy in ((0,1),(0,-1),(1,0),(-1,0),(1,1),(-1,1),(1,-1),(-1,-1)))]
    for dx,dy in offsets:
        at = (x+dx,y+dy)
        if layout.add_label(ref,text,"footprint",at,width,template,allow_own_body=True):
            return label_info(at,side,angle,height,width,config)
    return None


def label_info(at,side,angle,height,width,config):
    return {"side":side, "at":tuple(round(v,6) for v in at), "angle_deg":angle,
            "height_mm":height, "width_mm":width, "scale":config.get("scale",1),
            "mirror_x":config.get("mirror_x",False), "manual":bool(config), "fixed":"at" in config}


def layout_silkscreen(board):
    ready = getattr(board,"_silkscreen_result",None)
    if ready is not None:
        return ready
    design = board.design
    result = {"artwork":{"top":[],"bottom":[]},"references":{},"labels":{},"markings":{},
              "omitted_text":[],"issues":[]}
    placements = design["placements"]
    markings = design["silk_markings"]
    if not placements and not markings:
        return result
    from .view import footprint_bounds

    geo = geometry()
    fab = design["fabrication"]
    width = fab["min_silk_line_width_mm"]
    board_area = geo.Polygon(design["outline"],list(board.cutouts.values()))
    holes = [physical(Geometry((),None,"",axis,diameter/2),geo)
             for _,_,_,axis,diameter,_ in drill_data(board)]
    masks = mask_data(board)
    bodies, source_art, source_text = defaultdict(list),defaultdict(list),[]
    for ref,place in placements.items():
        card = board.cards[ref]
        side = place["side"]
        a,b,c,d = footprint_bounds(card)
        corners = [transform(place,x,y) for x,y in ((a,b),(c,b),(c,d),(a,d))]
        bodies[side].append((ref,geo.Polygon(corners)))
        paths = card["footprint"]["silkscreen"]
        authored = card.get("design",{}).get("footprint")
        if authored is not None:
            paths = paths[:len(authored.get("silkscreen",[]))]
            source_text += [(f"{ref}:{index}",ref,row)
                            for index,row in enumerate(authored.get("silkscreen_text",[]),1)]
        source_art[side].extend(paths_to_shapes(paths,place,width,ref))
    sides = {}
    for side in result["artwork"]:
        apertures = [*holes,*(physical(shape,geo) for shape in masks[side])]
        layout = sides[side] = SideLayout(geo,board_area,apertures,bodies[side],fab)
        layout.add_graphics(source_art[side])
        result["artwork"][side] = layout.ink

    manual = design["silk_references"]
    label_overrides = design["silk_labels"]
    order = sorted(placements,key=lambda ref:(ref.rstrip("0123456789"),
                                              int(ref[len(ref.rstrip("0123456789")):] or 0)))
    fixed_text,pin_text,package_text = [],[],[]
    for key,ref,row in source_text:
        marker = next((pad for pad in board.cards[ref]["footprint"]["pads"] if pad["number"]==row["text"]),None)
        if key in label_overrides:
            fixed_text.append((key,ref,row,marker))
        else:
            (pin_text if marker is not None else package_text).append((key,ref,row,marker))

    def place_reference(ref):
        side = placements[ref]["side"]
        layout = sides[side]
        config = manual.get(ref,{})
        sh,sw = silk_text_size(fab,config)
        default_angles = (0,) if "at" in config else (0,90)
        angles = (config["angle_deg"],) if "angle_deg" in config else default_angles
        styles = {angle:glyph(ref,side,angle,sh,sw,mirror_x=config.get("mirror_x",False)) for angle in angles}
        if "at" in config:
            candidates = [(config["at"],angles[0])]
        else:
            bounds = layout.bodies[ref].bounds
            candidates = ((at,angle) for gap in (.45,1,1.8,3,4.5,6.5,9,12,16,22) for angle,template in styles.items()
                          for at in nearby_reference(bounds,template[2],gap))
        for at,angle in candidates:
            if layout.add_label(ref,ref,"reference",at,sw,styles[angle]):
                result["references"][ref] = label_info(at,side,angle,sh,sw,config)
                break
        else:
            result["issues"].append({"code":"silk_reference","level":"error","objects":[ref],
                                     "layer":f"silk_{side}","message":f"{ref}: нет безопасного места для обозначения."})

    def place_source(key, ref, row, marker):
        place = placements[ref]
        side = place["side"]
        config = label_overrides.get(key,{})
        if not config.get("visible",True):
            result["labels"][key] = {"ref":ref,"side":side,"text":row["text"],"placed":False,"visible":False}
            return
        info = source_label(sides[side],ref,row,marker,place,config)
        result["labels"][key] = {"ref":ref,"side":side,"text":row["text"],"placed":info is not None, **(info or {})}
        if info is None:
            result["omitted_text"].append({"id":key,"ref":ref,"side":side,"text":row["text"]})
            if key in label_overrides:
                result["issues"].append({"code":"silk_label","level":"error","objects":[key],"layer":f"silk_{side}",
                                         "message":f"{key}: надпись {row['text']} не помещается."})

    for ref in order:
        if ref in manual:
            place_reference(ref)
    for row in fixed_text:
        place_source(*row)
    for key,row in markings.items():
        side = row["side"]
        placed = sides[side].add_marking(key,row)
        result["markings"][key] = {**row,"placed":placed}
        if not placed:
            result["issues"].append({"code":"silk_marking","level":"error","objects":[key],
                                     "layer":f"silk_{side}",
                                     "message":f"{key}: маркировка не помещается с заданными зазорами."})
    for row in pin_text:
        place_source(*row)
    for ref in order:
        if ref not in manual:
            place_reference(ref)
    for row in package_text:
        place_source(*row)
    for side in sides:
        count = sum(row["side"]==side for row in result["omitted_text"])
        if count:
            result["issues"].append({"code":"silk_footprint_text","level":"warning","objects":[],
                                     "layer":f"silk_{side}",
                                     "message":f"Шелкография: {count} надписей из библиотечных корпусов не помещаются при заданных минимумах."})
    board._silkscreen_result = result
    return result
