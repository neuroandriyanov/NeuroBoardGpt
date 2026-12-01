from itertools import combinations
from math import atan2, cos, degrees, hypot, isfinite, radians, sin
import re

from .fabrication import POSITIVE_PROFILE_FIELDS, PROFILE_FIELDS, REQUIRED_PROFILE_FIELDS
from .stroke_font import lettering
from .taxonomy import CATEGORIES, TYPE_LABELS, reference_prefix


class LibraryError(ValueError):
    pass


ASSET_FORMATS = {
    "pspice": {".lib", ".mod", ".cir", ".sub", ".sp", ".sps", ".inc", ".txt"},
    "model_3d": {".step", ".stp", ".stl", ".obj"},
    "mesh_3d": {".stl", ".obj"},
}
MAX_ASSET_BYTES = 32 * 1024 * 1024
MOUNT_TYPES = {"smd": "SMD", "tht": "THT", "mixed": "SMD + THT"}


def mount_type_for_kinds(kinds):
    kinds = set(kinds)
    return "mixed" if len(kinds) > 1 else next(iter(kinds))


def object_value(value, label):
    if not isinstance(value, dict):
        raise LibraryError(f"{label}: ожидается объект.")
    return value


def list_value(value, label, limit=500):
    if not isinstance(value, list) or len(value) > limit:
        raise LibraryError(f"{label}: ожидается список до {limit} записей.")
    return value


def string(value, label, limit=160):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise LibraryError(f"{label}: ожидается непустая строка до {limit} символов.")
    return value.strip()


def number(value, label, lower=-10000, upper=10000):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not lower <= value <= upper or not isfinite(value):
        raise LibraryError(f"{label}: ожидается число от {lower} до {upper}.")
    return float(value)


def parameters(values):
    values = object_value(values, "Параметры производства")
    missing = [f"{key} ({PROFILE_FIELDS[key]})" for key in REQUIRED_PROFILE_FIELDS if key not in values]
    if missing:
        raise LibraryError("Укажите параметры в мм: " + ", ".join(missing))
    return {key: number(values[key], key, 0.001 if key in POSITIVE_PROFILE_FIELDS else 0, 100)
            for key in PROFILE_FIELDS if key in values}


def coordinates(value):
    return number(value.get("x"), "x"), number(value.get("y"), "y")


def path_points(value):
    points = list_value(value, "points", 1000)
    if len(points) < 2:
        raise LibraryError("Графический контур должен содержать минимум две точки.")
    result = []
    for point in points:
        if not isinstance(point, list) or len(point) != 2:
            raise LibraryError("Точка должна иметь вид [x, y].")
        result.append([number(point[0], "x"), number(point[1], "y")])
    return result


def graphics(items, label):
    result = []
    for item in list_value(items, label):
        item = object_value(item, label)
        result.append({"points": path_points(item.get("points")), "closed": bool(item.get("closed", False))})
    return result


def symbol_section(section, label, allow_shared=False):
    pins = []
    for pin in list_value(section.get("pins"), f"{label}, выводы"):
        pin = object_value(pin, "Вывод УГО")
        x, y = coordinates(pin)
        angle = number(pin.get("angle_deg", 0), "angle_deg", 0, 270)
        if angle not in (0, 90, 180, 270):
            raise LibraryError("Угол вывода УГО должен быть кратным 90°.")
        compiled = {"number": string(pin.get("number"), "Номер вывода", 32),
                    "name": string(pin.get("name"), "Имя вывода", 80), "x": x, "y": y,
                    "angle_deg": angle, "length": number(pin.get("length", 2.5), "length", 0.1),
                    "electrical": string(pin.get("electrical", "passive"), "Тип вывода", 32)}
        if allow_shared and "shared" in pin:
            if not isinstance(pin["shared"], bool):
                raise LibraryError("Поле shared должно быть true или false.")
            compiled["shared"] = pin["shared"]
        if "show_name" in pin:
            if not isinstance(pin["show_name"], bool):
                raise LibraryError("Поле show_name должно быть true или false.")
            compiled["show_name"] = pin["show_name"]
        pins.append(compiled)
    if len({pin["number"] for pin in pins}) != len(pins):
        raise LibraryError(f"{label}: есть повторяющиеся номера выводов.")
    return {"pins": pins, "graphics": graphics(section.get("graphics", []), f"{label}, графика")}


