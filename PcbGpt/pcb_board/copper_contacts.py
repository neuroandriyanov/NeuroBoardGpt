from collections import Counter, defaultdict
from dataclasses import dataclass

from LibGpt.pcb_library.geometry import axis_gap

from .checks import ANGLE_TOLERANCE, Geometry, Spatial, copper, separation
from .geometry_runtime import geometry
from .probe import closest_pair, project_on_segment
from .zones import AREA_EPSILON, physical, shape_axis


TOLERANCE = ANGLE_TOLERANCE
KINDS = ("pad", "via", "track")
STATUSES = ("centered", "joined", "tangent", "shallow", "off_center", "near_gap", "covered")
DEFECT_NAMES = {
    "tangent": "Касание меди",
    "shallow": "Слабое перекрытие меди",
    "off_center": "Заход мимо центра",
    "near_gap": "Узкий просвет в одной цепи",
}


@dataclass(frozen=True)
class Contact:
    first: Geometry
    second: Geometry
    segment: int
    other_segment: int
    gap: float


def contact_candidates(shapes, gap_limit):
    """Find same-net encounters independently on each copper layer."""
    indexes = defaultdict(lambda: Spatial(4))
    by_net = defaultdict(list)
    counters = Counter()
    pairs = defaultdict(dict)
    for shape in shapes:
        if shape.net is None:
            continue
        track = shape.key[0] == "track"
        segment = counters[shape.key] if track else -1
        counters[shape.key] += track
        indexed = by_net[shape.net]
        index = indexes[shape.net]
        bounds = shape.bounds()
        for i in index.close(bounds, gap_limit):
            other, other_segment = indexed[i]
            if shape.key == other.key or segment == other_segment == -1:
                continue
            gap = separation(shape, other)
            if gap > TOLERANCE and gap + TOLERANCE >= gap_limit:
                continue
            if track and (other_segment == -1 or shape.key < other.key):
                hit = Contact(shape, other, segment, other_segment, gap)
            else:
                hit = Contact(other, shape, other_segment, segment, gap)
            pairs[hit.first.key, hit.second.key][hit.segment, hit.other_segment] = hit
        index.add(len(indexed), bounds)
        indexed.append((shape, segment))
    return pairs, indexes, by_net


def connected_encounters(candidates, margin):
    # Two consecutive segments share a contact only when their common endpoint is locally in range.
    remaining = {key: hit for key, hit in candidates.items() if hit.gap <= margin}
    while remaining:
        key = next(iter(remaining))
        pending = [(key, remaining.pop(key))]
        group = []
        while pending:
            (i, j), hit = pending.pop()
            group.append(hit)
            for di, dj in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                key = (i + di, j + dj)
                other = remaining.get(key)
                if other is None:
                    continue
                moving, adjoining, stationary = ((hit.first, other.first, hit.second) if di
                                                  else (hit.second, other.second, hit.first))
                vertex = moving.points[int(di + dj > 0)]
                cap = Geometry(moving.key, moving.net, moving.name, (vertex, vertex),
                               min(moving.radius, adjoining.radius))
                if separation(cap, stationary) <= margin:
                    pending.append((key, remaining.pop(key)))
        yield group


def entry_status(group, center, shallow_limit):
    if center is not None and any(axis_gap(center, center, *hit.first.points) <= TOLERANCE for hit in group):
        return "centered"
    if center is None and any(axis_gap(*hit.first.points, *hit.second.points) <= TOLERANCE for hit in group):
        return "joined"
    best = min(hit.gap for hit in group)
    if best >= -TOLERANCE:
        return "tangent"
    if center is None:
        return "joined" if joint_holds_width(group, shallow_limit) else "shallow"
    if -best + TOLERANCE < shallow_limit:
        return "shallow"
    return "off_center"


def joint_holds_width(group, half_width):
    geo = geometry()
    branches = [{(shape.points, shape.radius): shape for shape in objects}.values()
                for objects in ([hit.first for hit in group], [hit.second for hit in group])]
    axes = [geo.union_all([shape_axis(s.points, geo) for s in shapes]) for shapes in branches]
    metal = geo.union_all([physical(s, geo) for shapes in branches for s in shapes])
    # A disc of the minimum route radius must be able to move between the two axes.
    eroded = metal.buffer(-max(0, half_width - TOLERANCE), quad_segs=32)
    return any(part.intersects(axes[0]) and part.intersects(axes[1]) for part in geo.get_parts(eroded))


