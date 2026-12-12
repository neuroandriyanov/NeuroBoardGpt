from collections import defaultdict, deque
from hashlib import sha256
from math import isfinite
from os import link, name as platform
from pathlib import Path
import re
from shutil import copyfile
from tempfile import TemporaryDirectory

from LibGpt.pcb_library.geometry import LibraryError

from .checks import drill_data
from .model import xy
from .zones import zone_summary


RESOLUTION = 1_000_000
MAX_FILE_BYTES = 64 * 1024 * 1024
UNIT_MM = {"mm": 1, "cm": 10, "um": .001, "mil": .0254, "in": 25.4, "inch": 25.4}


def quoted(value):
    if any(ord(char) < 32 for char in value):
        raise LibraryError("Имя Specctra содержит управляющий символ.")
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


def length(value):
    formatted = f"{value:.7f}".rstrip("0").rstrip(".")
    return "0" if formatted == "-0" else formatted


def coordinates(points):
    return " ".join(length(v) for point in points for v in point)


def polygon(layer, points):
    return f"(polygon {quoted(layer)} 0 {coordinates((*points, points[0]))})"


def path(layer, width, points):
    return f"(path {quoted(layer)} {length(width)} {coordinates(points)})"


def via_name(style):
    return f"via_{style}"


def route_classes(board):
    fab = board.design["fabrication"]
    # Edge and hole distances are independent constraints, not copper-to-copper gaps.
    gap = fab["min_copper_gap_mm"]
    groups = defaultdict(list)
    for net in board.nets:
        rule = board.rule(net)
        style = board.design["trace_styles"][rule["trace"]]
        groups[max(style["width_mm"], fab["min_trace_width_mm"]), max(style["clearance_mm"], gap), rule["via"]].append(net)
    return [(f"route_{index}", nets, width, clearance, via_name(via))
            for index, ((width, clearance, via), nets) in enumerate(groups.items(), 1)]


def library_and_placement(board):
    images, placements = [], []
    stacks = {}
    pins = defaultdict(list)
    repeated = False
    for ref, place in board.design["placements"].items():
        image = f"image_{ref}"
        side = "back" if place["side"] == "bottom" else "front"
        placements.append(f"    (component {quoted(image)} (place {quoted(ref)} {length(place['x'])} "
                          f"{length(place['y'])} {side} {length(place['rotation'])}))")
        images.append(f"    (image {quoted(image)}")
        pads = board.cards[ref]["footprint"]["pads"]
        numbers = {pad["number"] for pad in pads}
        used = set()
        for index, pad in enumerate(pads, 1):
            number = pin = pad["number"]
            if number in used:
                repeated = True
                pin = f"__land{index}"
                while pin in numbers:
                    pin += "_"
            used.add(number)
            layers = tuple(board.layers) if pad["kind"] == "tht" else ("top",)
            key = pad["shape"], pad["width"], pad["height"], layers
            stack = stacks.setdefault(key, f"pad_{len(stacks)+1}")
            angle = pad.get("angle_deg", 0)
            rotate = f" (rotate {length(angle)})" if angle and pad["shape"] != "circle" else ""
            images.append(f"      (pin {quoted(stack)}{rotate} {quoted(pin)} {length(pad['x'])} {length(pad['y'])})")
            net = board.pad_nets.get((ref, number))
            if net is not None:
                pins[net].append(f"{ref}-{pin}")
        images.append("    )")
    for (shape, width, height, layers), name in stacks.items():
        images.append(f"    (padstack {quoted(name)}")
        for layer in layers:
            if shape == "circle":
                geometry = f"(circle {quoted(layer)} {length(width)})"
            else:
                geometry = f"(rect {quoted(layer)} {coordinates(((-width/2, -height/2), (width/2, height/2)))})"
            images.append(f"      (shape {geometry})")
        images.append("      (attach off))")
    for style, size in board.design["via_styles"].items():
        images.append(f"    (padstack {quoted(via_name(style))}")
        for layer in board.layers:
            images.append(f"      (shape (circle {quoted(layer)} {length(size['diameter_mm'])}))")
        images.append("      (attach off))")
    return images, placements, pins, repeated