def check_symbol_pads(pin_numbers, footprint_numbers, unused_pads):
    overlap = pin_numbers & unused_pads
    if overlap:
        raise LibraryError("Площадки одновременно заданы как выводы и как неиспользуемые: " + ", ".join(sorted(overlap)))
    represented = pin_numbers | unused_pads
    if represented != footprint_numbers:
        missing = ", ".join(sorted(footprint_numbers - represented)) or "—"
        extra = ", ".join(sorted(represented - footprint_numbers)) or "—"
        raise LibraryError(f"Номера выводов расходятся. Нет в УГО: {missing}. Нет на посадочном месте: {extra}.")


def symbol_geometry(symbol, footprint_numbers, default_prefix="U"):
    symbol = object_value(symbol, "УГО")
    value = string(symbol.get("ref_prefix", default_prefix), "Префикс обозначения", 8)
    if not re.fullmatch(r"[A-Za-z]+", value):
        raise LibraryError("Префикс обозначения должен состоять из латинских букв.")
    unused = [string(pin, "Номер неиспользуемой площадки УГО", 32)
              for pin in list_value(symbol.get("unused_pads", []), "Неиспользуемые площадки УГО")]
    unused_set = set(unused)
    if len(unused) != len(unused_set):
        raise LibraryError("Номера неиспользуемых площадок УГО не должны повторяться.")
    properties = {"ref_prefix": value.upper()}
    if unused:
        properties["unused_pads"] = unused
    if "units" not in symbol:
        section = symbol_section(symbol, "УГО")
        check_symbol_pads({pin["number"] for pin in section["pins"]}, footprint_numbers, unused_set)
        return {**properties, **section}

    if "pins" in symbol or "graphics" in symbol:
        raise LibraryError("Для многосекционного УГО поместите pins и graphics внутрь секций units.")
    units = []
    identifiers = set()
    physical = {}
    for unit in list_value(symbol["units"], "Секции УГО", 100):
        unit = object_value(unit, "Секция УГО")
        unit_id = string(unit.get("id"), "Код секции УГО", 24)
        if not re.fullmatch(r"[A-Za-z0-9]+", unit_id):
            raise LibraryError("Код секции УГО должен состоять из латинских букв и цифр.")
        if unit_id.casefold() in identifiers:
            raise LibraryError(f"Секция {unit_id} задана дважды.")
        identifiers.add(unit_id.casefold())
        name = string(unit.get("name", f"Секция {unit_id}"), "Имя секции", 80)
        section = symbol_section(unit, f"Секция {unit_id}", allow_shared=True)
        if not section["pins"]:
            raise LibraryError(f"Секция {unit_id}: добавьте хотя бы один вывод.")
        for pin in section["pins"]:
            pin_number = pin["number"]
            if pin_number in physical:
                other, other_unit = physical[pin_number]
                if not (other.get("shared") and pin.get("shared")):
                    raise LibraryError(f"Вывод {pin_number} повторяется в секциях {other_unit} и {unit_id}. "
                                       "Для общего физического вывода укажите shared: true в каждой секции.")
                if (other["name"], other["electrical"]) != (pin["name"], pin["electrical"]):
                    raise LibraryError(f"Общий вывод {pin_number} должен иметь одинаковое имя и электрический тип.")
            else:
                physical[pin_number] = (pin, unit_id)
        units.append({"id": unit_id, "name": name, **section})
    if not units:
        raise LibraryError("Добавьте хотя бы одну секцию УГО.")
    check_symbol_pads(set(physical), footprint_numbers, unused_set)
    return {**properties, "units": units}


def rectangle(x, y, width, height, angle):
    c, s = cos(radians(angle)), sin(radians(angle))
    return [(x + dx*c - dy*s, y + dx*s + dy*c)
            for dx, dy in [(-width/2, -height/2), (width/2, -height/2),
                           (width/2, height/2), (-width/2, height/2)]]


