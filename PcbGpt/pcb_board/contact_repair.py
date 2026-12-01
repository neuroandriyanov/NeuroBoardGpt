from bisect import bisect_right
from collections import Counter
from itertools import product
from math import dist

from LibGpt.pcb_library.geometry import LibraryError, axis_gap
from SchemGpt.pcb_schematic.store import revision

from .checks import EPS, Geometry, Spatial, copper, drill_data, inspect, separation
from .copper_contacts import TOLERANCE, count_contacts
from .geometry_runtime import geometry
from .model import Board, xy
from .probe import project_on_segment
from .signals import length_of


def displacement(a, b):
    return b[0] - a[0], b[1] - a[1]


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def route_between(a, b, style):
    if a == b:
        return [(a,)]
    x, y = displacement(a, b)
    if style == "any" or min(abs(x), abs(y)) <= TOLERANCE or (
        style == "45" and abs(abs(x) - abs(y)) <= TOLERANCE
    ):
        return [(a, b)]
    elbows = [(a[0], b[1]), (b[0], a[1])]
    if style == "45":
        diagonal = min(abs(x), abs(y))
        dx, dy = (diagonal if x > 0 else -diagonal), (diagonal if y > 0 else -diagonal)
        elbows.extend((xy([a[0] + dx, a[1] + dy]), xy([b[0] - dx, b[1] - dy])))
    return [(a, p, b) for p in elbows]


def compact(points):
    result = []
    for point in points:
        if result and point == result[-1]:
            continue
        if len(result) >= 2:
            a, b = result[-2:]
            if axis_gap(a, point, b, b) <= 1e-9:
                result.pop()
        result.append(point)
    return tuple(result)


def sharp_turns(points):
    return {(a, b, c) for a, b, c in zip(points, points[1:], points[2:])
            if dot(displacement(a, b), displacement(b, c)) < -TOLERANCE}


class RouteWindow:
    def __init__(self, points, segment, at, style):
        self.points = tuple(points)
        self.segments = list(zip(self.points, self.points[1:]))
        self.style = style
        self.lengths = [0.]
        for a, b in self.segments:
            self.lengths.append(self.lengths[-1] + dist(a, b))
        a, b = self.segments[segment]
        self.middle = self.lengths[segment] + dist(a, project_on_segment(at, a, b))
        self.original_turns = sharp_turns(self.points)

    def position(self, along):
        i = min(len(self.segments) - 1, bisect_right(self.lengths, along) - 1)
        a, b = self.segments[i]
        t = (along - self.lengths[i]) / (self.lengths[i + 1] - self.lengths[i])
        return along, i, xy([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t])

    def proposals(self, target):
        span_limit = 5.6
        total = self.lengths[-1]
        distances = {value for value in self.lengths if abs(value - self.middle) <= span_limit}
        for delta in (.16, .3, .46, .62, .8, 1., 1.25, 1.6, 2.1, 2.7, 3.5, 4.6, span_limit):
            distances.update((max(0, self.middle - delta), min(total, self.middle + delta)))
        for i, (a, b) in enumerate(self.segments):
            if self.lengths[i] > self.middle + span_limit or self.lengths[i + 1] < self.middle - span_limit:
                continue
            x, y = displacement(a, b)
            u, v = displacement(a, target)
            for across, direction in ((u, x), (v, y), (u - v, x - y), (u + v, x + y)):
                if abs(direction) > TOLERANCE and 0 <= across / direction <= 1:
                    value = self.lengths[i] + dist(a, b) * across / direction
                    if abs(value - self.middle) <= span_limit:
                        distances.add(value)
        anchors = sorted({self.position(value) for value in distances})
        left = [row for row in anchors if row[0] <= self.middle + TOLERANCE]
        right = [row for row in anchors if row[0] >= self.middle - TOLERANCE]
        if self.middle <= 1.6:
            left.append(None)
        if total - self.middle <= 1.6:
            right.append(None)

        scored = {}
        for begin, end in product(left, right):
            start_length, end_length = (begin[0] if begin else 0), (end[0] if end else total)
            span = end_length - start_length
            if (begin is None and end is None) or not 0 <= span <= 8:
                continue
            prefix = self.points[:begin[1] + 1] if begin else ()
            suffix = self.points[end[1] + 1:] if end else ()
            incoming = route_between(begin[2], target, self.style) if begin else [(target,)]
            outgoing = route_between(target, end[2], self.style) if end else [(target,)]
            for lead, tail in product(incoming, outgoing):
                portion = lead + tail[1:]
                length = length_of(portion)
                penalty = sum(dist(a, b) < .05 for a, b in zip(portion, portion[1:]))
                score = .55 * span + 1.5 * max(0, length - span) + .08 * len(portion) + penalty
                path = compact(prefix + portion + suffix)
                if len(path) > 1 and path != self.points:
                    scored[path] = min(score, scored.get(path, score))
        for path in sorted(scored, key=lambda path: (scored[path], path)):
            if not sharp_turns(path) - self.original_turns:
                yield path


