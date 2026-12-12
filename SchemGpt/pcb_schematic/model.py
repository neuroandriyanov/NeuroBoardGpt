from collections import defaultdict
from math import isfinite
import re

from LibGpt.pcb_library.geometry import LibraryError


PAPER = {"A1": (594, 841), "A2": (420, 594), "A3": (297, 420), "A4": (210, 297)}
ESKD_STAMPS = ("eskd_auto", "eskd_1", "eskd_2a")
STAMPS = (*ESKD_STAMPS, "standard", "compact", "none")
PORTS = ("label", "input", "output", "bidirectional", "power", "ground")
GRID = 0.5
SYMBOL_SCALE = 0.5
MAX_COMPONENTS = 5000
MAX_NETS = 10000


def blank():
    return {"stamp": "eskd_auto", "drawing_number": "", "author": "", "revision_mark": "",
            "sheets": [{"id": "main", "title": "Лист 1", "format": "A4", "orientation": "portrait"}],
            "components": [], "nets": [], "no_connect": [], "notes": []}


def size(sheet):
    w, h = PAPER[sheet["format"]]
    return (h, w) if sheet["orientation"] == "landscape" else (w, h)


def sheet_style(sheet, default, index=0):
    style = sheet.get("stamp", default)
    if style == "eskd_auto":
        return "eskd_1" if index == 0 else "eskd_2a"
    return style


def drawing_area(sheet, style):
    w, h = size(sheet)
    return (20, 5, w-5, h-5) if style in ESKD_STAMPS else (11, 7, w-7, h-7)


def stamp_area(sheet, style):
    dimensions = {"eskd_1": (185, 55), "eskd_2a": (185, 15), "standard": (106, 22), "compact": (73, 14)}
    if style == "none":
        return None
    _, _, right, bottom = drawing_area(sheet, style)
    width, height = dimensions[style]
    return right-width, bottom-height, right, bottom


def text(value, field, limit=100, optional=False):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise LibraryError(f"{field}: ожидается строка до {limit} символов.")
    value = value.strip()
    if not value and not optional:
        raise LibraryError(f"{field}: поле обязательно.")
    return value


def mapping(value, field):
    if not isinstance(value, dict):
        raise LibraryError(f"{field}: ожидается объект.")
    return value


def items(value, field, limit):
    if not isinstance(value, list) or len(value) > limit:
        raise LibraryError(f"{field}: ожидается массив до {limit} записей.")
    return value


def choice(value, choices, field):
    if value not in choices:
        raise LibraryError(f"{field}: недопустимое значение.")
    return value


def number(value, field, low, high):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not low <= value <= high or not isfinite(value):
        raise LibraryError(f"{field}: ожидается число от {low:g} до {high:g}.")
    return value


def snap(value):
    return round(value / GRID) * GRID


def point(value, sheet):
    pair = items(value, "Точка", 2)
    if len(pair) != 2:
        raise LibraryError("Точка задаётся координатами [x, y].")
    w, h = size(sheet)
    x = number(pair[0], "X", 12, w-8)
    y = number(pair[1], "Y", 8, h-8)
    if any(abs(v-snap(v)) > 1e-8 for v in (x, y)):
        raise LibraryError(f"Координаты должны лежать на сетке {GRID:g} мм.")
    return snap(x), snap(y)


def identifier(value, field):
    value = text(value, field, 32)
    if not re.fullmatch(r"[a-zA-Z0-9_\-]+", value):
        raise LibraryError(f"{field}: используйте латинские буквы, цифры, дефис и подчёркивание.")
    return value


def unit_symbols(card):
    symbol = card["design"]["symbol"]
    return {unit["id"]: unit for unit in symbol["units"]} if "units" in symbol else {"1": symbol}


def transform(placement, x, y, snapped=False):
    x *= -SYMBOL_SCALE if placement["mirror"] else SYMBOL_SCALE
    y *= -SYMBOL_SCALE
    dx, dy = {0: (x, y), 90: (-y, x), 180: (-x, -y), 270: (y, -x)}[placement["rotation"]]
    dx, dy = (snap(dx), snap(dy)) if snapped else (dx, dy)
    return round(placement["x"] + dx, 6), round(placement["y"] + dy, 6)


def on_segment(p, a, b):
    return (a[0] == b[0] == p[0] and min(a[1], b[1]) <= p[1] <= max(a[1], b[1])) or (
            a[1] == b[1] == p[1] and min(a[0], b[0]) <= p[0] <= max(a[0], b[0]))


