from dataclasses import dataclass
from math import isfinite
import re

from neuroboard.workspace import check_pair

from .geometry import MAX_COORD_MM
from .inspect import MEASUREMENT_MODES


VIEW_MODES = {"inspect": "Осмотр", **MEASUREMENT_MODES, "zoom": "Масштаб области"}
SNAP_MODES = {"none": "Свободно", "anchor": "Центр или конец", "edge": "К краю", "grid": "К сетке"}
UNITS = {"mm": (1, "мм"), "mil": (1000/25.4, "mil"), "inch": (1/25.4, "дюйм")}
SIZE_LIMIT = (120, 4096)
SCALE_LIMIT = (0.0001, 25_000)
LAYER_STYLE = {"visible", "opacity", "color", "inverted"}
VIEW_FIELDS = {"active_layer", "center_mm", "scale_px_mm", "fit_bounds_mm", "size_px", "mirror", "grid",
               "grid_mm", "units", "solo", "other_opacity", "compare", "snap", "mode"}


def default_view(project):
    layers = {layer.id: layer.initial_style() for layer in project.layers}
    if not any(style["visible"] and layer.bounds for layer, style in zip(project.layers, layers.values())):
        for style in layers.values():
            style["visible"] = True
    first = next((layer.id for layer in project.layers if layer.role == "copper" and layer.side == "top"),
                 project.layers[0].id)
    return {"active_layer": first, "order": list(layers), "layers": layers, "solo": False, "other_opacity": 1.0,
            "compare": None, "center_mm": None, "scale_px_mm": None, "fit_bounds_mm": None, "size_px": [1150, 820],
            "mirror": False, "grid": True, "grid_mm": 1.0, "units": "mm", "mode": "inspect", "snap": "anchor",
            "selection": {"at_mm": None, "area_mm": None, "objects": [], "note": ""}, "measurement": None,
            "revision": 0}


def number(value, lo, hi, name):
    if type(value) not in (int, float) or not lo <= value <= hi or not isfinite(value):
        raise ValueError(f"{name} должен быть числом от {lo:g} до {hi:g}.")
    return value


def integer(value, lo, hi, name):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError(f"{name} должен быть целым числом от {lo} до {hi}.")
    return value


def point(value):
    check_pair(value, "Координаты в миллиметрах", limit=MAX_COORD_MM)
    return list(value)


def bounds(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError("Область задаётся четырьмя координатами в миллиметрах.")
    a, b = point(value[:2]), point(value[2:])
    if a[0] > b[0] or a[1] > b[1]:
        raise ValueError("Область должна начинаться с нижнего левого угла.")
    return [*a, *b]


def boolean(value):
    if type(value) is not bool:
        raise ValueError("Укажите true или false.")
    return value


def choice(value, choices, name):
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"{name}. Допустимые значения {', '.join(choices)}.")
    return value


def object_refs(value, layers, *, limit=20):
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError(f"Выберите до {limit} объектов.")
    for ref in value:
        if not isinstance(ref, dict) or ref.keys() != {"layer_id", "object_id"}:
            raise ValueError("Объект задаётся через layer_id и object_id.")
        layer_id = choice(ref["layer_id"], layers, "Неизвестный слой")
        integer(ref["object_id"], 1, layers[layer_id]["objects"], "Номер объекта")
    return value


def check_selection(value, previous, layers):
    if not isinstance(value, dict) or value.keys() - previous.keys():
        raise ValueError("Контекст содержит at_mm, area_mm, objects и note.")
    current = {**previous, **value}
    if current["at_mm"] is not None:
        current["at_mm"] = point(current["at_mm"])
    if current["area_mm"] is not None:
        current["area_mm"] = bounds(current["area_mm"])
    if not isinstance(current["note"], str) or len(current["note"]) > 1000:
        raise ValueError("Заметка должна содержать до 1000 символов.")
    current["objects"] = object_refs(current["objects"], layers)
    return current


