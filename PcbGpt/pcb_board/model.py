from collections import Counter, defaultdict
from fnmatch import fnmatchcase
from math import cos, radians, sin
import re

from LibGpt.pcb_library.fabrication import standard_profile
from LibGpt.pcb_library.geometry import LibraryError, axis_gap
from SchemGpt.pcb_schematic.model import choice, identifier, items, mapping, number, text

from .export_options import checked_options, defaults as export_defaults, tenting


GRID_STEPS = (.159, .318, .635, 1.27, 2.54, 3.81, 5.08, 7.62)
SURFACES = {
    "mask_top": "#4ba67b", "mask_bottom": "#6593ac",
    "silk_top": "#e1cb8b", "silk_bottom": "#bda2dc",
    "paste_top": "#a5bbc5", "paste_bottom": "#a1aec8",
}
INNER_COLORS = ("#967bc3", "#c48b32", "#5a81b5", "#a36387")
BOARD_LIMIT = 2000
SILK_FABRICATION = {
    "min_silk_line_width_mm": .20, "min_silk_text_height_mm": 1.60,
    "min_silk_to_pad_mm": .15, "min_silk_spacing_mm": .20, "min_silk_to_edge_mm": .25,
}


ZONE_THERMAL = {"mode":"thermal","gap_mm":.30,"spoke_width_mm":.25,"spokes":4,"angle":45}
ZONE_CONTACT_KINDS = ("tht", "smd", "via")
ZONE_OFFSETS = ("track_clearance_mm", "edge_clearance_mm", "cutout_clearance_mm", "keepout_clearance_mm")


def blank():
    profile = standard_profile()["parameters"]
    return {
        "source": None, "components": {}, "nets": {}, "placements": {},
        "outline": [[0, 0], [100, 0], [100, 80], [0, 80]],
        "grid_mm": .159, "custom_grid_mm": None,
        "layers": [{"id": "top", "name": "Верхняя медь", "color": "#e08378"},
                   {"id": "bottom", "name": "Нижняя медь", "color": "#64b5c5"}],
        "colors": SURFACES.copy(),
        "fabrication": {k: profile[k] for k in (
            "min_trace_width_mm", "min_copper_gap_mm", "min_copper_to_board_edge_mm",
            "min_hole_spacing_mm", "min_hole_copper_gap_mm", "min_npth_drill_mm",
            "via_drill_mm", "via_annular_mm", "min_mask_web_mm",
        )} | {"mask_expansion_mm":.01, "paste_reduction_mm":.01, "paste_smd_only":True} | SILK_FABRICATION,
        "trace_styles": {"signal": {"width_mm": .25, "clearance_mm": .2, "angle": "45"},
                         "power": {"width_mm": .6, "clearance_mm": .25, "angle": "45"}},
        "via_styles": {"standard": {"drill_mm": .3, "diameter_mm": .7, "tented": True}},
        "export_settings": export_defaults(),
        "rules": [{"class": "power", "trace": "power"}, {"class": "ground", "trace": "power"}],
        "component_clearances": [],
        "tracks": {}, "vias": {}, "holes": {}, "cutouts": {}, "zones": {}, "keepouts": {},
        "silk_references":{}, "silk_labels":{}, "silk_markings":{},
    }


def metric(value, label, low=.001, high=BOARD_LIMIT):
    return round(number(value, label, low, high), 6)


def xy(value, label="Координаты"):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise LibraryError(f"{label}: нужны [x, y] в миллиметрах.")
    return tuple(metric(v, label, -BOARD_LIMIT, BOARD_LIMIT) for v in value)


def color(value):
    if not isinstance(value, str) or not re.fullmatch(r"#[A-Fa-f0-9]{6}", value):
        raise LibraryError("Цвет должен быть в формате #RRGGBB.")
    return value.lower()


def boolean(value, label):
    if type(value) is not bool:
        raise LibraryError(f"{label}: ожидается true или false.")
    return value


