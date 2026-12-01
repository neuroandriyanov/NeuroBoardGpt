from functools import cache, lru_cache
from math import atan2, degrees, dist

from .geometry import ARC_ERROR_MM, extent, feature_shape, geometry, intersects, path_length
from .project import issue, profile_shape


KINDS = {"flash": "Вспышка", "draw": "Штрих", "arc": "Дуга", "region": "Область",
         "hole": "Отверстие", "slot": "Фрезеровка"}
MEASUREMENT_MODES = {"distance": "Расстояние", "path": "Длина пути", "angle": "Угол",
                     "area": "Площадь", "clearance": "Зазор"}
POINT_COUNTS = {"distance": (2, 2), "path": (2, 200), "angle": (3, 3), "area": (3, 200)}


@cache
def nearest_points():
    geometry()
    from shapely.ops import nearest_points as operation
    return operation


def get_layer(project, layer_id):
    for layer in project.layers:
        if layer.id == layer_id:
            return layer
    raise ValueError("Укажите идентификатор загруженного слоя.")


def get_feature(project, ref):
    if not isinstance(ref, dict) or ref.keys() != {"layer_id", "object_id"}:
        raise ValueError("Объект задаётся через layer_id и object_id.")
    layer = get_layer(project, ref["layer_id"])
    index = ref["object_id"]
    if type(index) is not int or not 1 <= index <= len(layer.features):
        raise ValueError("Объект не найден на слое.")
    return layer, index, layer.features[index-1]


def object_ref(layer, index):
    return {"layer_id": layer.id, "object_id": index}


def object_info(layer, index, item):
    x0, y0, x1, y1 = item.bounds
    info = {**object_ref(layer, index), "file": layer.source.name, "kind": item.kind, "code": item.code,
            "dark": item.dark, "bounds_mm": item.bounds, "size_mm": (x1-x0, y1-y0), "attributes": dict(item.attributes)}
    if item.width:
        info["width_mm"] = item.width
    if item.path:
        info["start_mm"] = item.path[0]
        if len(item.path) > 1:
            info["end_mm"] = item.path[-1]
            info["length_mm"] = path_length(item.path)
    return info


def visible_layers(project, view):
    lookup = {layer.id: layer for layer in project.layers}
    for layer_id in view["order"]:
        style = view["layers"][layer_id]
        if style["opacity"] <= 0:
            continue
        if view["solo"]:
            show = layer_id == view["active_layer"]
        else:
            show = style["visible"] and (layer_id == view["active_layer"] or view["other_opacity"] > 0)
        if show:
            yield lookup[layer_id]


@lru_cache(maxsize=128)
def painted_shape(layer, index):
    item = layer.features[index-1]
    shape = feature_shape(item)
    cuts = [feature_shape(other) for other in layer.features[index:]
            if not other.dark and intersects(item.bounds, other.bounds)]
    return shape.difference(geometry().union_all(cuts)) if cuts else shape


def candidates(project, view, point, tolerance, layer_id):
    if layer_id is not None:
        layers = (get_layer(project, layer_id),)
    elif view["compare"]:
        layers = tuple(get_layer(project, key) for key in view["compare"])
    else:
        layers = visible_layers(project, view)
    region = extent((point,), tolerance)
    for layer in layers:
        if layer.bounds is None or not intersects(layer.bounds, region):
            continue
        for index, item in enumerate(layer.features, 1):
            if item.dark and (item.width or item.polygons or layer.role == "profile") and intersects(item.bounds, region):
                yield layer, index, item


def pick(project, view, point, tolerance, layer_id=None, limit=10):
    probe = geometry().Point(point)
    order = {key: index for index, key in enumerate(view["order"])}
    hits = []
    for layer, index, item in candidates(project, view, point, tolerance, layer_id):
        shape = painted_shape(layer, index)
        if shape.is_empty:
            continue
        distance = probe.distance(shape)
        if distance <= tolerance:
            priority = (distance, layer.id != view["active_layer"], order[layer.id], item.kind == "region", -index)
            hits.append((priority, layer, index, item))
    return [{**object_info(layer, index, item), "distance_mm": rank[0]}
            for rank, layer, index, item in sorted(hits, key=lambda hit: hit[0])[:limit]]


def snap_point(project, view, point, tolerance, mode, layer_id=None):
    if mode == "none":
        return {"point_mm": point, "snap": None}
    if mode == "grid":
        step = view["grid_mm"]
        target = tuple(round(value/step) * step for value in point)
        return {"point_mm": target, "snap": "grid"}
    probe = geometry().Point(point)
    nearest, reference, distance = point, None, tolerance
    for layer, index, item in candidates(project, view, point, tolerance, layer_id):
        if mode == "anchor":
            if not item.path:
                continue
            target = min((item.path[0], item.path[-1]), key=lambda q: dist(point, q))
        else:
            shape = painted_shape(layer, index)
            if shape.is_empty:
                continue
            edge = shape.boundary if shape.geom_type in ("Polygon", "MultiPolygon") else shape
            target = tuple(nearest_points()(probe, edge)[1].coords[0])
        gap = dist(point, target)
        if gap < distance or (gap == 0 == distance and layer.id == view["active_layer"]):
            nearest, reference, distance = target, object_ref(layer, index), gap
    return {"point_mm": nearest, "snap": mode if reference else None, "object": reference}