def obstacles(board):
    result, selective = [], False
    for ring in board.cutouts.values():
        result.append(f"    (keepout {polygon('signal', ring)})")
    for _, _, _, (start, end), diameter, plated in drill_data(board):
        if plated:
            continue
        if start == end:
            shape = f"(circle signal {length(diameter)} {coordinates((start,))})"
        else:
            shape = path("signal", diameter, (start, end))
        result.append(f"    (keepout {shape} (property (pcb_gpt_clearance {length(board.design['fabrication']['min_hole_copper_gap_mm'])})))")
    for name, row in board.design["keepouts"].items():
        kinds = []
        affected = []
        for kind in ("track", "via"):
            forbidden = [board.copper_forbidden(name, kind, net) for net in board.nets]
            if any(forbidden):
                kinds.append(kind)
                affected = [net for net, blocked in zip(board.nets, forbidden) if blocked]
                selective |= not all(forbidden)
        if kinds:
            descriptor = {("track",): "wire_keepout", ("via",): "via_keepout", ("track", "via"): "keepout"}[tuple(kinds)]
            scope = ""
            if len(affected) != len(board.nets):
                scope = " (pcb_gpt_nets " + " ".join(quoted(net) for net in affected) + ")"
            roles = " ".join(quoted(kind) for kind in row.get("kinds", ["pad", "track", "via", "zone"]))
            properties = f" (property (pcb_gpt_id {quoted(name)}) (pcb_gpt_clearance 0) (pcb_gpt_kinds {roles}){scope})"
            for layer in row.get("layers",("signal",)):
                result.append(f"    ({descriptor} {polygon(layer,row['outline'])}{properties})")
    for zone in zone_summary(board, with_rings=True).values():
        layer = zone["layer"]
        for island in zone.get("rings", ()):
            windows = "".join(f" (window {polygon(layer, ring)})" for ring in island["holes"])
            result.append(f"    (plane {quoted(zone['net'])} {polygon(layer, island['outer'])}{windows})")
    return result, selective


def routed_paths(board, track):
    segment_points, previous_width = [], None
    for start, end, width in board.track_segments(track):
        if width != previous_width:
            if segment_points:
                yield path(track["layer"], previous_width, segment_points)
            segment_points = [start]
        segment_points.append(end)
        previous_width = width
    if segment_points:
        yield path(track["layer"], previous_width, segment_points)


