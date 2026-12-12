from itertools import pairwise
from math import hypot


def segment_distance(x, y, start, end):
    ax, ay = start
    dx, dy = end[0] - ax, end[1] - ay
    length_squared = dx * dx + dy * dy
    if not length_squared:
        return hypot(x - ax, y - ay)
    offset = ((x - ax) * dx + (y - ay) * dy) / length_squared
    along = max(0, min(1, offset))
    return hypot(x - ax - dx * along, y - ay - dy * along)


def item_distance(item, x, y):
    kind, *values = item
    if kind == "path":
        points, _, width, closed, _ = values
        edges = pairwise((*points, points[0]) if closed else points)
        return min(segment_distance(x, y, a, b) for a, b in edges) - width / 2
    if kind == "dot":
        cx, cy, radius, _ = values
        return hypot(x - cx, y - cy) - radius
    cx, cy, value, height, _, anchor, _ = values
    width = len(value) * height * .65
    left = cx - width * {"start": 0, "middle": .5, "end": 1}[anchor]
    return hypot(max(left - x, x - left - width, 0), max(abs(y - cy) - height / 2, 0))


def net_at(scene, x, y, tolerance):
    closest, nearest = None, tolerance
    for name, items in scene.net_items.items():
        for item in items:
            distance = item_distance(item, x, y)
            if distance < nearest:
                closest, nearest = name, distance
    return closest


def highlight_items(items):
    for item in items:
        kind, *values = item
        if kind == "path":
            points, tone, width, closed, fill = values
            yield kind, points, tone, width + .55, closed, fill
        elif kind == "dot":
            x, y, radius, tone = values
            yield kind, x, y, radius + .2, tone
        else:
            yield item