def segment_distance(point, a, b):
    dx, dy = b[0]-a[0], b[1]-a[1]
    if not (dx or dy):
        return hypot(point[0]-a[0], point[1]-a[1])
    t = max(0, min(1, ((point[0]-a[0])*dx + (point[1]-a[1])*dy)/(dx*dx + dy*dy)))
    return hypot(point[0]-a[0]-t*dx, point[1]-a[1]-t*dy)


def drill_axis(pad):
    diameter = pad["drill"]
    half_run = (pad.get("drill_length", diameter) - diameter) / 2
    theta = radians(pad.get("angle_deg", 0))
    dx, dy = half_run*cos(theta), half_run*sin(theta)
    x, y = pad["x"], pad["y"]
    return (x-dx, y-dy), (x+dx, y+dy)


def axis_gap(a, b, c, d):
    def cross(p, q, r):
        return (q[0]-p[0])*(r[1]-p[1]) - (q[1]-p[1])*(r[0]-p[0])

    boxes_overlap = all(max(min(a[i], b[i]), min(c[i], d[i])) <= min(max(a[i], b[i]), max(c[i], d[i]))
                        for i in (0, 1))
    if boxes_overlap and cross(a,b,c)*cross(a,b,d) <= 0 and cross(c,d,a)*cross(c,d,b) <= 0:
        return 0
    return min(segment_distance(a,c,d), segment_distance(b,c,d),
               segment_distance(c,a,b), segment_distance(d,a,b))


def edges(points):
    return list(zip(points, points[1:] + points[:1]))


def rectangle_gap(a, b):
    a_edges, b_edges = edges(a), edges(b)
    for start, end in a_edges + b_edges:
        ax, ay = start[1]-end[1], end[0]-start[0]
        pa, pb = [x*ax+y*ay for x, y in a], [x*ax+y*ay for x, y in b]
        if max(pa) < min(pb) or max(pb) < min(pa):
            return min(
                min(segment_distance(p, u, v) for p in a for u, v in b_edges),
                min(segment_distance(p, u, v) for p in b for u, v in a_edges),
            )
    return -1


def shape_gap(a, b):
    if a["shape"] == b["shape"] == "circle":
        return hypot(a["x"]-b["x"], a["y"]-b["y"]) - (a["width"]+b["width"])/2
    if a["shape"] == b["shape"] == "rect":
        polygons = [rectangle(p["x"], p["y"], p["width"], p["height"], p["angle_deg"]) for p in (a, b)]
        return rectangle_gap(*polygons)
    rect, circ = (a, b) if a["shape"] == "rect" else (b, a)
    dx, dy = circ["x"]-rect["x"], circ["y"]-rect["y"]
    c, s = cos(radians(rect["angle_deg"])), sin(radians(rect["angle_deg"]))
    local_x, local_y = dx*c+dy*s, -dx*s+dy*c
    gap_x = max(0, abs(local_x)-rect["width"]/2)
    gap_y = max(0, abs(local_y)-rect["height"]/2)
    return hypot(gap_x, gap_y) - circ["width"]/2


def expand_shape(shape, expansion_x, expansion_y):
    return dict(shape, width=shape["width"] + 2*expansion_x,
                height=shape.get("height", shape["width"]) + 2*expansion_y)


def mask_opening(pad, config):
    expansion = pad.get("mask_expansion_mm", config["mask_expansion_mm"])
    return expand_shape(pad, expansion, pad.get("mask_expansion_y_mm", expansion))


def paste_opening(pad, config):
    expansion = pad.get("mask_expansion_mm", 0)
    reduction = -config["paste_reduction_mm"]
    return expand_shape(pad, min(reduction, expansion),
                        min(reduction, pad.get("mask_expansion_y_mm", expansion)))


def silk_target(target):
    points = rectangle(target["x"], target["y"], target["width"], target.get("height", target["width"]), target.get("angle_deg", 0))
    xs, ys = zip(*points)
    return target, (min(xs), min(ys), max(xs), max(ys))


