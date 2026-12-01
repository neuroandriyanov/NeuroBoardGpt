from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from math import dist

from LibGpt.pcb_library.geometry import axis_gap, edges

from .checks import EPS, Geometry, Spatial, separation
from .contours import contains


def project_on_segment(point, a, b):
    dx,dy = b[0]-a[0],b[1]-a[1]
    if not (dx or dy):
        return a
    t = max(0,min(1,((point[0]-a[0])*dx+(point[1]-a[1])*dy)/(dx*dx+dy*dy)))
    return a[0]+t*dx,a[1]+t*dy


def feature_edges(shape):
    return edges(shape.points) if shape.panel else [shape.points]


def closest_edge(shape, point):
    anchors = (project_on_segment(point,*segment) for segment in feature_edges(shape))
    near = min(anchors,key=lambda bound:dist(point,bound))
    distance = dist(point,near)
    if shape.panel and contains(shape.points,point):
        return 0,point
    if distance <= shape.radius+EPS:
        return 0,point
    t = shape.radius/distance
    return distance-shape.radius, (near[0]+t*(point[0]-near[0]),near[1]+t*(point[1]-near[1]))


def closest_pair(first, second, near):
    best = None
    for a,b in feature_edges(first):
        for c,d in feature_edges(second):
            points = [(a,project_on_segment(a,c,d)),(b,project_on_segment(b,c,d)),
                      (project_on_segment(c,a,b),c),(project_on_segment(d,a,b),d)]
            if near is not None:
                p = project_on_segment(near,a,b)
                q = project_on_segment(near,c,d)
                points.extend(((p,project_on_segment(p,c,d)),(project_on_segment(q,a,b),q)))
            for p,q in points:
                score = (round(dist(p,q),9),dist(near,((p[0]+q[0])/2,(p[1]+q[1])/2)) if near else 0)
                if best is None or score<best[0]:
                    best = (score,p,q)
    _,p,q = best
    distance = dist(p,q)
    dx,dy = (q[0]-p[0])/distance,(q[1]-p[1])/distance
    return ((p[0]+dx*first.radius,p[1]+dy*first.radius),
            (q[0]-dx*second.radius,q[1]-dy*second.radius))


@dataclass(eq=False)
class Feature:
    copper: object
    drill: tuple | None
    layers: set = field(default_factory=set)

    @property
    def kind(self):
        return self.copper.key[0]

    def info(self):
        shape = self.copper
        result = {"kind": self.kind,"id":list(shape.key),"name":shape.name,
                  "net":shape.net,"layers":sorted(self.layers)}
        if self.kind == "track":
            result.update(width_mm=round(2*shape.radius,6),segment=[list(p) for p in shape.points])
        elif self.kind != "zone":
            if shape.panel:
                result.update(width_mm=round(dist(*shape.points[:2]),6),height_mm=round(dist(*shape.points[1:3]),6))
            else:
                result["diameter_mm"] = round(2*shape.radius,6)
        if self.drill is not None:
            result.update(drill_mm=self.drill[0],drill_length_mm=self.drill[1])
        return result

    def center(self):
        points = self.copper.points
        return tuple(sum(p[i] for p in points)/len(points) for i in (0,1))


def measure(first, second, near=None):
    a,b = first.copper,second.copper
    gap = max(0,separation(a,b))
    result = {"gap_mm":round(gap,6),"common_layers":sorted(first.layers & second.layers)}
    if gap > EPS:
        result["edge_points"] = closest_pair(a,b,near)
    if first.kind in ("pad","via") and second.kind in ("pad","via"):
        result["pitch_mm"] = round(dist(first.center(),second.center()),6)
    return result


def outline_dimensions(outline):
    if not outline:
        return None
    xs,ys = zip(*outline)
    left,bottom,right,top = min(xs),min(ys),max(xs),max(ys)
    return {"bounds_mm":[left,bottom,right,top],"width_mm":round(right-left,6),"height_mm":round(top-bottom,6)}