def search(project, *, query, layer_id=None, kind=None, offset=0, limit=60):
    needle = query.casefold().strip()
    hits, total = [], 0
    for layer in (get_layer(project, layer_id),) if layer_id is not None else project.layers:
        for index, item in enumerate(layer.features, 1):
            if kind is not None and kind != item.kind:
                continue
            if needle and needle not in item.code.casefold() and not any(
                needle in value.casefold() for _, values in item.attributes for value in values
            ):
                continue
            if offset <= total < offset + limit:
                hits.append(object_info(layer, index, item))
            total += 1
    return {"objects": hits, "total": total, "next_offset": offset+limit if total > offset+limit else None}


def measure(project, mode, points, refs, final):
    result = {"mode": mode, "points_mm": points, "objects": refs, "complete": False}
    if mode == "clearance":
        if points or len(refs) > 2 or (final and len(refs) != 2):
            raise ValueError("Для зазора укажите два разных объекта.")
        items = [get_feature(project, ref) for ref in refs]
        if len(items) <= 1:
            return result
        if refs[0] == refs[1] or any(not item.dark for _, _, item in items):
            raise ValueError("Выберите два разных объекта с тёмной полярностью.")
        a, b = (painted_shape(layer, index) for layer, index, _ in items)
        if a.is_empty or b.is_empty:
            raise ValueError("Один из объектов полностью стёрт полярностью слоя.")
        ends = [tuple(p.coords[0]) for p in nearest_points()(a, b)]
        return {**result, "points_mm": ends, "complete": True, "clearance_mm": a.distance(b),
                "across_layers": refs[0]["layer_id"] != refs[1]["layer_id"], "curve_tolerance_mm": ARC_ERROR_MM}
    minimum, maximum = POINT_COUNTS[mode]
    if refs or len(points) > maximum or (final and len(points) < minimum):
        raise ValueError(f"Число точек для режима «{MEASUREMENT_MODES[mode]}»: {minimum}–{maximum}.")
    if len(points) < minimum:
        return result
    result["complete"] = final or len(points) == maximum
    if mode == "distance":
        a, b = points
        dx, dy = b[0]-a[0], b[1]-a[1]
        result.update(distance_mm=dist(a, b), dx_mm=dx, dy_mm=dy, bearing_deg=degrees(atan2(dy, dx)))
    elif mode == "path":
        result["length_mm"] = path_length(points)
    elif mode == "angle":
        a, b, c = points
        ux, uy, vx, vy = a[0]-b[0], a[1]-b[1], c[0]-b[0], c[1]-b[1]
        if (ux == uy == 0) or (vx == vy == 0):
            raise ValueError("Точки измерения угла должны образовывать два ненулевых луча.")
        result["angle_deg"] = degrees(atan2(abs(ux*vy-uy*vx), ux*vx+uy*vy))
    elif mode == "area":
        shape = geometry().Polygon(points)
        if shape.is_valid and shape.area > 0:
            result.update(area_mm2=shape.area, perimeter_mm=shape.length)
        elif result["complete"]:
            raise ValueError("Для площади нужен простой многоугольник с ненулевой площадью.")
    return result


def check_project(project):
    issues = list(project.issues)
    profile = profile_shape(project)
    if profile.is_empty:
        if any(layer.role == "profile" for layer in project.layers):
            issues.append(issue("warning", "open_profile", "Геометрию замкнутого контура платы определить не удалось."))
        else:
            issues.append(issue("info", "no_profile", "Контур платы в комплекте отсутствует."))
    drills = []
    if not profile.is_empty:
        domain = profile.buffer(0.05)
        geometry().prepare(domain)
        for layer in project.layers:
            if layer.role != "drill":
                continue
            off_board = []
            for index, item in enumerate(layer.features, 1):
                if not item.path:
                    continue
                axis = geometry().Point(item.path[0]) if len(item.path) == 1 else geometry().LineString(item.path)
                if not domain.covers(axis):
                    off_board.append(index)
            if off_board:
                drills.append({"layer_id": layer.id, "count": len(off_board), "object_ids": off_board[:50]})
                issues.append(issue("warning", "drill_outside_profile", f"Объектов сверловки за контуром: {len(off_board)}.",
                                    layer.source.name))
    return {"diagnostics": issues, "errors": sum(row["severity"] == "error" for row in issues),
            "warnings": sum(row["severity"] == "warning" for row in issues),
            "profile_area_mm2": profile.area if not profile.is_empty else None, "outside_profile": drills}