def issue_key(row):
    return row["layer"], tuple(map(tuple, row["keys"])), row["status"]


class RepairClearance:
    def __init__(self, board, track_id):
        track = board.design["tracks"][track_id]
        net, layer = track["net"], track["layer"]
        style = board.track_style(track)
        rule_width = board.design["trace_styles"][board.rule(net)["trace"]]
        self.width = style["width_mm"]
        self.settings = board.design["fabrication"]
        self.clearance = max(style["clearance_mm"], rule_width["clearance_mm"])
        self.old = self.shapes(track["points"])
        self.shapes_on_layer = copper(board)[layer]
        self.index = Spatial(4)
        self.drill_index = Spatial(4)
        self.drills = []
        self.same = {}
        self.geo = geometry()
        self.profile = self.geo.Polygon(board.design["outline"], list(board.cutouts.values()))
        self.boundary = self.profile.boundary
        self.forbidden = [self.geo.Polygon(row["outline"]) for key, row in board.design["keepouts"].items()
                          if board.copper_forbidden(key, "track", net, layer)]
        self.max_gap = max(self.settings["min_copper_gap_mm"], self.clearance,
                           max((s.clearance for s in self.shapes_on_layer), default=0))
        for i, shape in enumerate(self.shapes_on_layer):
            if shape.key == ("track", track_id):
                continue
            if shape.net != net:
                self.index.add(i, shape.bounds())
            elif any(separation(shape, s) <= TOLERANCE for s in self.old if bounds_intersect(shape, s)):
                self.same.setdefault(shape.key, []).append(shape)
        for key, name, connected, axis, diameter, plated in drill_data(board):
            if not plated or connected != net:
                shape = Geometry(key, connected, name, axis, diameter / 2)
                self.drill_index.add(len(self.drills), shape.bounds())
                self.drills.append(shape)
        self.cached = {}

    def shapes(self, points):
        return [Geometry((), None, "", (a, b), self.width / 2, self.clearance)
                for a, b in zip(points, points[1:])]

    def segment_clear(self, item):
        key = frozenset(item.points)
        if key in self.cached:
            return self.cached[key]
        bounds = item.bounds()
        axis = self.geo.LineString(item.points)
        copper_gap = self.settings["min_copper_gap_mm"]
        drill_gap = self.settings["min_hole_copper_gap_mm"]
        edge_gap = self.settings["min_copper_to_board_edge_mm"]
        clear = (
            not any(separation(item, s) + EPS < max(copper_gap, self.clearance, s.clearance)
                    for i in self.index.close(bounds, self.max_gap) for s in (self.shapes_on_layer[i],))
            and not any(separation(item, self.drills[i]) + EPS < drill_gap
                        for i in self.drill_index.close(bounds, drill_gap))
            and self.profile.covers(axis) and self.boundary.distance(axis) + EPS >= edge_gap + item.radius
            and not any(region.distance(axis) <= item.radius + EPS for region in self.forbidden)
        )
        self.cached[key] = clear
        return clear

    def preserves_joins(self, segments):
        for key, neighbors in self.same.items():
            if key[0] != "track":
                land = neighbors[0]
                center = tuple(sum(p[i] for p in land.points) / len(land.points) for i in (0, 1))
                if any(axis_gap(center, center, *s.points) <= TOLERANCE for s in self.old):
                    if not any(axis_gap(center, center, *s.points) <= TOLERANCE for s in segments):
                        return False
            if not any(separation(s, neighbor) <= TOLERANCE
                       for s in segments for neighbor in neighbors if bounds_intersect(s, neighbor)):
                return False
        return True


def bounds_intersect(a, b):
    p, q = a.bounds(), b.bounds()
    return all(max(p[i], q[i]) <= min(p[i + 2], q[i + 2]) + TOLERANCE for i in (0, 1))