def view_changes(view, changes):
    if changes.keys() - VIEW_FIELDS:
        raise ValueError("В параметрах вида есть неизвестные поля.")
    result = {**changes}
    for key, value in changes.items():
        if key in ("mirror", "grid", "solo"):
            boolean(value)
        elif key in ("scale_px_mm", "center_mm", "fit_bounds_mm") and value is None:
            continue
        elif key == "center_mm":
            result[key] = point(value)
        elif key == "fit_bounds_mm":
            result[key] = bounds(value)
        elif key == "scale_px_mm":
            number(value, *SCALE_LIMIT, "Масштаб в пикселях на миллиметр")
        elif key == "grid_mm":
            number(value, 0.0001, 10000, "Шаг сетки")
        elif key == "other_opacity":
            number(value, 0, 1, "Непрозрачность фоновых слоёв")
        elif key in ("units", "mode", "snap", "active_layer"):
            choice(value, {"units": UNITS, "mode": VIEW_MODES, "snap": SNAP_MODES,
                           "active_layer": view["layers"]}[key], f"Неизвестное значение {key}")
        elif key == "size_px":
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                raise ValueError("Размер поля задаётся парой пиксельных размеров.")
            result[key] = [integer(item, *SIZE_LIMIT, "Размер поля") for item in value]
        elif key == "compare" and value is not None:
            if not isinstance(value, list) or len(value) != 2:
                raise ValueError("Для сравнения выберите два слоя.")
            a, b = (choice(key, view["layers"], "Неизвестный слой сравнения") for key in value)
            if a == b:
                raise ValueError("Для сравнения нужны два разных слоя.")
    if changes.get("mode") and changes["mode"] != view["mode"]:
        result["measurement"] = None
    return result


def layer_changes(view, changes=None, order=None):
    if changes is not None and not isinstance(changes, dict):
        raise ValueError("Настройки задаются по идентификаторам слоёв.")
    layers = dict(view["layers"])
    for key, patch in (changes or {}).items():
        choice(key, layers, "Неизвестный слой")
        if not isinstance(patch, dict) or patch.keys() - LAYER_STYLE:
            raise ValueError("Слой принимает visible, opacity, color и inverted.")
        for prop, value in patch.items():
            if prop in ("visible", "inverted"):
                boolean(value)
            elif prop == "opacity":
                number(value, 0, 1, "Непрозрачность слоя")
            elif not isinstance(value, str) or not re.fullmatch("#[a-fA-F0-9]{6}", value):
                raise ValueError("Цвет задаётся как #RRGGBB.")
        layers[key] = {**layers[key], **patch}
    if order is None:
        order = view["order"]
    elif (not isinstance(order, list) or len(order) != len(layers) or
          any(not isinstance(item, str) for item in order) or set(order) != layers.keys()):
        raise ValueError("Порядок должен содержать каждый слой ровно один раз, верхний первым.")
    return {"layers": layers, "order": order}


@dataclass(frozen=True, slots=True)
class Camera:
    width: int
    height: int
    center: tuple
    scale: float
    mirror: bool

    @classmethod
    def from_view(cls, view, project_bounds, width, height):
        x0, y0, x1, y1 = view["fit_bounds_mm"] or project_bounds or (-10, -10, 10, 10)
        center = view["center_mm"] or ((x0+x1)/2, (y0+y1)/2)
        scale = view["scale_px_mm"]
        if scale is None:
            horizontal = min(132, width*.6)
            vertical = min(90, height*.5)
            scale = min((width-horizontal) / max(0.1, x1-x0), (height-vertical) / max(0.1, y1-y0), SCALE_LIMIT[1])
        return cls(width, height, tuple(center), scale, view["mirror"])

    def screen(self, point):
        x, y = point
        return (self.width/2 + (x-self.center[0])*self.scale*(-1 if self.mirror else 1),
                self.height/2 - (y-self.center[1])*self.scale)

    def world(self, position):
        x, y = position
        return (self.center[0] + (x-self.width/2)/self.scale*(-1 if self.mirror else 1),
                self.center[1] - (y-self.height/2)/self.scale)

    def world_bounds(self):
        x0, y1 = self.world((0, 0))
        x1, y0 = self.world((self.width, self.height))
        return min(x0, x1), y0, max(x0, x1), y1


def display_value(value, units, *, area=False):
    factor, label = UNITS[units]
    if area:
        return f"{value * factor**2:.6g} {label}²"
    return f"{value * factor:.6g} {label}"


def measurement_label(result, units):
    if not result:
        return ""
    pending = f"Точек: {len(result['points_mm'])}"
    mode = result["mode"]
    if mode == "clearance":
        if "clearance_mm" not in result:
            return f"Объектов: {len(result['objects'])} / 2"
        gap = display_value(result["clearance_mm"], units)
        return f"Зазор {gap}" + (" в проекции" if result["across_layers"] else "")
    if mode == "angle":
        return f"Угол {result['angle_deg']:.4g}°" if "angle_deg" in result else pending
    if mode == "area":
        if "area_mm2" not in result:
            return pending
        area = display_value(result["area_mm2"], units, area=True)
        perimeter = display_value(result["perimeter_mm"], units)
        return f"Площадь {area}   Периметр {perimeter}"
    if mode == "path":
        return f"Длина {display_value(result['length_mm'], units)}" if "length_mm" in result else pending
    if "distance_mm" not in result:
        return pending
    length, dx, dy = (display_value(result[key], units) for key in ("distance_mm", "dx_mm", "dy_mm"))
    return f"{length}   ΔX {dx}   ΔY {dy}   {result['bearing_deg']:.4g}°"