def silk_segment_shapes(a, b, width):
    yield {"x": a[0], "y": a[1], "width": width, "shape": "circle"}
    length = hypot(b[0]-a[0], b[1]-a[1])
    if length > 0:
        yield {"x": b[0], "y": b[1], "width": width, "shape": "circle"}
        yield {"x": (a[0]+b[0])/2, "y": (a[1]+b[1])/2, "shape": "rect",
               "width": length, "height": width, "angle_deg": degrees(atan2(b[1]-a[1], b[0]-a[0]))}


def silk_clearance_issue(paths, targets, clearance):
    for trace in paths:
        stroke = trace["width_mm"]
        margin = stroke/2 + clearance
        points = trace["points"]
        segments = edges(points) if trace["closed"] else zip(points, points[1:])
        for a, b in segments:
            xlo, xhi = sorted((a[0], b[0]))
            ylo, yhi = sorted((a[1], b[1]))
            for target, (left, bottom, right, top), label in targets:
                if xhi+margin < left or xlo-margin > right or yhi+margin < bottom or ylo-margin > top:
                    continue
                if any(shape_gap(shape, target) + 1e-8 < clearance for shape in silk_segment_shapes(a, b, stroke)):
                    return label
    return None


def silkscreen_geometry(footprint, config, mask_pads, holes, warnings):
    min_width = config.get("min_silk_line_width_mm", 0.15)
    min_height = config.get("min_silk_text_height_mm", 1.0)
    clearance = config.get("min_silk_to_pad_mm", 0.15)
    groups = []
    for index, item in enumerate(list_value(footprint.get("silkscreen", []), "Шелкография"), 1):
        label = f"Штрих шелкографии {index}"
        item = object_value(item, label)
        width = number(item.get("width_mm", min_width), f"{label}, ширина", min_width, 100)
        groups.append((label, [{"points": path_points(item.get("points")),
                                "closed": bool(item.get("closed", False)), "width_mm": width}]))

    for item in list_value(footprint.get("silkscreen_text", []), "Надписи шелкографии", 50):
        item = object_value(item, "Надпись шелкографии")
        value = string(item.get("text"), "Текст шелкографии", 64)
        label = f"Надпись «{value}»"
        x, y = coordinates(item)
        width = number(item.get("width_mm", min_width), f"{label}, ширина штриха", min_width, 100)
        height = number(item.get("height_mm", max(1.2, min_height, 6*width)), f"{label}, высота", min_height, 100)
        if height + 1e-8 < 5*width:
            raise LibraryError(f"{label}: высота должна быть не меньше пяти ширин штриха.")
        angle = number(item.get("angle_deg", 0), "Угол надписи", -360, 360)
        align = item.get("align", "center")
        if align not in ("left", "center", "right"):
            raise LibraryError("Выравнивание надписи должно быть left, center или right.")
        try:
            paths = lettering(value, x, y, height, width, angle, align)
        except ValueError as exc:
            raise LibraryError(str(exc)) from exc
        groups.append((label, paths))

    targets = [(*silk_target(pad), f"до раскрытия площадки {pad['number']}") for pad in mask_pads]
    targets.extend((*silk_target(hole), f"до отверстия NPTH {index}") for index, hole in enumerate(holes, 1))
    for label, paths in groups:
        issue = silk_clearance_issue(paths, targets, clearance)
        if issue:
            warnings.append(f"{label}: отступ {issue} меньше {clearance:g} мм.")
    return [trace for _, paths in groups for trace in paths]