def repair_targets(board, issue):
    first, other = issue["keys"]
    if issue["kind"] in ("pad", "via"):
        yield first[1], issue["segment"], "center", tuple(issue["center_mm"])
    else:
        for name, segment, counterpart, other_segment in (
            (first[1], issue["segment"], other[1], issue["other_segment"]),
            (other[1], issue["other_segment"], first[1], issue["segment"]),
        ):
            route = board.design["tracks"][counterpart]["points"]
            a, b = route[other_segment:other_segment + 2]
            on_axis = xy(project_on_segment(issue["at"], a, b))
            for point in dict.fromkeys((on_axis, *sorted((a, b), key=lambda p: dist(p, issue["at"])))):
                if dist(point, issue["at"]) <= 2:
                    yield name, segment, "join", point
    if issue["status"] == "near_gap":
        a, b = issue["edge_points_mm"]
        point = project_on_segment(a, *issue["track_points"])
        dx, dy = displacement(b, a)
        length = dist(a, b)
        distance = issue["required_mm"] - issue["gap_mm"]
        if length > EPS:
            for delta in (distance + .03, distance + .12, distance + .28, distance + .55, distance + .95):
                yield first[1], issue["segment"], "clearance", xy([point[0] + delta * dx / length,
                                                                   point[1] + delta * dy / length])


def plan_contact_repair(board, issue, *, strategies=None):
    old = count_contacts(board)["issues"]
    known = Counter(map(issue_key, old))
    apply_to = issue_key(issue)
    original_tracks = board.design["tracks"]
    checkers = {}
    for key, segment, action, at in repair_targets(board, issue):
        if strategies is not None and action not in strategies:
            continue
        row = original_tracks[key]
        if "widths_mm" in row:
            continue
        if key not in checkers:
            checkers[key] = RepairClearance(board, key)
        clearance = checkers[key]
        window = RouteWindow(row["points"], segment, issue["at"], board.track_style(row)["angle"])
        seen = 0
        for points in window.proposals(at):
            segments = clearance.shapes(points)
            if action == "clearance":
                other = tuple(issue["keys"][1])
                other_shapes = [s for s in clearance.shapes_on_layer if s.key == other]
                if any(separation(s, o) + TOLERANCE < issue["required_mm"] for s in segments for o in other_shapes):
                    continue
            if not all(clearance.segment_clear(s) for s in segments) or not clearance.preserves_joins(segments):
                continue
            candidate = {**row, "points": list(points)}
            draft = Board({**board.design, "tracks": {**original_tracks, key: candidate}}, board.cards)
            remaining = Counter(map(issue_key, count_contacts(draft)["issues"]))
            if not remaining - known and remaining[apply_to] < known[apply_to]:
                return {"strategy": action, "changes": {"tracks": {key: {"points": list(points)}}}}
            seen += 1
            if seen >= 6:
                break
    return None


def preview_contact_repair(store, project_id, expected_revision, contact_id, *, baseline=None):
    summary, board = store.document(project_id)
    revision(summary["revision"], expected_revision)
    if type(contact_id) is not int or contact_id < 1:
        raise LibraryError("Укажите положительный ID дефекта.")
    report = count_contacts(board)
    issue = next((row for row in report["issues"] if row["id"] == contact_id), None)
    if issue is None:
        raise LibraryError("Укажите ID дефекта из check_board_contacts для текущей ревизии.")
    plan = plan_contact_repair(board, issue)
    if plan is None:
        return {"revision": expected_revision, "contact": issue, "state": "manual_required"}
    preview = store.edit_board(project_id, expected_revision, plan["changes"], preview=True)
    def blocking(report):
        return Counter((row["code"], row.get("layer"), tuple(row["objects"])) for row in report["issues"]
                       if (row["level"] == "error" and not row["code"].startswith("copper_contact_"))
                       or row["code"] in ("isolated_copper", "zone_empty"))

    other = blocking(preview)
    if baseline is None and (other or preview["unrouted"]):
        baseline, _ = inspect(board)
    safe = baseline is None or not (other - blocking(baseline) or preview["unrouted"] > baseline["unrouted"])
    diagnostics = {k: preview[k] for k in ("errors", "warnings", "unrouted", "issues")}
    return {"revision": expected_revision, "contact": issue, "state": "preview", "safe_to_apply": safe,
            **plan, **diagnostics}