def export_design(board, name):
    design = board.design
    unplaced = sorted(board.components.keys() - design["placements"].keys())
    if unplaced:
        raise LibraryError(f"Перед экспортом DSN разместите все компоненты. Осталось {len(unplaced)}: "
                           + ", ".join(unplaced[:8]))
    images, placement, pins, repeated = library_and_placement(board)
    exclusions, selective = obstacles(board)
    classes = route_classes(board)
    signal = design["trace_styles"]["signal"]
    grid = length(design["grid_mm"])
    boundaries = [path("pcb", 0, (*ring, ring[0])) for ring in (design["outline"], *board.cutouts.values())]
    stack_ids = " ".join(quoted(via_name(style)) for style in design["via_styles"])
    dsn = [f"(pcb {quoted(name)}", '  (parser (string_quote ") (space_in_quoted_tokens on))',
           f"  (resolution mm {RESOLUTION})", "  (unit mm)", "  (structure"]
    dsn.extend(f"    (layer {quoted(layer)} (type signal) (property (index {index})))"
               for index, layer in enumerate(board.layers))
    dsn.extend([f"    (boundary {' '.join(boundaries)})", f"    (via {stack_ids})",
                f"    (property (pcb_gpt_copper_edge {length(design['fabrication']['min_copper_to_board_edge_mm'])}))",
                f"    (grid wire {grid})", f"    (grid via {grid})",
                f"    (rule (width {length(signal['width_mm'])}) "
                f"(clearance {length(design['fabrication']['min_copper_gap_mm'])}))",
                *exclusions, "  )", "  (placement", *placement, "  )", "  (library", *images, "  )", "  (network"])
    for net in board.nets:
        values = " ".join(quoted(pin) for pin in pins[net])
        dsn.append(f"    (net {quoted(net)} (pins {values}))")
    do = ["# PcbGpt routing rules", "unit mm", f"grid wire {grid}", f"grid via {grid}", "bestsave off"]
    for group, nets, width, clearance, via in classes:
        names = " ".join(quoted(net) for net in nets)
        rule = f"(width {length(width)}) (clearance {length(clearance)})"
        circuit = f"(use_via {quoted(via)})"
        dsn.append(f"    (class {group} {names} (circuit {circuit}) (rule {rule}))")
        do.extend((f"define (class {group} {names})", f"circuit class {group} {circuit}", f"rule class {group} {rule}"))
    do.extend(("select all nets", "route 20"))
    dsn.extend(("  )", "  (wiring"))
    for track in design["tracks"].values():
        net = quoted(track["net"])
        dsn.extend(f"    (wire {geometry} (net {net}) (type route))" for geometry in routed_paths(board, track))
    for via in design["vias"].values():
        style = via["style"] if "style" in via else board.rule(via["net"])["via"]
        dsn.append(f"    (via {quoted(via_name(style))} {coordinates((via['at'],))} (net {quoted(via['net'])}) (type route))")
    dsn.extend(("  )", ")"))

    warnings = []
    if selective:
        warnings.append("Выборочные зоны и отдельные зазоры переданы свойствами pcb_gpt_*; RoutePCB учитывает их, другие трассировщики могут применять зоны ко всем цепям.")
    if repeated:
        warnings.append("Площадки с повторяющимся номером представлены отдельными контактами той же цепи.")
    if board.component_clearances or any(board.rule(net)["layers"] != list(board.layers) for net in board.nets):
        warnings.append("Локальные зазоры компонентов и ограничения слоёв цепей проверяются при импорте SES в PcbGpt.")
    return ("\n".join(dsn) + "\n").encode("utf-8"), ("\n".join(do) + "\n").encode("utf-8"), warnings


def write_design_pair(target, dsn, do, overwrite):
    # Publish the DSN last so a new job always has its companion rules file.
    do_target = target.with_suffix(".do")
    if any(file.exists() and (not overwrite or not file.is_file()) for file in (target, do_target)):
        raise LibraryError("Файл DSN или DO уже существует. Выберите другое имя или разрешите перезапись.")
    with TemporaryDirectory(prefix=".specctra-", dir=target.parent) as temp:
        staging = Path(temp)
        dsn_file, do_file = staging / "board.dsn", staging / "board.do"
        backup = staging / "previous.do"
        dsn_file.write_bytes(dsn)
        do_file.write_bytes(do)
        if overwrite and do_target.exists():
            copyfile(do_target, backup)
        publish(do_file, do_target, overwrite)
        try:
            publish(dsn_file, target, overwrite)
        except OSError:
            if backup.exists():
                backup.replace(do_target)
            else:
                do_target.unlink()
            raise
    return do_target


def publish(staged, target, overwrite):
    if overwrite:
        staged.replace(target)
    elif platform == "nt":
        staged.rename(target)
    else:
        link(staged, target)


def read_quoted(text, start):
    delimiter = text[start]
    value = []
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == delimiter:
            return "".join(value), index + 1
        if char == "\\" and index + 1 < len(text) and text[index + 1] in (delimiter, "\\"):
            index += 1
            char = text[index]
        value.append(char)
        index += 1
    raise LibraryError("В SES есть незакрытая строка.")


WHITESPACE = re.compile(r"\s+")
ATOM = re.compile(r"[^\s()]+")


