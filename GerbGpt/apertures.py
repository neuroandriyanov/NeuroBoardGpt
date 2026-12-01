import ast
from dataclasses import dataclass
from functools import cache, lru_cache
from operator import add, mul, sub, truediv
import re

from .geometry import Attributes, disk, geometry, numeric, polygon, polygon_rings, rect, resolution


NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
OPERATORS = {ast.Add: add, ast.Sub: sub, ast.Mult: mul, ast.Div: truediv}
TOKEN = re.compile(r"\$\d+|(?:\d+(?:\.\d*)?|\.\d+)|[xX+\-()/]")


@cache
def affinity():
    geometry()
    from shapely import affinity as operations
    return operations


def expression(value, variables):
    source = "".join(value.split())
    tokens = TOKEN.findall(source)
    if len(source) > 300 or "".join(tokens) != source:
        raise ValueError("Недопустимое выражение макроапертуры.")
    translated = [f"v{int(t[1:])}" if t.startswith("$") else "*" if t in "xX" else
                  repr(float(t)) if t[0].isdigit() or t.startswith(".") else t for t in tokens]

    def evaluate(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.Name):
            return variables.get(int(node.id[1:]), 0)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            return (-1 if isinstance(node.op, ast.USub) else 1) * evaluate(node.operand)
        if isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
            return OPERATORS[type(node.op)](evaluate(node.left), evaluate(node.right))
        raise ValueError("Недопустимая операция макроапертуры.")

    try:
        return numeric(str(evaluate(ast.parse(" ".join(translated), mode="eval").body)))
    except (SyntaxError, ArithmeticError) as exc:
        raise ValueError("Некорректная арифметика макроапертуры.") from exc


def macro_primitive(code, values):
    geo = geometry()
    if code == 1:
        exposure, diameter, x, y, *rotation = values
        shape = disk(x, y, diameter)
        angle = rotation[0] if rotation else 0
    elif code in (2, 20):
        exposure, width, x, y, end_x, end_y, angle = values
        shape = geo.LineString([(x, y), (end_x, end_y)]).buffer(width/2, cap_style="flat")
    elif code in (21, 22):
        exposure, width, height, x, y, angle = values
        if code == 22:
            x, y = x + width/2, y + height/2
        shape = rect(x, y, width, height)
    elif code == 4:
        exposure, n, *coords, angle = values
        if n != int(n) or not 3 <= n <= 5000 or len(coords) != (int(n) + 1)*2:
            raise ValueError("Некорректный контур макроапертуры.")
        shape = geo.Polygon(list(zip(coords[::2], coords[1::2])))
    elif code == 5:
        exposure, n, x, y, diameter, angle = values
        shape = polygon(x, y, diameter, int(n))
    elif code == 6:
        x, y, diameter, width, gap, n, cross_width, cross_length, angle = values
        if not 0 <= n <= 500 or width < 0 or gap < 0:
            raise ValueError("Некорректная апертура мишени.")
        rings = []
        for _ in range(int(n)):
            if diameter <= 0:
                break
            rings.append(disk(x, y, diameter).difference(disk(x, y, diameter - 2*width)))
            diameter -= 2*(width + gap)
        shape = geo.union_all([*rings, rect(x, y, cross_width, cross_length),
                               rect(x, y, cross_length, cross_width)])
        exposure = 1
    elif code == 7:
        x, y, outer, inner, gap, angle = values
        bars = rect(x, y, outer, gap).union(rect(x, y, gap, outer))
        shape = disk(x, y, outer).difference(disk(x, y, inner)).difference(bars)
        exposure = 1
    else:
        raise ValueError(f"Неизвестный примитив макроапертуры {code}.")
    if not shape.is_valid:
        shape = geo.make_valid(shape)
    if exposure not in (0, 1):
        raise ValueError("Экспозиция макроапертуры должна быть 0 или 1.")
    return exposure == 1, affinity().rotate(shape, angle, origin=(0, 0)) if angle else shape


def macro_geometry(body, parameters):
    if len(body) > 4000:
        raise ValueError("Слишком много команд в макроапертуре.")
    variables = dict(enumerate(parameters, 1))
    shape = geometry().Polygon()
    for command in body:
        if command.startswith("0"):
            continue
        if command.startswith("$"):
            target, value = command[1:].split("=", 1)
            variables[int(target)] = expression(value, variables)
        else:
            code, *raw = command.split(",")
            exposure, primitive = macro_primitive(int(code), [expression(v, variables) for v in raw])
            shape = shape.union(primitive) if exposure else shape.difference(primitive)
    return shape


@dataclass(frozen=True, slots=True, eq=False)
class Aperture:
    code: str
    template: str
    parameters: tuple[float, ...]
    unit_factor: float
    attributes: Attributes
    macro: tuple[str, ...] = ()

    @property
    def solid_circle(self):
        return not self.macro and self.template == "C" and len(self.parameters) == 1

    @property
    def diameter(self):
        return self.parameters[0] * self.unit_factor if self.solid_circle else None


@lru_cache(maxsize=256)
def aperture_shape(aperture):
    geo = geometry()
    p, template = aperture.parameters, aperture.template
    if aperture.macro:
        shape = macro_geometry(aperture.macro, p)
    else:
        if template == "C":
            width, *hole = p
            shape = disk(0, 0, width)
        elif template == "P":
            width, n, *rest = p
            angle, *hole = rest or [0]
            shape = affinity().rotate(polygon(0, 0, width, int(n)), angle, origin=(0, 0))
        else:
            width, height, *hole = p
            if template == "R":
                shape = rect(0, 0, width, height)
            elif width == height:
                shape = disk(0, 0, width)
            else:
                x, y = max(0, (width-height)/2), max(0, (height-width)/2)
                radius = min(width, height)/2
                shape = geo.LineString([(-x, -y), (x, y)]).buffer(radius, quad_segs=resolution(radius))
        if len(hole) > 2:
            raise ValueError("Некорректное отверстие в апертуре.")
        if hole and hole[0] > 0:
            cut = disk(0, 0, hole[0]) if len(hole) == 1 else rect(0, 0, *hole)
            shape = shape.difference(cut)
    if aperture.unit_factor != 1:
        shape = affinity().scale(shape, aperture.unit_factor, aperture.unit_factor, origin=(0, 0))
    return shape


@lru_cache(maxsize=256)
def stamp(aperture, scale, mirror, angle):
    shape = aperture_shape(aperture)
    shape = affinity().scale(shape, -scale if "X" in mirror else scale,
                             -scale if "Y" in mirror else scale, origin=(0, 0))
    if angle:
        shape = affinity().rotate(shape, angle, origin=(0, 0))
    return polygon_rings(shape)


def draw_aperture(aperture, path, scale, mirror, angle):
    shape = geometry().union_all([geometry().Polygon(rings[0], rings[1:])
                                  for rings in stamp(aperture, scale, mirror, angle)])
    if shape.is_empty or shape.geom_type != "Polygon" or shape.interiors or not shape.equals(shape.convex_hull):
        raise ValueError("Для штриха нужна круглая или выпуклая апертура без отверстий.")
    return polygon_rings(geometry().union_all([
        affinity().translate(shape, *a).union(affinity().translate(shape, *b)).convex_hull
        for a, b in zip(path, path[1:])]))