def hole_measurement(shape, plated, outline_edges):
    a,b = shape.points
    center = tuple((x+y)/2 for x,y in zip(a,b))
    diameter = round(2*shape.radius,6)
    result = {"id":list(shape.key),"name":shape.name,"net":shape.net,"plated":plated,
              "center_mm":center,"axis_mm":shape.points}
    if a == b:
        result["diameter_mm"] = diameter
    else:
        result.update(width_mm=diameter,length_mm=round(dist(a,b)+diameter,6))
    if outline_edges:
        center_distance = min(dist(center,project_on_segment(center,*edge)) for edge in outline_edges)
        distance,edge = min((axis_gap(a,b,*edge),edge) for edge in outline_edges)
        gap = max(0,distance-shape.radius)
        result.update(edge_to_outline_mm=round(gap,6),center_to_outline_mm=round(center_distance,6))
        if gap > EPS:
            boundary = Geometry(("outline",),None,"Контур",edge)
            result["edge_points"] = closest_pair(shape,boundary,None)
    return result


class BoardProbe:
    priority = {"pad":0,"via":1,"track":2,"zone":3}

    def __init__(self, copper_by_layer, boxes, drills, airwires, outline=(), visible_drills=()):
        self.features = []
        self.index = Spatial(6)
        self.net_features = defaultdict(list)
        self.net_wires = defaultdict(list)
        self.boxes = boxes
        self.outline = outline
        self.dimensions = outline_dimensions(outline)
        self.outline_edges = edges(outline)
        self.hole_index = Spatial(6)
        self.holes = []
        self.hole_measurements = {}
        for key,name,net,axis,width,plated in visible_drills:
            hole = Geometry(key,net,name,axis,width/2)
            self.hole_index.add(len(self.holes),hole.bounds())
            self.holes.append((hole,plated))
        seen = {}
        for layer, shapes in copper_by_layer.items():
            for shape in shapes:
                key = (shape.key,shape.points,shape.radius)
                if key not in seen:
                    item = seen[key] = Feature(shape,drills.get(shape.key))
                    self.index.add(len(self.features),shape.bounds())
                    self.features.append(item)
                    if shape.net is not None:
                        self.net_features[shape.net].append(item)
                seen[key].layers.add(layer)
        for wire in airwires:
            self.net_wires[wire["net"]].append(wire)

    def hole_at(self, point):
        hits = []
        for index in self.hole_index.close((*point,*point),0):
            hole,_ = self.holes[index]
            distance = dist(point,project_on_segment(point,*hole.points))
            if distance <= hole.radius+EPS:
                hits.append((distance,hole.radius,index))
        if not hits:
            return None
        _,_,index = min(hits)
        if index not in self.hole_measurements:
            self.hole_measurements[index] = hole_measurement(*self.holes[index],self.outline_edges)
        return self.hole_measurements[index]

    def nearby(self, point, tolerance, mode):
        hits = []
        bounds = (*point,*point)
        for index in self.index.close(bounds,tolerance):
            feature = self.features[index]
            if mode == "measure" and feature.kind == "zone":
                continue
            distance,corner = closest_edge(feature.copper,point)
            if distance <= tolerance:
                hits.append((distance,feature,corner))
        return sorted(hits,key=lambda row:(row[0]>EPS,round(row[0],6),self.priority[row[1].kind],
                                           dist(row[1].center(),point)))

    def pick(self, point, tolerance, mode):
        hits = self.nearby(point,tolerance,mode)
        return hits[0][1] if hits else None

    def subject(self, point, tolerance, anchor=None):
        hits = self.nearby(point,tolerance,"measure")
        if not hits:
            return None, None
        best = hits[0][1]
        if anchor is not None:
            return (best,None) if anchor is best else (anchor,best)
        if hits[0][0] <= EPS:
            return best,None
        for (first,a,p),(second,b,q) in combinations(hits[:8],2):
            if a.copper.key == b.copper.key:
                continue
            dot = sum((p[i]-point[i])*(q[i]-point[i]) for i in (0,1))
            if dot <= -.2*first*second:
                return a,b
        return best,None

    def references(self, net):
        return sorted({feature.copper.key[1] for feature in self.net_features[net] if feature.kind=="pad"})