def parse(text):
    stack = [[]]
    index, tokens = 0, 0
    while index < len(text):
        char = text[index]
        if char.isspace():
            index = WHITESPACE.match(text, index).end()
            continue
        if char in ";#":
            end = text.find("\n", index)
            index = len(text) if end < 0 else end + 1
            continue
        tokens += 1
        if tokens > 2_000_000:
            raise LibraryError("В SES слишком много элементов.")
        if char == "(":
            if len(stack) >= 64:
                raise LibraryError("В SES слишком глубокая вложенность.")
            expression = []
            stack[-1].append(expression)
            stack.append(expression)
            index += 1
        elif char == ")":
            if len(stack) == 1:
                raise LibraryError("В SES лишняя закрывающая скобка.")
            stack.pop()
            index += 1
        else:
            parent = stack[-1]
            if char in ('"', "'") and head(parent) != "string_quote":
                token, index = read_quoted(text, index)
            else:
                match = ATOM.match(text, index)
                token, index = match.group(), match.end()
            parent.append(token)
    if len(stack) != 1 or len(stack[0]) != 1 or head(stack[0][0]) != "session":
        raise LibraryError("Ожидается одно закрытое выражение (session …).")
    return stack[0][0]


def head(node):
    return node[0].lower() if isinstance(node, list) and node and isinstance(node[0], str) else ""


def children(parent, name):
    return (node for node in parent[1:] if head(node) == name)


def child(parent, name):
    matches = list(children(parent, name))
    if len(matches) > 1:
        raise LibraryError(f"В SES повторяется секция {name}.")
    return matches[0] if matches else []


def atoms(node):
    return [value for value in node[1:] if isinstance(value, str)]


def number(value):
    try:
        result = float(value.replace(",", "."))
    except ValueError as exc:
        raise LibraryError(f"Недопустимое число в SES: {value[:40]}.") from exc
    if not isfinite(result):
        raise LibraryError("Числа SES должны быть конечными.")
    return result


def scale(section, fallback=None):
    resolution = atoms(child(section, "resolution"))
    unit = atoms(child(section, "unit"))
    if not resolution and not unit:
        if fallback is not None:
            return fallback
        raise LibraryError("Не указаны единицы и разрешение SES.")
    if resolution:
        if len(resolution) != 2:
            raise LibraryError("SES resolution задаёт единицу и масштаб.")
        name, factor = resolution[0], number(resolution[1])
    else:
        if len(unit) != 1:
            raise LibraryError("SES unit задаёт одну единицу измерения.")
        name, factor = unit[0], 1
    if name.lower() not in UNIT_MM or not 1 <= factor <= 1e12:
        raise LibraryError("Неподдерживаемые единицы или разрешение SES.")
    return UNIT_MM[name.lower()] / factor


def verify_placement(board, placement, fallback):
    if not placement:
        return
    mm = scale(placement, fallback)
    tolerance = max(mm * 0.51, 0.000002)
    for component in children(placement, "component"):
        for node in children(component, "place"):
            values = atoms(node)
            if len(values) < 5:
                raise LibraryError("Неполное размещение компонента в SES.")
            ref, x, y, side, angle = values[:5]
            before = board.design["placements"].get(ref)
            new_side = {"front": "top", "back": "bottom"}.get(side.lower())
            angle_delta = (number(angle) - before["rotation"] + 180) % 360 - 180 if before else 0
            if (before is None or new_side != before["side"] or abs(angle_delta) > .000002 or
                    abs(number(x)*mm - before["x"]) > tolerance or abs(number(y)*mm - before["y"]) > tolerance):
                raise LibraryError(f"{ref}: размещение в SES отличается от открытой платы. Экспортируйте DSN заново.")


def read_session(target):
    with target.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise LibraryError("SES превышает 64 МиБ.")
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        content = data.decode(encoding)
    except UnicodeError as exc:
        raise LibraryError("Сохраните SES в UTF-8 или UTF-16 с BOM.") from exc
    return parse(content), sha256(data).hexdigest()


def wire_record(wire, net, layers, mm):
    geometry = child(wire, "path")
    if not geometry or any(head(node) in ("window", "polygon", "rect", "circle", "path")
                           and node is not geometry for node in wire[1:]):
        raise LibraryError(f"{net}: SES поддерживает дорожки с геометрией path.")
    values = atoms(geometry)
    if len(values) < 6 or len(values) % 2:
        raise LibraryError(f"{net}: у дорожки SES должны быть слой, ширина и минимум две точки.")
    layer, width, *points = values
    if layer not in layers:
        raise LibraryError(f"{net}: неизвестный слой SES {layer}.")
    points = [xy((number(x)*mm, number(y)*mm)) for x, y in zip(points[::2], points[1::2])]
    return {"net": net, "layer": layer, "width_mm": round(number(width)*mm, 6), "points": points}