def footprint_geometry(footprint, config):
    footprint = object_value(footprint, "Посадочное место")
    name = string(footprint.get("name"), "Имя посадочного места")
    pads = []
    for record in list_value(footprint.get("pads"), "Площадки"):
        record = object_value(record, "Площадка")
        x, y = coordinates(record)
        pin = string(record.get("number"), "Номер площадки", 32)
        kind = record.get("kind")
        if kind == "tht":
            if "mask_expansion_mm" in record or "mask_expansion_y_mm" in record:
                raise LibraryError(f"Площадка {pin}: локальное раскрытие маски задаётся только для SMD.")
            diameter = number(record.get("diameter_mm"), "diameter_mm", 0.001, 100)
            basis = record.get("basis", "lead")
            slot_length = record.get("slot_length_mm")
            if slot_length is not None:
                slot_length = number(slot_length, "slot_length_mm", 0.001, 100)
                if slot_length <= diameter:
                    raise LibraryError(f"Площадка {pin}: длина паза должна быть больше ширины.")
            if basis == "lead":
                drill = max(config["min_drill_mm"], diameter + config["pth_add_mm"])
            elif basis == "finished_hole":
                drill = diameter + config.get("pth_hole_growth_mm", 0)
                if drill + 1e-8 < config["min_drill_mm"]:
                    raise LibraryError(f"Площадка {pin}: готовое отверстие PTH меньше минимума профиля.")
            else:
                raise LibraryError("Укажите основу отверстия PTH: lead или finished_hole.")
            width = drill + 2*config["annular_mm"]
            if "pad_diameter_mm" in record:
                width = max(width, number(record["pad_diameter_mm"], "pad_diameter_mm", 0.001, 100))
            shape = record.get("shape", "rect" if slot_length is not None else "circle")
            if shape not in ("circle", "rect"):
                raise LibraryError("Форма THT-площадки должна быть circle или rect.")
            pad = {"number": pin, "kind": kind, "shape": shape, "x": x, "y": y,
                   "width": width, "height": width, "angle_deg": 0, "drill": drill}
            if slot_length is not None:
                if shape != "rect":
                    raise LibraryError(f"Площадка {pin}: для металлизированного паза нужна прямоугольная площадка.")
                pad["width"] = width + slot_length-diameter
                pad["angle_deg"] = number(record.get("angle_deg", 0), "angle_deg", -360, 360)
                pad["drill_length"] = drill + slot_length-diameter
            pads.append(pad)
        elif kind == "smd":
            width = number(record.get("width"), "width", 0.001, 100)
            height = number(record.get("height"), "height", 0.001, 100)
            angle = number(record.get("angle_deg", 0), "angle_deg", -360, 360)
            basis = record.get("basis")
            if basis == "land":
                grow = 2*config["smd_land_growth_mm"]
                width, height = width+grow, height+grow
            elif basis == "terminal":
                direction = number(record.get("toe_direction", 1), "toe_direction", -1, 1)
                if direction not in (-1, 1):
                    raise LibraryError("toe_direction должен быть 1 или -1.")
                toe, heel = config["smd_toe_mm"], config["smd_heel_mm"]
                shift = direction*(toe-heel)/2
                x, y = x + shift*cos(radians(angle)), y + shift*sin(radians(angle))
                width, height = width+toe+heel, height+2*config["smd_side_mm"]
            else:
                raise LibraryError("Укажите основу SMD-площадки: land или terminal.")
            min_pad = config.get("min_smd_pad_mm", 0)
            if min(width, height) + 1e-8 < min_pad:
                raise LibraryError(f"Площадка {pin}: сторона медной площадки SMD меньше {min_pad:g} мм.")
            paste = record.get("paste", True)
            if not isinstance(paste, bool):
                raise LibraryError("Поле paste должно быть true или false.")
            pad = {"number": pin, "kind": kind, "shape": "rect", "x": x, "y": y,
                   "width": width, "height": height, "angle_deg": angle, "paste": paste}
            for field in ("mask_expansion_mm", "mask_expansion_y_mm"):
                if field in record:
                    pad[field] = number(record[field], field, -10, 10)
            mask = mask_opening(pad, config)
            if min(mask["width"], mask["height"]) <= 0:
                raise LibraryError(f"Площадка {pin}: раскрытие маски должно иметь положительные размеры.")
            if paste:
                aperture = paste_opening(pad, config)
                if min(aperture["width"], aperture["height"]) <= 0:
                    raise LibraryError(f"После уменьшения пасты площадка {pin} теряет апертуру.")
            pads.append(pad)
        else:
            raise LibraryError("Вид площадки должен быть smd или tht.")
    if not pads:
        raise LibraryError("Добавьте хотя бы одну площадку.")

    holes = []
    for record in list_value(footprint.get("holes", []), "Монтажные отверстия"):
        record = object_value(record, "Монтажное отверстие")
        x, y = coordinates(record)
        diameter = number(record.get("diameter_mm"), "diameter_mm", 0.001, 100)
        width = max(config.get("min_npth_drill_mm", config["min_drill_mm"]), diameter + config["npth_add_mm"])
        holes.append({"x": x, "y": y, "kind": "npth", "shape": "circle", "width": width, "drill": width})

    warnings = []
    masks = [mask_opening(pad, config) for pad in pads]
    for (a, mask_a), (b, mask_b) in combinations(zip(pads, masks), 2):
        if a["number"] == b["number"]:
            continue
        gap = shape_gap(a, b)
        if gap + 1e-8 < config["min_copper_gap_mm"]:
            raise LibraryError(f"Площадки {a['number']} и {b['number']}: зазор меди меньше {config['min_copper_gap_mm']:g} мм.")
        if shape_gap(mask_a, mask_b) + 1e-8 < config["min_mask_web_mm"]:
            warnings.append(f"Площадки {a['number']} и {b['number']}: перемычка маски меньше {config['min_mask_web_mm']:g} мм.")
    for index, hole in enumerate(holes, 1):
        for pad in pads:
            if shape_gap(hole, pad) + 1e-8 < config["min_hole_copper_gap_mm"]:
                raise LibraryError(f"Монтажное отверстие {index}: зазор до площадки {pad['number']} ниже минимума.")
    drills = [(drill_axis(pad), pad["drill"]) for pad in pads + holes if "drill" in pad]
    min_hole_spacing = config.get("min_hole_spacing_mm", 0)
    for (axis_a, diameter_a), (axis_b, diameter_b) in combinations(drills, 2):
        spacing = axis_gap(*axis_a, *axis_b) - (diameter_a+diameter_b)/2
        if spacing < -1e-8:
            raise LibraryError("В посадочном месте пересекаются отверстия.")
        if spacing + 1e-8 < min_hole_spacing:
            raise LibraryError(f"Зазор между кромками отверстий меньше {min_hole_spacing:g} мм.")
    silkscreen = silkscreen_geometry(footprint, config, masks, holes, warnings)
    return {"name": name, "mount_type": mount_type_for_kinds(pad["kind"] for pad in pads),
            "pads": pads, "holes": holes, "silkscreen": silkscreen, "warnings": warnings}