def intersections(a, b, c, d):
    if (a[1] == b[1]) == (c[1] == d[1]):
        return sorted({p for p in (a, b, c, d) if on_segment(p,a,b) and on_segment(p,c,d)})
    p = (c[0], a[1]) if a[1] == b[1] else (a[0], c[1])
    return [p] if on_segment(p,a,b) and on_segment(p,c,d) else []


def net_classes():
    return [{"id": name, "label": label} for name, label in
            (("signal", "Сигнал"), ("power", "Питание"), ("ground", "Земля"),
             ("analog", "Аналоговая"), ("clock", "Тактовая"), ("differential", "Дифференциальная"))]


class Document:
    """Validated input and derived geometry. Physical nets come from pin anchors."""

    def __init__(self, raw, cards):
        raw = mapping(raw, "Схема")
        self.cards = cards
        self.sheets, self.components, self.pins, self.units = {}, {}, {}, []
        self.nets, self.notes = [], []
        self.segments, self.ports, self.junctions, self.bridges = (defaultdict(list) for _ in range(4))
        self.junction_nets = defaultdict(dict)
        self.problems = []
        self.pin_nets = {}
        stamp = choice(raw.get("stamp", "standard"), STAMPS, "Штамп")
        for row in items(raw.get("sheets"), "Листы", 64):
            row = mapping(row, "Лист")
            key = identifier(row.get("id"), "Идентификатор листа")
            if key in self.sheets:
                raise LibraryError(f"Лист {key} повторяется.")
            sheet = {"id": key, "title": text(row.get("title"), "Название листа"),
                     "format": choice(row.get("format", "A4"), PAPER, "Формат"),
                     "orientation": choice(row.get("orientation", "landscape"), ("portrait", "landscape"), "Ориентация")}
            if "stamp" in row:
                sheet["stamp"] = choice(row["stamp"], STAMPS, "Штамп листа")
            if sheet["format"] == "A4" and sheet["orientation"] != "portrait" and sheet_style(sheet, stamp) in ESKD_STAMPS:
                raise LibraryError("Для листа А4 с основной надписью ЕСКД выберите книжную ориентацию.")
            self.sheets[key] = sheet
        if not self.sheets:
            raise LibraryError("Добавьте хотя бы один лист.")
        for row in items(raw.get("components", []), "Компоненты", MAX_COMPONENTS):
            self.add_component(mapping(row, "Компонент"))
        self.no_connect = {}
        for anchor in items(raw.get("no_connect", []), "Свободные выводы", 8000):
            key = self.pin_key(anchor)
            self.no_connect[key[:1]+key[2:]] = self.anchor(key)
        names = set()
        for row in items(raw.get("nets", []), "Цепи", MAX_NETS):
            row = mapping(row, "Цепь")
            name = text(row.get("name"), "Имя цепи", 48)
            if name.casefold() in names:
                raise LibraryError(f"Имя цепи {name} повторяется.")
            names.add(name.casefold())
            self.add_net(name, row)
        for row in items(raw.get("notes", []), "Пометки", 300):
            row = mapping(row, "Пометка")
            sheet = self.sheet_id(row)
            xy = point(row.get("at"), self.sheets[sheet])
            self.notes.append({"sheet": sheet, "at": list(xy), "text": text(row.get("text"), "Текст пометки", 120)})
        self.finish(stamp)
        self.design = {"stamp": stamp, "drawing_number": text(raw.get("drawing_number", ""), "Обозначение", 32, True),
                       "author": text(raw.get("author", ""), "Автор", 40, True),
                       "revision_mark": text(raw.get("revision_mark", ""), "Редакция", 12, True),
                       "sheets": list(self.sheets.values()), "components": list(self.components.values()),
                       "nets": [net["design"] for net in self.nets], "no_connect": list(self.no_connect.values()), "notes": self.notes}

    def sheet_id(self, row):
        key = identifier(row.get("sheet"), "Лист")
        if key not in self.sheets:
            raise LibraryError(f"Лист {key} отсутствует.")
        return key

    def add_component(self, row):
        ref = text(row.get("ref"), "Поз. обозначение", 24).upper()
        if not re.fullmatch(r"[A-ZА-Я]+[1-9][0-9]*", ref) or ref in self.components:
            raise LibraryError(f"Поз. обозначение {ref} повторяется или записано неверно.")
        if ref not in self.cards:
            raise LibraryError(f"Для {ref} отсутствует карточка библиотеки.")
        card = self.cards[ref]
        if not card["design"]["symbol"]:
            raise LibraryError(f"У компонента {ref} отсутствует УГО.")
        raw_units = mapping(row.get("units"), "Размещения секций")
        symbols = unit_symbols(card)
        if not raw_units or raw_units.keys() - symbols.keys():
            raise LibraryError(f"{ref}: доступные секции {', '.join(symbols)}.")
        component = {"ref": ref, "card_id": card["id"], "card_revision": card["revision"],
                     "value": text(row.get("value", card["design"]["mpn"]), "Номинал или маркировка", 48, True), "units": {}}
        self.components[ref] = component
        missing = symbols.keys()-raw_units.keys()
        if missing:
            self.issue("warning", f"{ref}: секции {', '.join(sorted(missing))} не размещены.")
        for unit_id, unit in raw_units.items():
            unit = mapping(unit, "Секция")
            sheet = self.sheet_id(unit)
            x, y = point([unit.get("x"), unit.get("y")], self.sheets[sheet])
            mirror = unit.get("mirror", False)
            if not isinstance(mirror, bool):
                raise LibraryError("Зеркалирование задаётся логическим значением.")
            placement = {"sheet": sheet, "x": x, "y": y, "mirror": mirror,
                         "rotation": choice(unit.get("rotation", 0), (0, 90, 180, 270), "Поворот")}
            component["units"][unit_id] = placement
            symbol = symbols[unit_id]
            self.units.append((ref, unit_id, placement, symbol, len(symbols)>1))
            locations = set()
            for p in symbol["pins"]:
                xy = transform(placement, p["x"], p["y"], snapped=True)
                if xy in locations:
                    raise LibraryError(f"{ref}.{unit_id}: выводы совпали после привязки к сетке.")
                locations.add(xy)
                self.pins[(ref, unit_id, p["number"])] = {"sheet": sheet, "at": xy, **p}

    def pin_key(self, anchor):
        anchor = mapping(anchor, "Привязка вывода")
        ref = text(anchor.get("ref"), "Элемент", 24).upper()
        pin = text(anchor.get("pin"), "Вывод", 32)
        units = self.components.get(ref, {}).get("units", {})
        unit = anchor.get("unit")
        if unit is None and len(units) == 1:
            unit = next(iter(units))
        unit = identifier(unit, "Секция")
        key = (ref, unit, pin)
        if key not in self.pins:
            raise LibraryError(f"Вывод {ref}.{unit}:{pin} отсутствует.")
        return key

    @staticmethod
    def anchor(key):
        return dict(zip(("ref", "unit", "pin"), key))

    def resolve(self, anchor, sheet, net):
        if not isinstance(anchor, dict):
            p = point(anchor, self.sheets[sheet])
            return p, list(p)
        key = self.pin_key(anchor)
        pin = self.pins[key]
        if pin["sheet"] != sheet:
            raise LibraryError(f"Вывод {key[0]}:{key[2]} находится на другом листе.")
        physical = key[0], key[2]
        other = self.pin_nets.get(physical)
        if physical in self.no_connect or pin["electrical"] == "no_connect":
            raise LibraryError(f"Вывод {key[0]}:{key[2]} отмечен как свободный.")
        if other is not None and other != net["name"]:
            raise LibraryError(f"Вывод {key[0]}:{key[2]} принадлежит двум цепям.")
        self.pin_nets[physical] = net["name"]
        net["pins"].add(physical)
        net["anchors"].add((sheet, pin["at"]))
        net["used_keys"].add(key)
        return pin["at"], self.anchor(key)

    def add_net(self, name, row):
        kind = identifier(row.get("class", "signal"), "Класс цепи")
        net = {"name": name, "class": kind, "pins": set(), "anchors": set(), "used_keys": set(),
               "segments": [], "ports": []}
        design = {"name": name, "class": kind, "wires": [], "ports": []}
        for branch in items(row.get("wires", []), "Провода", 3000):
            branch = mapping(branch, "Провод")
            sheet = self.sheet_id(branch)
            points = [self.resolve(p, sheet, net) for p in items(branch.get("points"), "Точки провода", 500)]
            if len(points) < 2:
                raise LibraryError(f"{name}: у провода должно быть не менее двух точек.")
            for (a, _), (b, _) in zip(points, points[1:]):
                if a == b or (a[0] != b[0] and a[1] != b[1]):
                    raise LibraryError(f"{name}: провод {a} → {b} должен быть отрезком сетки по одной оси.")
            points = [points[0],*(node for before,node,after in zip(points,points[1:],points[2:])
                                 if isinstance(node[1],dict) or not on_segment(node[0],before[0],after[0])),points[-1]]
            for (a,_),(b,_) in zip(points,points[1:]):
                segment = {"name": name, "class": kind, "sheet": sheet, "a": a, "b": b, "hops": []}
                self.segments[sheet].append(segment)
                net["segments"].append(segment)
            design["wires"].append({"sheet": sheet, "points": [value for _, value in points]})
        for port in items(row.get("ports", []), "Порты", 2000):
            port = mapping(port, "Порт")
            sheet = self.sheet_id(port)
            xy, at = self.resolve(port.get("at"), sheet, net)
            port = {"sheet": sheet, "at": at, "kind": choice(port.get("kind", "label"), PORTS, "Вид порта"),
                    "direction": choice(port.get("direction", "right"), ("left", "right", "up", "down"), "Направление порта")}
            design["ports"].append(port)
            rendered = dict(port, name=name, xy=xy)
            self.ports[sheet].append(rendered)
            net["ports"].append(rendered)
        if not design["wires"] and not design["ports"]:
            raise LibraryError(f"Цепь {name} не содержит проводов или портов.")
        net["design"] = design
        self.nets.append(net)

    def issue(self, level, message):
        self.problems.append({"level": level, "message": message})

    def finish(self, stamp):
        self.check_geometry(stamp)
        known = {key for net in self.nets for key in net["used_keys"]}
        seen = set()
        for key, pin in self.pins.items():
            physical = key[0], key[2]
            location = pin["sheet"],pin["at"]
            if location in seen:
                self.issue("error", f"{pin['sheet']}: совпадают точки подключения в {pin['at']}.")
            seen.add(location)
            if physical not in self.pin_nets and physical not in self.no_connect and pin["electrical"] != "no_connect":
                self.issue("warning", f"{key[0]}.{key[1]}: вывод {key[2]} ({pin['name']}) свободен.")
        for net in self.nets:
            self.check_net(net)
        for sheet in self.sheets:
            segments = self.segments[sheet]
            ports = self.ports[sheet]
            for port in ports:
                if any(seg["name"] != port["name"] and on_segment(port["xy"], seg["a"], seg["b"]) for seg in segments):
                    self.issue("error", f"{sheet}: порт {port['name']} касается другой цепи.")
            port_locations = defaultdict(set)
            for port in ports:
                port_locations[port["xy"]].add(port["name"])
            if any(len(names) > 1 for names in port_locations.values()):
                self.issue("error", f"{sheet}: совпадают порты разных цепей.")
            for key, pin in self.pins.items():
                if pin["sheet"] != sheet:
                    continue
                xy = pin["at"]
                expected = self.pin_nets.get((key[0],key[2])) if key in known else None
                hits = {seg["name"] for seg in segments if on_segment(xy, seg["a"], seg["b"])} | port_locations[xy]
                if hits - {expected}:
                    self.issue("error", f"{sheet}: касание вывода {key[0]}.{key[1]}:{key[2]} без корректной привязки.")

    def check_geometry(self, stamp):
        symbol_bounds = defaultdict(list)
        areas = {}
        for index,(key,sheet) in enumerate(self.sheets.items()):
            style = sheet_style(sheet,stamp,index)
            areas[key] = drawing_area(sheet,style),stamp_area(sheet,style)
        for ref, unit, placement, symbol, _ in self.units:
            sheet_id = placement["sheet"]
            (left,top,right,bottom), block = areas[sheet_id]
            shape = [transform(placement,*p) for path in symbol["graphics"] for p in path["points"]]
            pin_points = [self.pins[(ref,unit,p["number"])]["at"] for p in symbol["pins"]]
            if any(not (left <= x <= right and top <= y <= bottom) for x,y in shape+pin_points):
                self.issue("error", f"{sheet_id}: {ref}.{unit} выходит за рамку.")
            if block and any(x > block[0] and y > block[1] for x,y in shape+pin_points):
                self.issue("warning", f"{sheet_id}: {ref}.{unit} попадает в область штампа.")
            if not shape:
                continue
            a,b = zip(*shape)
            bounds = min(a),min(b),max(a),max(b)
            symbol_bounds[sheet_id].append((ref,unit,bounds))
        for sheet, symbols in symbol_bounds.items():
            for index,(ref,unit,(l,t,r,b)) in enumerate(symbols):
                for other, other_unit, (ol,ot,orr,ob) in symbols[:index]:
                    if max(l,ol) < min(r,orr) and max(t,ot) < min(b,ob):
                        self.issue("warning", f"{sheet}: корпуса УГО {ref}.{unit} и {other}.{other_unit} перекрываются.")
                if l == r or t == b:
                    continue
                for seg in self.segments[sheet]:
                    a,c = seg["a"],seg["b"]
                    if (a[1]==c[1] and t < a[1] < b and max(l,min(a[0],c[0])) < min(r,max(a[0],c[0]))) or (
                        a[0]==c[0] and l < a[0] < r and max(t,min(a[1],c[1])) < min(b,max(a[1],c[1]))):
                        self.issue("warning", f"{sheet}: провод {seg['name']} проходит через УГО {ref}.{unit}.")
        for sheet, segments in self.segments.items():
            (left,top,right,bottom),block = areas[sheet]
            for index, first in enumerate(segments):
                endpoints = (first["a"],first["b"])
                if any(not (left <= x <= right and top <= y <= bottom) for x,y in endpoints):
                    self.issue("error", f"{sheet}: провод {first['name']} выходит за рамку.")
                if block and any(x > block[0] and y > block[1] for x,y in endpoints):
                    self.issue("warning", f"{sheet}: провод {first['name']} попадает в область штампа.")
                for second in segments[:index]:
                    a,b,c,d = first["a"],first["b"],second["a"],second["b"]
                    if first["name"] == second["name"]:
                        continue
                    cross = intersections(a,b,c,d)
                    if not cross:
                        continue
                    if len(cross) != 1 or cross[0] in (a,b,c,d):
                        self.issue("error", f"{sheet}: проводники {first['name']} и {second['name']} касаются или накладываются.")
                        continue
                    horizontal = first if a[1] == b[1] else second
                    horizontal["hops"].append(cross[0])
                    self.bridges[sheet].append(cross[0])

    def check_net(self, net):
        graph = defaultdict(set)
        segments = net["segments"]
        ports = {(p["sheet"], p["xy"]) for p in net["ports"]}
        split = [{seg["a"],seg["b"]} for seg in segments]
        for i, seg in enumerate(segments):
            sheet,a,b = seg["sheet"],seg["a"],seg["b"]
            split[i].update(p for s,p in ports | net["anchors"] if s == sheet and on_segment(p,a,b))
            for j, other in enumerate(segments[:i]):
                if sheet == other["sheet"]:
                    crosses = intersections(a,b,other["a"],other["b"])
                    split[i].update(crosses)
                    split[j].update(crosses)
        for seg, points in zip(segments, split):
            path = [(seg["sheet"], p) for p in sorted(points)]
            for a,b in zip(path,path[1:]):
                graph[a].add(b)
                graph[b].add(a)
        for port in ports:
            if port not in graph and port not in net["anchors"]:
                self.issue("error", f"{port[0]}: порт {net['name']} не привязан к проводу или выводу.")
            graph[port]
        for node, links in graph.items():
            if len(links) >= 3:
                self.junctions[node[0]].append(node[1])
                self.junction_nets[node[0]][node[1]] = net["name"]
            if len(links) == 1 and node not in ports and node not in net["anchors"]:
                self.issue("error", f"{node[0]}: свободный конец цепи {net['name']} в точке {node[1]}.")
        vertices = set(graph)
        islands = []
        while vertices:
            island = set()
            pending = [min(vertices)]
            while pending:
                node = pending.pop()
                if node in vertices:
                    vertices.remove(node)
                    island.add(node)
                    pending.extend(graph[node])
            islands.append(island)
        if len(islands) > 1 and any(not island & ports for island in islands):
            self.issue("error", f"{net['name']}: раздельные участки должны быть связаны одноимёнными портами.")
        if len(net["pins"]) < 2:
            self.issue("warning", f"{net['name']}: менее двух подключённых физических выводов.")

    def pin_positions(self, sheet=None):
        return [{**self.anchor(key), "sheet": pin["sheet"], "at": pin["at"], "name": pin["name"],
                 "electrical": pin["electrical"], "net": self.pin_nets.get((key[0],key[2]))}
                for key,pin in self.pins.items() if sheet is None or pin["sheet"] == sheet]

    def layout(self):
        return {sheet:{"crossings":sorted(set(self.bridges[sheet])),"junctions":sorted(set(self.junctions[sheet]))}
                for sheet in self.sheets}
