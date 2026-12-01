from math import asin, atan2, ceil, cos, hypot, pi, sin, sqrt, tau

from LibGpt.pcb_library.geometry import LibraryError, axis_gap, edges
from SchemGpt.pcb_schematic.model import items, mapping


TOLERANCE_MM = .01


def subdivisions(radius, sweep):
    step = min(pi/24, 4*asin(sqrt(min(1,TOLERANCE_MM/(2*radius)))))
    return max(1, ceil(abs(sweep)/step))


def arc_points(a, middle, b):
    x, y = middle[0]-a[0], middle[1]-a[1]
    u, v = b[0]-a[0], b[1]-a[1]
    determinant = 2*(x*v-y*u)
    if abs(determinant) < 1e-9:
        raise LibraryError("Для дуги нужны три различные точки вне одной прямой.")
    m, n = x*x+y*y, u*u+v*v
    cx, cy = a[0]+(m*v-n*y)/determinant, a[1]+(x*n-u*m)/determinant
    angle = [atan2(q[1]-cy, q[0]-cx) for q in (a,middle,b)]
    sweep = (angle[2]-angle[0]) % tau
    through = (angle[1]-angle[0]) % tau
    if through > sweep:
        sweep -= tau
        through -= tau
    radius = hypot(a[0]-cx, a[1]-cy)
    parts = [(angle[0],through,middle),(angle[1],sweep-through,b)]
    steps = [subdivisions(radius,turn) for _,turn,_ in parts]
    if sum(steps) > 1000:
        raise LibraryError("Дуга слишком велика для предельного размера платы.")
    points = []
    for (start,turn,end), count in zip(parts,steps):
        points.extend((cx+radius*cos(start+turn*i/count),cy+radius*sin(start+turn*i/count))
                      for i in range(1,count))
        points.append(end)
    return points


def profile(value):
    from .model import metric, polygon, xy
    if isinstance(value, list):
        return polygon(value), None
    spec = mapping(value,"Форма контура")
    kind = spec.get("type")
    if kind == "circle":
        center = xy(spec.get("center"))
        radius = metric(spec.get("radius_mm"), "Радиус контура", .1)
        count = ceil(subdivisions(radius,tau)/4)*4
        points = [[center[0]+radius*cos(i*tau/count),center[1]+radius*sin(i*tau/count)] for i in range(count)]
        return polygon(points), {"type":kind,"center":center,"radius_mm":radius}
    if kind != "path":
        raise LibraryError("Контур задаётся точками, окружностью circle или путём path.")
    start = xy(spec.get("start"))
    points, segments = [start], []
    for step in items(spec.get("segments"),"Участки контура",1000):
        step = mapping(step,"Участок контура")
        end = xy(step.get("to"))
        if "via" in step:
            via = xy(step["via"])
            points.extend(arc_points(points[-1],via,end))
            segments.append({"via":via,"to":end})
        else:
            points.append(end)
            segments.append({"to":end})
        if len(points)>1000:
            raise LibraryError("Контур ограничен 1000 точками после разбиения дуг.")
    return polygon([list(p) for p in points]), {"type":kind,"start":start,"segments":segments}


def contains(poly, point):
    x, y = point
    return sum((a[1] > y) != (b[1] > y) and x < (b[0]-a[0])*(y-a[1])/(b[1]-a[1])+a[0]
               for a,b in edges(poly)) % 2 == 1


def intersects(first, second):
    return any(axis_gap(*a,*b)<1e-8 for a in edges(first) for b in edges(second))


def validate_cutouts(outline, cutouts):
    done = {}
    for key, ring in cutouts.items():
        if not contains(outline, ring[0]) or intersects(outline, ring):
            raise LibraryError(f"Вырез {key} должен целиком лежать внутри платы.")
        for other, shape in done.items():
            if contains(ring,shape[0]) or contains(shape,ring[0]) or intersects(ring,shape):
                raise LibraryError(f"Вырезы {key} и {other} пересекаются.")
        done[key] = ring