def via_record(node, net, styles, mm):
    values = atoms(node)
    if len(values) != 3:
        raise LibraryError(f"{net}: переход SES должен содержать стиль и две координаты.")
    name, x, y = values
    style = styles.get(name)
    if style is None:
        raise LibraryError(f"{net}: неизвестный стиль перехода SES {name}. Используйте стиль из DSN этой платы.")
    return {"net": net, "style": style, "at": xy((number(x)*mm, number(y)*mm))}


def verify_via_stacks(board, library, vias, fallback):
    if not library or not vias:
        return
    mm = scale(library, fallback)
    tolerance = max(mm * 0.51, .000002)
    used = {via_name(via["style"]): via["style"] for via in vias}
    for node in children(library, "padstack"):
        names = atoms(node)
        if len(names) != 1 or names[0] not in used:
            continue
        layers = set()
        diameter = board.design["via_styles"][used[names[0]]]["diameter_mm"]
        for shape in children(node, "shape"):
            values = atoms(child(shape, "circle"))
            if (len(values) not in (2, 4) or abs(number(values[1])*mm - diameter) > tolerance or
                    any(abs(number(coord)*mm) > tolerance for coord in values[2:])):
                raise LibraryError(f"Падстек перехода {names[0]} в SES отличается от стиля платы.")
            layers.add(values[0])
        if layers not in (set(board.layers), {"signal"}, {"pcb"}):
            raise LibraryError(f"В SES для перехода {names[0]} задан другой набор слоёв.")


def session_routes(board, session):
    route = child(session, "routes")
    network = child(route, "network_out")
    if not network:
        raise LibraryError("В SES отсутствуют routes и network_out с результатом трассировки.")
    mm = scale(route, scale(session) if child(session, "resolution") or child(session, "unit") else None)
    verify_placement(board, child(session, "placement"), mm)
    styles = {via_name(style): style for style in board.design["via_styles"]}
    tracks, vias = [], []
    for scope in children(network, "net"):
        names = atoms(scope)
        if len(names) != 1 or names[0] not in board.nets:
            raise LibraryError(f"Цепь SES отсутствует в открытой плате: {names[0] if names else 'без имени'}.")
        net = names[0]
        tracks.extend(wire_record(wire, net, board.layers, mm) for wire in children(scope, "wire"))
        vias.extend(via_record(via, net, styles, mm) for via in children(scope, "via"))
    nets = {record["net"] for record in (*tracks, *vias)}
    if not nets:
        raise LibraryError("В SES нет дорожек и переходов для импорта.")
    verify_via_stacks(board, child(route, "library_out"), vias, mm)
    base = atoms(child(session, "base_design"))
    return tracks, vias, nets, base[0] if base else None


def replace_routes(board, tracks, vias, nets):
    def track_key(track):
        segments = tuple(board.track_segments(track))
        reverse = tuple((end, start, width) for start, end, width in reversed(segments))
        return track["net"], track["layer"], min(segments, reverse)

    def via_key(via):
        style = via.get("style") or board.rule(via["net"])["via"]
        return via["net"], via["at"], style

    result = {}
    for kind, incoming, signature in (("tracks", tracks, track_key), ("vias", vias, via_key)):
        old = board.design[kind]
        retained = {key: record for key, record in old.items() if record["net"] not in nets}
        previous = defaultdict(deque)
        for key, record in old.items():
            if key not in retained:
                previous[signature(record)].append(key)
        index = 1
        for record in incoming:
            matches = previous[signature(record)]
            if matches:
                key = matches.popleft()
                retained[key] = old[key]
                continue
            while f"ses_{kind}_{index}" in old or f"ses_{kind}_{index}" in retained:
                index += 1
            retained[f"ses_{kind}_{index}"] = record
            index += 1
        result[kind] = retained
    return result
