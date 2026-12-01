from dataclasses import dataclass
from functools import lru_cache
from math import acos, atan2, ceil, cos, dist, hypot, isfinite, pi, radians, sin, sqrt, tau

from PcbGpt.pcb_board.geometry_runtime import geometry


Point = tuple[float, float]
Bounds = tuple[float, float, float, float]
Ring = tuple[Point, ...]
PolygonRings = tuple[Ring, ...]
Attributes = tuple[tuple[str, tuple[str, ...]], ...]
ARC_ERROR_MM = 0.0005
MAX_COORD_MM = 1_000_000
MAX_OBJECTS = 250_000


def numeric(raw):
    value = float(raw)
    if not isfinite(value) or abs(value) > MAX_COORD_MM:
        raise ValueError(f"Число вне диапазона: {raw[:30]}")
    return value


def extent(points, margin=0):
    xs, ys = zip(*points)
    return min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin


def combine_bounds(boxes):
    boxes = [bounds for bounds in boxes if bounds is not None]
    if not boxes:
        return None
    left, lower, right, upper = zip(*boxes)
    return min(left), min(lower), max(right), max(upper)


def intersects(a, b):
    return a[0] <= b[2] and a[2] >= b[0] and a[1] <= b[3] and a[3] >= b[1]


def polygon_rings(shape):
    if shape.is_empty:
        return ()
    if shape.geom_type == "Polygon":
        return ((tuple(shape.exterior.coords), *(tuple(ring.coords) for ring in shape.interiors)),)
    return tuple(rings for part in getattr(shape, "geoms", ()) for rings in polygon_rings(part))


def contour_rings(points):
    geo = geometry()
    shape = geo.Polygon(points)
    # Linework preserves the parity of the two coincident edges of a Gerber cut-in.
    return polygon_rings(shape if shape.is_valid else geo.make_valid(shape))


def resolution(radius, error=ARC_ERROR_MM):
    if radius <= error:
        return 8
    return max(8, min(512, ceil(pi / (4 * acos(1 - error / radius)))))


def disk(x, y, diameter):
    radius = diameter / 2
    return geometry().Point(x, y).buffer(radius, quad_segs=resolution(radius))


def rect(x, y, width, height):
    return geometry().box(x - width/2, y - height/2, x + width/2, y + height/2)


def polygon(x, y, diameter, count):
    if not 3 <= count <= 1000:
        raise ValueError("Многоугольная апертура должна иметь от 3 до 1000 вершин.")
    return geometry().Polygon([(x + diameter/2*cos(tau*i/count), y + diameter/2*sin(tau*i/count))
                               for i in range(count)])


def arc_sweep(start, end, center, clockwise):
    a = atan2(start[1] - center[1], start[0] - center[0])
    b = atan2(end[1] - center[1], end[0] - center[0])
    sweep = tau if start == end else ((a-b) if clockwise else (b-a)) % tau
    return a, -sweep if clockwise else sweep


def arc_points(start, end, center, clockwise):
    radius, end_radius = dist(start, center), dist(end, center)
    if not radius or not end_radius:
        raise ValueError("Нулевой радиус дуги.")
    angle, sweep = arc_sweep(start, end, center, clockwise)
    n = max(1, ceil(abs(sweep) / tau * resolution(max(radius, end_radius)) * 4))
    fractions = {i / n for i in range(1, n)}
    for cardinal in (0, pi/2, pi, 3*pi/2):
        offset = (angle - cardinal if clockwise else cardinal - angle) % tau
        if 0 < offset < abs(sweep):
            fractions.add(offset / abs(sweep))
    return (start, *((center[0] + (radius + (end_radius-radius)*t) * cos(angle+sweep*t),
                      center[1] + (radius + (end_radius-radius)*t) * sin(angle+sweep*t))
                     for t in sorted(fractions)), end)


def arc_center(start, end, radius, clockwise):
    dx, dy = end[0] - start[0], end[1] - start[1]
    chord = hypot(dx, dy)
    if not chord or chord/2 > abs(radius) + ARC_ERROR_MM:
        raise ValueError("Дуга сверловки: радиус не соответствует её концам.")
    h = sqrt(max(0, radius**2 - (chord/2)**2)) / chord
    if clockwise == (radius > 0):
        h = -h
    return start[0] + dx/2 - dy*h, start[1] + dy/2 + dx*h


@dataclass(frozen=True, slots=True, eq=False)
class Feature:
    kind: str
    path: tuple[Point, ...]
    width: float
    bounds: Bounds
    dark: bool
    code: str
    polygons: tuple[PolygonRings, ...] = ()
    attributes: Attributes = ()


def feature(kind, path, width, dark, code, polygons=(), attributes=()):
    bounds = (combine_bounds(extent(part[0]) for part in polygons) if polygons
              else extent(path, width/2))
    return Feature(kind, path, width, bounds, dark, code, polygons, attributes)


def matrix(origin=(0, 0), scale=1, mirror="N", angle=0):
    x = -scale if "X" in mirror else scale
    y = -scale if "Y" in mirror else scale
    c, s = cos(radians(angle)), sin(radians(angle))
    return x*c, -y*s, x*s, y*c, *origin


def apply_matrix(point, transform):
    a, b, c, d, x, y = transform
    return a*point[0] + b*point[1] + x, c*point[0] + d*point[1] + y


def transform_rings(polygons, transform):
    return tuple(tuple(tuple(apply_matrix(point, transform) for point in ring) for ring in part)
                 for part in polygons)


def transform_feature(item, transform, invert=False):
    width = item.width * hypot(transform[0], transform[2])
    path = tuple(apply_matrix(q, transform) for q in item.path)
    return feature(item.kind, path, width, item.dark != invert, item.code,
                   transform_rings(item.polygons, transform), item.attributes)


@lru_cache(maxsize=128)
def feature_shape(item):
    geo = geometry()
    if item.polygons:
        return geo.union_all([geo.Polygon(part[0], part[1:]) for part in item.polygons])
    if len(item.path) == 1:
        return disk(*item.path[0], item.width) if item.width else geo.Point(item.path[0])
    line = geo.LineString(item.path)
    return line.buffer(item.width/2, quad_segs=resolution(item.width/2)) if item.width else line


def path_length(path):
    return sum(dist(a, b) for a, b in zip(path, path[1:]))