def silk_text_size(fabrication, override, authored=None):
    authored = authored or {}
    min_width = fabrication["min_silk_line_width_mm"]
    min_height = fabrication["min_silk_text_height_mm"]
    width = override.get("width_mm", max(min_width, authored.get("width_mm", min_width)))
    height = override.get("height_mm", max(min_height, authored.get("height_mm", min_height), 5*width))
    scale = override.get("scale", 1)
    return round(height*scale, 6), round(width*scale, 6)


def rotation(value):
    return metric(value, "Поворот", -360, 360) % 360


def transform(place, x, y):
    if place["side"] == "bottom":
        x = -x
    angle = radians(place["rotation"])
    c, s = cos(angle), sin(angle)
    return round(place["x"] + x*c - y*s, 6), round(place["y"] + x*s + y*c, 6)


def placed_shape(place, shape):
    x, y = transform(place, shape["x"], shape["y"])
    angle = shape.get("angle_deg", 0)
    if place["side"] == "bottom":
        angle = -angle
    return dict(shape, x=x, y=y, angle_deg=(place["rotation"] + angle) % 360)


def polygon(points):
    result = [xy(p, "Точка контура") for p in items(points, "Контур", 1000)]
    if len(result) > 1 and result[0] == result[-1]:
        result.pop()
    if len(result) < 3 or len(set(result)) != len(result):
        raise LibraryError("Контур должен быть простым многоугольником из трёх или более вершин.")
    sides = list(zip(result, result[1:] + result[:1]))
    signed = sum(a[0]*b[1] - b[0]*a[1] for a, b in sides)
    for i, (a, b) in enumerate(sides):
        for j in range(i+2, len(sides)):
            if i == 0 and j == len(sides)-1:
                continue
            if axis_gap(a, b, *sides[j]) < 1e-8:
                raise LibraryError("Контур платы пересекает сам себя.")
    if abs(signed) < 1e-6:
        raise LibraryError("Площадь контура равна нулю.")
    return result if signed > 0 else list(reversed(result))


def checked_styles(raw, field, default, via=False):
    styles = {}
    for name, row in mapping(raw.get(field), field).items():
        key = identifier(name, "Имя стиля")
        row = mapping(row, "Стиль")
        if via:
            styles[key] = {
                "drill_mm": metric(row.get("drill_mm"), "Отверстие перехода", high=10),
                "diameter_mm": metric(row.get("diameter_mm"), "Площадка перехода", high=20),
                "tented": tenting(row.get("tented", True)),
            }
            if styles[key]["diameter_mm"] <= styles[key]["drill_mm"]:
                raise LibraryError("Диаметр площадки перехода должен быть больше отверстия.")
        else:
            width = metric(row.get("width_mm"), "Ширина дорожки", high=30)
            styles[key] = {
                "width_mm": width,
                "min_width_mm": metric(row.get("min_width_mm", width), "Минимальная ширина", high=width),
                "clearance_mm": metric(row.get("clearance_mm"), "Зазор", 0, 50),
                "angle": choice(row.get("angle", "45"), ("45", "90", "any"), "Угол дорожки"),
            }
    if default not in styles:
        raise LibraryError(f"Добавьте стиль {default}.")
    return styles