def encounter_row(hit, layer, status, center, gap_limit, shallow_limit):
    first, second = hit.first, hit.second
    values = {"layer": layer, "net": first.net, "kind": second.key[0], "status": status,
              "objects": [first.name, second.name], "keys": [first.key, second.key],
              "segment": hit.segment, "other_segment": None if hit.other_segment < 0 else hit.other_segment,
              "track_points": first.points, "gap_mm": round(max(0, hit.gap), 6),
              "overlap_mm": round(max(0, -hit.gap), 6)}
    if center is not None:
        values["center_mm"] = center
    if status == "near_gap" or center is None:
        a, b = closest_pair(first, second, None)
        at = tuple(round((p + q) / 2, 6) for p, q in zip(a, b))
        if status == "near_gap":
            values["edge_points_mm"] = [tuple(round(p, 6) for p in point) for point in (a, b)]
            values["required_mm"] = gap_limit
    else:
        at = tuple(round(p, 6) for p in project_on_segment(center, *first.points))
    values["at"] = at
    if status == "shallow":
        values["required_mm"] = 2 * shallow_limit if center is None else shallow_limit
    if status in DEFECT_NAMES:
        detail = (f", просвет {values['gap_mm']:g} мм" if status == "near_gap" else
                  f", перемычка уже {values['required_mm']:g} мм" if status == "shallow" and center is None else
                  f", перекрытие {values['overlap_mm']:g} мм" if status == "shallow" else "")
        values.update(code=f"copper_contact_{status}", level="error",
                      message=f"{first.name} и {second.name}: {DEFECT_NAMES[status].lower()}{detail}.")
    return values


def gap_covered(hit, index, same_net, half_width):
    geo = geometry()
    edge_points = closest_pair(hit.first, hit.second, None)
    corridor = geo.LineString(edge_points).buffer(half_width, cap_style="flat")
    excluded = {(hit.first.key, hit.segment), (hit.second.key, hit.other_segment)}
    bounds = corridor.bounds
    for i in index.close(bounds, 0):
        shape, segment = same_net[i]
        if (shape.key, segment) in excluded:
            continue
        limits = shape.bounds()
        if any(max(bounds[j], limits[j]) > min(bounds[j + 2], limits[j + 2]) for j in (0, 1)):
            continue
        corridor = corridor.difference(physical(shape, geo))
        if corridor.area <= AREA_EPSILON:
            return True
    return False


def count_contacts(board, by_layer=None):
    cached = getattr(board, "_copper_contacts", None)
    if cached is not None:
        return cached
    if by_layer is None:
        by_layer = copper(board)
    settings = board.design["fabrication"]
    gap_limit = settings["min_copper_gap_mm"]
    shallow_limit = settings["min_trace_width_mm"] / 2
    centers = {("pad", *key): (row["x"], row["y"]) for key, row in board.pads.items()}
    centers.update({("via", key): row["at"] for key, row in board.design["vias"].items()})
    counts = {kind: dict.fromkeys(STATUSES, 0) for kind in KINDS}
    by_status = defaultdict(set)
    centered = defaultdict(set)
    layers = {}
    issues = []
    for layer, shapes in by_layer.items():
        layer_counts = layers[layer] = {kind: dict.fromkeys(STATUSES, 0) for kind in KINDS}
        pairs, indexes, by_net = contact_candidates(shapes, gap_limit)
        for (_, target), candidates in pairs.items():
            kind = target[0]
            center = centers.get(target)
            nearby = connected_encounters(candidates, max(gap_limit, TOLERANCE))
            for group in nearby:
                physical = connected_encounters({(h.segment, h.other_segment): h for h in group}, TOLERANCE)
                entries = [(entry_status(part, center, shallow_limit), min(part, key=lambda hit: hit.gap))
                           for part in physical]
                if not entries:
                    ordered = sorted(group, key=lambda hit: hit.gap)
                    net = ordered[0].first.net
                    exposed = next((hit for hit in ordered
                                    if not gap_covered(hit, indexes[net], by_net[net], shallow_limit)), None)
                    entries = [("covered" if exposed is None else "near_gap", exposed or ordered[0])]
                for status, hit in entries:
                    counts[kind][status] += 1
                    layer_counts[kind][status] += 1
                    by_status[status].add(hit.first.key)
                    if kind == "track":
                        by_status[status].add(hit.second.key)
                    if status == "centered":
                        centered[kind].add(target)
                    if status in DEFECT_NAMES:
                        issue = encounter_row(hit, layer, status, center, gap_limit, shallow_limit)
                        if status == "off_center" and not settings.get("strict_contact_alignment", True):
                            issue["level"] = "warning"
                        issues.append(issue)
    order = {key: i for i, key in enumerate(by_layer)}
    issues.sort(key=lambda r: (order[r["layer"]], r["objects"], r["status"], r["at"]))
    for i, row in enumerate(issues):
        row["id"] = i + 1
    result = {
        "thresholds": {"gap_mm": gap_limit, "shallow_overlap_mm": shallow_limit, "tolerance_mm": TOLERANCE},
        "objects": {"pads": len(board.pads), "vias": len(board.design["vias"]), "tracks": len(board.design["tracks"]),
                    "pads_with_centered_track": len(centered["pad"]), "vias_with_centered_track": len(centered["via"]),
                    "tracks_by_status": {status: len(by_status[status]) for status in STATUSES}},
        "counts": counts, "layers": layers, "issues": issues,
    }
    board._copper_contacts = result
    return result