def checked_component(design, config):
    design = object_value(design, "Компонент")
    category = string(design.get("category"), "Категория")
    if category not in CATEGORIES:
        raise LibraryError("Выберите категорию из списка библиотеки.")
    component_type = design.get("component_type")
    if component_type is not None:
        component_type = string(component_type, "Тип компонента", 64)
        allowed = TYPE_LABELS[category]
        if component_type not in allowed:
            types = ", ".join(allowed) or "этот раздел не содержит типов"
            raise LibraryError(f"Тип {component_type} не входит в раздел {category}. Доступно: {types}.")
    tags = [string(tag, "Поисковая метка", 48) for tag in list_value(design.get("tags", []), "Метки", 20)]
    identity = {key: string(design.get(key), key) for key in ("mpn", "manufacturer", "description")}
    if design.get("display_name") is not None:
        identity["display_name"] = string(design["display_name"], "Название в каталоге")
    sources = [string(item, "Источник", 1000) for item in list_value(design.get("sources", []), "Источники", 20)]
    generated = footprint_geometry(design.get("footprint"), config)
    pad_numbers = {pad["number"] for pad in generated["pads"]}
    symbol = design.get("symbol")
    if symbol is not None:
        symbol = symbol_geometry(symbol, pad_numbers, reference_prefix(category, component_type))
    pin_order = [string(pin, "Номер вывода PSpice", 32)
                 for pin in list_value(design.get("pspice_pin_order", []), "Порядок выводов PSpice")]
    if not set(pin_order).issubset(pad_numbers):
        raise LibraryError("Порядок выводов PSpice содержит номера, которых нет на посадочном месте.")
    return {**identity, "category": category, "component_type": component_type, "tags": tags, "sources": sources,
            "footprint": design["footprint"], "symbol": symbol, "pspice_pin_order": pin_order}, generated