class Board:
    def __init__(self, design, cards):
        from .contours import profile, validate_cutouts

        raw = mapping(design, "Плата")
        self.design = d = dict(raw)
        self.cards = cards
        self.components = mapping(d["components"], "Компоненты")
        self.nets = mapping(d["nets"], "Цепи")
        d["outline"], outline_spec = profile(d.get("outline_spec") or d["outline"])
        if outline_spec is not None:
            d["outline_spec"] = outline_spec
        self.cutouts = {}
        d["cutouts"] = mapping(d.get("cutouts",{}), "Вырезы").copy()
        if len(d["cutouts"]) > 96:
            raise LibraryError("Допускается до 96 вырезов.")
        for key, outline in d["cutouts"].items():
            identifier(key, "Имя выреза")
            self.cutouts[key], spec = profile(outline)
            d["cutouts"][key] = spec or self.cutouts[key]
        validate_cutouts(d["outline"], self.cutouts)
        d["grid_mm"] = metric(d["grid_mm"], "Шаг сетки", .001, 50)
        custom = d.get("custom_grid_mm")
        if d["grid_mm"] not in GRID_STEPS:
            custom = d["grid_mm"]
        d["custom_grid_mm"] = None if custom is None else metric(custom, "Пользовательская сетка", .001, 50)
        self.layers = self.checked_layers(d["layers"])
        d["layers"] = list(self.layers.values())
        palette = mapping(d["colors"], "Цвета слоёв")
        if palette.keys() - SURFACES.keys():
            raise LibraryError("Цвет указан для неизвестного слоя.")
        d["colors"] = {name: color(palette.get(name, base)) for name, base in SURFACES.items()}
        limits = mapping(d["fabrication"], "Технологические ограничения")
        fields = blank()["fabrication"]
        added = {"mask_expansion_mm","paste_reduction_mm","paste_smd_only"} | SILK_FABRICATION.keys()
        if limits.keys()-fields.keys()-{"strict_contact_alignment"} or fields.keys()-limits.keys()-added:
            raise LibraryError("Укажите действующие поля fabrication. Допустимые ключи доступны в get_board.")
        d["fabrication"] = {key:metric(limits.get(key,fields[key]),key,0,20) for key in fields if key != "paste_smd_only"}
        for key in ("min_silk_line_width_mm","min_silk_text_height_mm"):
            if d["fabrication"][key] < .05:
                raise LibraryError(f"{key}: укажите положительный технологический минимум от 0,05 мм.")
        d["fabrication"]["paste_smd_only"] = boolean(limits.get("paste_smd_only",True),"Паста только для SMD")
        if "strict_contact_alignment" in limits:
            d["fabrication"]["strict_contact_alignment"] = boolean(
                limits["strict_contact_alignment"], "Требовать центрирования примыканий")
        if "export_settings" not in d and d["via_styles"].get("standard") == {
            "drill_mm":.3,"diameter_mm":.7,"tented":False
        }:
            d["via_styles"] = {**d["via_styles"],"standard":blank()["via_styles"]["standard"]}
        d["export_settings"] = checked_options(d.get("export_settings",{}),
            self.layers.keys() | SURFACES.keys() | {"outline"})
        d["trace_styles"] = checked_styles(d, "trace_styles", "signal")
        d["via_styles"] = checked_styles(d, "via_styles", "standard", via=True)
        d["rules"] = self.checked_rules(d["rules"])
        d["component_clearances"] = self.checked_component_clearances(d.get("component_clearances",[]))
        self.component_clearances = {}
        for ref,card in self.cards.items():
            mpn = card.get("design",{}).get("mpn","").casefold()
            values = {}
            for row in d["component_clearances"]:
                if fnmatchcase(ref.casefold(),row.get("ref","*").casefold()) and (
                    fnmatchcase(mpn,row.get("mpn","*").casefold())
                ):
                    values.update({k:v for k,v in row.items() if k.endswith("_mm")})
            if values:
                self.component_clearances[ref] = values
        self.pad_nets = self.check_net_pads()
        d["placements"] = self.checked_placements(d["placements"])
        self.pads = self.placed_pads(d["placements"])
        self.pads_by_number = defaultdict(list)
        for key, pad in self.pads.items():
            self.pads_by_number[key[:2]].append(pad)
        d["tracks"] = self.checked_tracks(d["tracks"])
        d["vias"] = self.checked_vias(d["vias"])
        d["holes"] = {
            identifier(key, "Имя отверстия"): {
                "at": xy(row.get("at")), "drill_mm": metric(row.get("drill_mm"), "Отверстие", high=50),
            } for key, row in self.records(d["holes"], "Отверстия", 2000)
        }
        d["zones"] = self.checked_zones(d.get("zones",{}))
        d["keepouts"] = self.checked_keepouts(d.get("keepouts",{}))
        d["silk_references"] = self.checked_silk_text(d.get("silk_references", {}))
        d["silk_labels"] = self.checked_silk_text(d.get("silk_labels", {}), library_labels=True)
        d["silk_markings"] = self.checked_silk_markings(d.get("silk_markings", {}))

    def checked_silk_markings(self, rows):
        from LibGpt.pcb_library.stroke_font import GLYPHS

        result = {}
        fab = self.design["fabrication"]
        common = {"kind", "side", "width_mm"}
        for key, row in self.records(rows, "Маркировка платы", 4000):
            name = identifier(key, "ID маркировки")
            kind = choice(row.get("kind"), ("text", "line"), "Тип маркировки")
            side = choice(row.get("side", "top"), ("top", "bottom"), "Сторона маркировки")
            width = metric(row.get("width_mm", fab["min_silk_line_width_mm"]),
                           "Толщина штриха", fab["min_silk_line_width_mm"], 20)
            config = {"kind":kind, "side":side, "width_mm":width}
            if kind == "text":
                if row.keys() - common - {"text", "at", "angle_deg", "height_mm"}:
                    raise LibraryError(f"{name}: недопустимое поле надписи.")
                caption = text(row.get("text"), "Надпись", 160)
                unsupported = next((char for char in caption if char != " " and char not in GLYPHS), None)
                if unsupported is not None:
                    raise LibraryError(f"{name}: символ {unsupported!r} отсутствует в шрифте шелкографии.")
                height = max(fab["min_silk_text_height_mm"], 5*width)
                config.update(text=caption, at=xy(row.get("at")), angle_deg=rotation(row.get("angle_deg", 0)),
                              height_mm=metric(row.get("height_mm", height), "Высота надписи", height, 100))
            else:
                if row.keys() - common - {"points", "closed"}:
                    raise LibraryError(f"{name}: недопустимое поле линии.")
                points = [xy(point) for point in items(row.get("points"), "Точки линии", 300)]
                closed = boolean(row.get("closed", False), "Замкнутая линия")
                if len(set(points)) < (3 if closed else 2) or any(a == b for a, b in zip(points, points[1:])):
                    raise LibraryError(f"{name}: нужны разные соседние точки линии.")
                if closed and points[0] == points[-1]:
                    points.pop()
                config.update(points=points, closed=closed)
            result[name] = config
        return result

    def checked_silk_text(self, rows, *, library_labels=False):
        result = {}
        fab = self.design["fabrication"]
        fields = {"at", "angle_deg", "height_mm", "width_mm", "scale", "mirror_x"}
        if library_labels:
            fields.add("visible")
        for key, row in self.records(rows, "Надписи шелкографии", 20000):
            ref, _, index = key.partition(":") if library_labels else (key, "", "")
            if ref not in self.components or row.keys()-fields:
                raise LibraryError(f"{key}: неверная ссылка или поля надписи шелкографии.")
            authored = None
            if library_labels:
                labels = self.cards[ref]["design"]["footprint"].get("silkscreen_text", [])
                if not re.fullmatch(r"[1-9][0-9]?", index) or int(index) > len(labels):
                    raise LibraryError(f"{key}: укажите существующую библиотечную надпись в формате позиция:номер.")
                authored = labels[int(index)-1]
            config = {}
            for field, value in row.items():
                if field == "at":
                    config[field] = xy(value)
                elif field == "angle_deg":
                    config[field] = rotation(value)
                elif field == "mirror_x":
                    config[field] = boolean(value, "Отражение надписи")
                elif field == "visible":
                    if not boolean(value, "Показывать библиотечную надпись"):
                        config[field] = False
                else:
                    config[field] = metric(value, field, .05, 20 if field == "scale" else 100)
            height, width = silk_text_size(fab, config, authored)
            if not fab["min_silk_line_width_mm"] <= width <= 100 or not fab["min_silk_text_height_mm"] <= height <= 100:
                raise LibraryError(f"{key}: размер после масштабирования выходит за пределы техпрофиля шелкографии.")
            if height < 5*width-1e-8:
                raise LibraryError(f"{key}: высота надписи должна быть не меньше пяти толщин штриха.")
            if config:
                result[key] = config
        return result

    @staticmethod
    def thermal(item, defaults):
        row = mapping(item, "Термобарьер")
        if row.keys() - {"mode","gap_mm","spoke_width_mm","spokes","min_spokes","angle"}:
            raise LibraryError("Допустимые поля термобарьера: mode, gap_mm, spoke_width_mm, spokes, min_spokes, angle.")
        row = defaults | row
        count = row["spokes"]
        if type(count) is not int or count not in (2,4):
            raise LibraryError("Термобарьер должен иметь 2 или 4 спицы.")
        minimum = row.get("min_spokes",count)
        if type(minimum) is not int or not 1 <= minimum <= count:
            raise LibraryError("Минимум спиц должен быть от 1 до заданного числа спиц.")
        return {"mode": choice(row["mode"],("thermal","solid","none"),"Подключение полигона"),
                "gap_mm": metric(row["gap_mm"],"Зазор термобарьера",.01,10),
                "spoke_width_mm": metric(row["spoke_width_mm"],"Ширина спицы",.01,10),
                "spokes":count,"angle":rotation(row["angle"]),
                **({"min_spokes":minimum} if "min_spokes" in row else {})}

    def checked_keepouts(self, rows):
        result = {}
        for key,row in self.records(rows, "Зоны запрета меди", 96):
            if row.keys() - {"outline","label","layers","kinds","nets","except_nets","visible"}:
                raise LibraryError("Допустимые поля зоны запрета: outline, label, layers, kinds, nets, except_nets, visible.")
            name = identifier(key,"Имя зоны запрета меди")
            result[name] = {"outline":polygon(row.get("outline")),
                            "label":text(row.get("label",key),"Подпись зоны запрета меди",80)}
            for field in ("nets","except_nets"):
                if field in row:
                    result[name][field] = [text(p,"Шаблон цепи",48) for p in items(row[field],"Шаблоны цепей",96)]
            if "kinds" in row:
                kinds = items(row["kinds"],"Типы меди",4)
                if not kinds:
                    raise LibraryError("Укажите типы меди для зоны запрета.")
                result[name]["kinds"] = list(dict.fromkeys(choice(k,("pad","track","via","zone"),"Тип меди")
                                                          for k in kinds))
            if "visible" in row:
                result[name]["visible"] = boolean(row["visible"],"Показывать зону запрета")
            if row.get("layers") is not None:
                selected = items(row["layers"],"Слои зоны запрета",len(self.layers))
                if not selected or any(not isinstance(layer,str) or layer not in self.layers for layer in selected):
                    raise LibraryError(f"{name}: укажите существующие медные слои зоны запрета.")
                result[name]["layers"] = list(dict.fromkeys(selected))
        return result

    def copper_forbidden(self, key, kind, net, layer=None):
        rule = self.design["keepouts"][key]
        if ("kinds" in rule and kind not in rule["kinds"]) or (
                layer is not None and "layers" in rule and layer not in rule["layers"]):
            return False
        name = (net or "").casefold()
        return ("nets" not in rule or any(fnmatchcase(name,p.casefold()) for p in rule["nets"])) and not any(
            fnmatchcase(name,p.casefold()) for p in rule.get("except_nets", ()))

    def checked_zones(self, rows):
        from .contours import profile

        limit = self.design["fabrication"]["min_trace_width_mm"]
        default = {**ZONE_THERMAL,"spoke_width_mm":max(ZONE_THERMAL["spoke_width_mm"],limit)}
        all_pads = {}
        for ref, card in self.cards.items():
            pads = card["footprint"]["pads"]
            totals = Counter(pad["number"] for pad in pads)
            occurrences = Counter()
            for pad in pads:
                pin = pad["number"]
                name = f"{ref}.{pin}"
                all_pads.setdefault(name,(pad["kind"],name))
                if totals[pin] > 1:
                    occurrences[pin] += 1
                    all_pads[f"{name}[{occurrences[pin]}]"] = pad["kind"],name

        def checked_thermal(value, base, zone_id):
            config = self.thermal(value,base)
            if config["mode"] == "thermal" and config["spoke_width_mm"]+1e-8 < limit:
                raise LibraryError(f"{zone_id}: ширина спицы меньше технологического минимума {limit:g} мм.")
            return config

        result = {}
        for key, row in self.records(rows,"Полигоны",200):
            key = identifier(key,"Имя полигона")
            net = choice(text(row.get("net"),"Цепь"),self.nets,"Цепь полигона")
            layer = choice(text(row.get("layer"),"Слой"),self.layers,"Слой полигона")
            if layer not in self.rule(net)["layers"]:
                raise LibraryError(f"{key}: слой запрещён правилом цепи.")
            priority = row.get("priority",0)
            if type(priority) is not int or not -1000 <= priority <= 1000:
                raise LibraryError(f"{key}: приоритет — целое число от -1000 до 1000.")
            preferred = checked_thermal(row.get("thermal",{}),default,key)
            defaults = {kind:preferred if kind != "via" else {**preferred,"mode":"solid"}
                        for kind in ZONE_CONTACT_KINDS}
            by_kind = {}
            for kind, value in self.records(row.get("thermal_by_kind",{}),"Подключения по типам",len(ZONE_CONTACT_KINDS)):
                choice(kind,ZONE_CONTACT_KINDS,"Тип контакта")
                defaults[kind] = checked_thermal(value,defaults[kind],key)
                by_kind[kind] = {field:defaults[kind][field] for field in value}
            overrides = {}
            values = list(self.records(row.get("connections",{}),"Подключения площадок",10000))
            for pad, _ in values:
                if pad not in all_pads:
                    raise LibraryError(f"{key}: площадка {pad} отсутствует.")
            for pad, value in sorted(values,key=lambda item:item[0] != all_pads[item[0]][1]):
                kind, logical = all_pads[pad]
                config = checked_thermal(value,defaults[kind] | overrides.get(logical,{}),key)
                overrides[pad] = {field:config[field] for field in value}
            via_overrides = {}
            for via, value in self.records(row.get("via_connections",{}),"Подключения переходов",20000):
                config = checked_thermal(value,defaults["via"],key)
                via_overrides[identifier(via,"Имя перехода")] = {field:config[field] for field in value}
            outline_mode = choice(row.get("outline_mode","manual"),("manual","board"),"Граница полигона")
            boundary = self.design["outline"] if outline_mode == "board" else profile(row.get("outline"))[0]
            offsets = {name:metric(row.get(name,0),name,0,30) for name in ZONE_OFFSETS}
            gaps = mapping(row.get("keepout_clearances_mm",{}),"Отступы от зон запрета")
            if len(gaps) > 96:
                raise LibraryError("Допускается до 96 отдельных отступов от зон запрета.")
            gaps = {identifier(name,"Зона запрета"):metric(gap,"Отступ от зоны запрета",0,30)
                    for name,gap in gaps.items()}
            point = row.get("region_point")
            result[key] = {"net":net,"layer":layer,"outline":boundary,"outline_mode":outline_mode,"priority":priority,
                           "region_point":xy(point,"Точка области") if point is not None else None,
                           "clearance_mm":metric(row.get("clearance_mm",0),"Зазор полигона",0,30),
                           **offsets,"keepout_clearances_mm":gaps,
                           "thermal":preferred,"connections":overrides,
                           "thermal_by_kind":by_kind,"via_connections":via_overrides,
                           "keep_islands":boolean(row.get("keep_islands",False),"Сохранять островки"),
                           "min_width_mm":metric(row.get("min_width_mm",limit),"Минимальная ширина заливки",0,30),
                           "corner_radius_mm":metric(row.get("corner_radius_mm",0),"Радиус скругления заливки",0,30),
                           "min_area_mm2":metric(row.get("min_area_mm2",.05),"Минимальная площадь",0,1e6)}
        return result

    @staticmethod
    def records(rows, name, limit):
        rows = mapping(rows, name)
        if len(rows) > limit:
            raise LibraryError(f"{name}: предел {limit} записей.")
        return ((key, mapping(row, name)) for key, row in rows.items())

    @staticmethod
    def checked_layers(rows):
        result = {}
        rows = items(rows, "Медные слои", 16)
        for index, row in enumerate(rows):
            row = mapping(row, "Медный слой")
            key = identifier(row.get("id"), "ID слоя")
            if key in result or key in SURFACES or key in (
                "outline", "drill", "drill_all", "drill_pth", "drill_npth", "airwires", "refs", "grid", "all"
            ):
                raise LibraryError(f"Недопустимый или повторяющийся слой {key}.")
            result[key] = {"id": key, "name": text(row.get("name", key), "Название слоя", 45),
                           "color": color(row.get("color", INNER_COLORS[index % len(INNER_COLORS)]))}
        if len(result) < 2 or list(result)[0] != "top" or list(result)[-1] != "bottom":
            raise LibraryError("Стек начинается слоем top и заканчивается слоем bottom.")
        return result

    def checked_rules(self, rows):
        result = []
        for row in items(rows, "Правила цепей", 1000):
            row = mapping(row, "Правило цепей")
            if not row or row.keys() - {"pattern", "class", "trace", "via", "layers"}:
                raise LibraryError("В правиле доступны pattern, class, trace, via и layers.")
            value = {name: text(row[name], name, 80) for name in ("pattern", "class", "trace", "via") if name in row}
            if "trace" in row:
                choice(value["trace"], self.design["trace_styles"], "Стиль дорожки")
            if "via" in row:
                choice(value["via"], self.design["via_styles"], "Стиль перехода")
            if "layers" in row:
                layers = items(row["layers"], "Разрешённые слои", 16)
                value["layers"] = [choice(text(layer, "Слой"), self.layers, "Слой") for layer in layers]
                if not layers:
                    raise LibraryError("Перечислите хотя бы один разрешённый слой.")
            result.append(value)
        return result

    def checked_component_clearances(self, rows):
        selectors = ("ref","mpn")
        values = ("inside_gap_mm","pad_clearance_mm")
        allowed = set(selectors+values)
        minimum = self.design["fabrication"]["min_copper_gap_mm"]
        result = []
        for row in items(rows,"Зазоры компонентов",1000):
            row = mapping(row,"Правило зазоров компонента")
            if row.keys()-allowed or not any(k in row for k in selectors) or not any(k in row for k in values):
                raise LibraryError("Укажите ref или mpn и inside_gap_mm или pad_clearance_mm.")
            settings = {k:text(row[k],k,80) for k in selectors if k in row}
            settings.update({k:metric(row[k],k,minimum,30) for k in values if k in row})
            result.append(settings)
        return result

    def rule(self, net):
        result = {"trace": "signal", "via": "standard", "layers": list(self.layers)}
        for row in self.design["rules"]:
            if ("class" not in row or row["class"].casefold() == self.nets[net]["class"].casefold()) and (
                "pattern" not in row or fnmatchcase(net.casefold(), row["pattern"].casefold())
            ):
                result.update({key: row[key] for key in result if key in row})
        return result

    def check_net_pads(self):
        available = {ref: {pad["number"] for pad in self.cards[ref]["footprint"]["pads"]}
                     for ref in self.components}
        result = {}
        for name, net in self.nets.items():
            for ref, pad in net["pads"]:
                if ref not in available or pad not in available[ref]:
                    raise LibraryError(f"Цепь {name}: площадка {ref}.{pad} отсутствует в библиотечном корпусе.")
                if (ref, pad) in result:
                    raise LibraryError(f"Площадка {ref}.{pad} повторяется в списке цепей.")
                result[ref, pad] = name
        return result

    def checked_placements(self, rows):
        locations = {}
        for ref, row in self.records(rows, "Размещения", 5000):
            if ref not in self.components:
                raise LibraryError(f"Компонент {ref} не импортирован из схемы.")
            x, y = xy([row.get("x"), row.get("y")], "Размещение")
            locations[ref] = {"x": x, "y": y, "rotation": rotation(row.get("rotation", 0)),
                              "side": choice(row.get("side", "top"), ("top", "bottom"), "Сторона корпуса")}
        return locations

    def placed_pads(self, locations):
        result = {}
        for ref, place in locations.items():
            footprint = self.cards[ref]["footprint"]["pads"]
            totals = Counter(pad["number"] for pad in footprint)
            counts = Counter()
            for pad in footprint:
                number = pad["number"]
                key = (ref, number)
                placed = {**placed_shape(place, pad), "ref": ref, "net": self.pad_nets.get(key),
                          "layers": list(self.layers) if pad["kind"] == "tht" else [place["side"]]}
                if totals[number] > 1:
                    counts[number] += 1
                    placed["occurrence"] = counts[number]
                    key = (*key, counts[number])
                result[key] = placed
        return result

    def checked_tracks(self, rows):
        result = {}
        for key, row in self.records(rows, "Дорожки", 30000):
            net = choice(text(row.get("net"), "Цепь"), self.nets, "Цепь дорожки")
            layer = choice(text(row.get("layer"), "Слой"), self.layers, "Слой дорожки")
            points, segments = [], []
            raw = items(row.get("points"), "Точки дорожки", 2000)
            widths = row.get("widths_mm")
            if widths is not None:
                widths = items(widths, "Ширины участков", 1999)
                if len(widths) != len(raw)-1:
                    raise LibraryError(f"{key}: widths_mm нужна одна ширина на каждый участок между точками.")
                widths = [None if w is None else metric(w, "Ширина участка", high=30) for w in widths]
            for index, point in enumerate(raw):
                if isinstance(point, dict):
                    ref = text(point.get("ref"), "Компонент").upper()
                    pin = text(point.get("number"), "Площадка")
                    pads = self.pads_by_number.get((ref, pin), ())
                    occurrence = point.get("occurrence", len(pads))
                    if "occurrence" in point and (type(occurrence) is not int or not 1 <= occurrence <= len(pads)):
                        raise LibraryError(f"Площадка {ref}.{pin}: нет экземпляра с указанным occurrence.")
                    pad = pads[occurrence-1] if pads else None
                    if pad is None or pad["net"] != net or layer not in pad["layers"]:
                        raise LibraryError(f"Площадка {ref}.{pin} недоступна на слое {layer} в цепи {net}.")
                    point = (pad["x"], pad["y"])
                coord = xy(point)
                if points and coord == points[-1]:
                    continue
                if points and widths is not None:
                    segments.append(widths[index-1])
                points.append(coord)
            if len(points) < 2:
                raise LibraryError(f"{key}: требуются две различные точки дорожки.")
            cfg = {"net": net, "layer": layer, "points": points}
            if "style" in row:
                cfg["style"] = choice(text(row["style"], "Стиль"), self.design["trace_styles"], "Стиль дорожки")
            if "width_mm" in row:
                cfg["width_mm"] = metric(row["width_mm"], "Ширина дорожки", high=30)
            if widths is not None:
                cfg["widths_mm"] = segments
            result[identifier(key, "Имя дорожки")] = cfg
        return result

    def checked_vias(self, rows):
        result = {}
        for key, row in self.records(rows, "Переходы", 20000):
            net = choice(text(row.get("net"), "Цепь"), self.nets, "Цепь перехода")
            cfg = {"net": net, "at": xy(row.get("at"))}
            if "style" in row:
                cfg["style"] = choice(text(row["style"], "Стиль"), self.design["via_styles"], "Стиль перехода")
            result[identifier(key, "Имя перехода")] = cfg
        return result

    def track_style(self, track):
        style = track.get("style") or self.rule(track["net"])["trace"]
        value = self.design["trace_styles"][style]
        return dict(value, width_mm=track.get("width_mm", value["width_mm"]))

    def track_segments(self, track):
        width = self.track_style(track)["width_mm"]
        points = track["points"]
        widths = track.get("widths_mm", [None]*(len(points)-1))
        return ((a, b, width if local is None else local)
                for a, b, local in zip(points, points[1:], widths))

    def via_style(self, via):
        return self.design["via_styles"][via.get("style") or self.rule(via["net"])["via"]]

    def via_tented(self, via, side):
        value = self.via_style(via)["tented"]
        return value[side] if isinstance(value,dict) else value

    def bounds(self):
        xs, ys = zip(*self.design["outline"])
        return min(xs), min(ys), max(xs), max(ys)
