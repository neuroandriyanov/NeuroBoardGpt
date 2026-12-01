from functools import cache
from math import ceil, floor, log10

from neuroboard.theme import ACCENT, DIVIDER, FIELD, HEADER, INK, LINE, MUTED
from SchemGpt.pcb_schematic.ink_image import pillow

from .geometry import intersects
from .inspect import get_feature, get_layer, visible_layers
from .project import profile_rings
from .view import Camera, UNITS, display_value, measurement_label


COMPARE_COLORS = ("#F5A16E", "#7DBCF2", "#BAE5A4")


@cache
def raster_tools():
    _, image = pillow()
    from PIL import ImageChops, ImageDraw, ImageFont
    try:
        font = ImageFont.truetype("segoeui.ttf", 13)
    except OSError:
        font = ImageFont.load_default()
    return image, ImageChops, ImageDraw, font


def screen_box(camera, bounds):
    x0, y0, x1, y1 = bounds
    a, b = camera.screen((x0, y0)), camera.screen((x1, y1))
    return min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])


def paint_polygons(mask, draw, parts, at, ink):
    image, _, image_draw, _ = raster_tools()
    for outer, *holes in parts:
        points = [at(q) for q in outer]
        if not holes:
            draw.polygon(points, fill=ink)
            continue
        xs, ys = zip(*points)
        x0, y0 = max(0, floor(min(xs))), max(0, floor(min(ys)))
        x1, y1 = min(mask.width, ceil(max(xs))+1), min(mask.height, ceil(max(ys))+1)
        if x0 >= x1 or y0 >= y1:
            continue
        local = image.new("L", (x1-x0, y1-y0))
        filled = image_draw.Draw(local)
        filled.polygon([(x-x0, y-y0) for x, y in points], fill=255)
        for hole in holes:
            filled.polygon([(x-x0, y-y0) for x, y in map(at, hole)], fill=0)
        # Aperture holes leave the existing film untouched in either polarity.
        mask.paste(ink, (x0, y0, x1, y1), local)


def film(layer, camera):
    image, _, image_draw, _ = raster_tools()
    mask = image.new("L", (camera.width, camera.height))
    if layer.bounds is None:
        return mask
    draw = image_draw.Draw(mask)
    world = camera.world_bounds()
    for shape in layer.features:
        if not intersects(shape.bounds, world):
            continue
        ink = 255 if shape.dark else 0
        if shape.polygons:
            paint_polygons(mask, draw, shape.polygons, camera.screen, ink)
            continue
        pixels = [camera.screen(q) for q in shape.path]
        diameter = shape.width * camera.scale
        radius = diameter / 2
        if len(pixels) > 1:
            if not diameter and layer.role != "profile":
                continue
            draw.line(pixels, fill=ink, width=max(1, round(diameter)), joint="curve")
        if diameter:
            for x, y in (pixels if len(pixels) == 1 else (pixels[0], pixels[-1])):
                draw.ellipse((x-radius, y-radius, x+radius, y+radius), fill=ink)
    return mask


def grid_step(minimum_mm, units):
    factor = UNITS[units][0]
    native = minimum_mm * factor
    base = 10**floor(log10(native))
    return next(base*k/factor for k in (1, 2, 5, 10) if base*k >= native)


def ticks(a, b, step):
    return (index*step for index in range(ceil(a/step), floor(b/step)+1))


def grid(image, camera, view):
    _, _, image_draw, _ = raster_tools()
    draw = image_draw.Draw(image)
    x0, y0, x1, y1 = camera.world_bounds()
    step = view["grid_mm"]
    if step*camera.scale < 12:
        step *= 10**ceil(log10(12 / (step*camera.scale)))
    for x in ticks(x0, x1, step):
        px = camera.screen((x, 0))[0]
        draw.line((px, 0, px, camera.height), fill=LINE if x == 0 else "#1A2C37", width=1)
    for y in ticks(y0, y1, step):
        py = camera.screen((0, y))[1]
        draw.line((0, py, camera.width, py), fill=LINE if y == 0 else "#1A2C37", width=1)


def rulers(draw, camera, units, font):
    w, h = camera.width, camera.height
    x0, y0, x1, y1 = camera.world_bounds()
    step = grid_step(82/camera.scale, units)
    factor, label = UNITS[units]
    draw.rectangle((0, 0, w, 22), fill=HEADER)
    draw.rectangle((0, 0, 56, h), fill=HEADER)
    draw.line((56, 22, w, 22), fill=DIVIDER)
    draw.line((56, 22, 56, h), fill=DIVIDER)
    draw.text((8, 3), label, font=font, fill=ACCENT)
    for x in ticks(x0, x1, step/5):
        px = camera.screen((x, 0))[0]
        if 56 < px < w:
            draw.line((px, 19, px, 22), fill=LINE)
    for x in ticks(x0, x1, step):
        px = camera.screen((x, 0))[0]
        if 60 < px < w-14:
            draw.line((px, 15, px, 22), fill=MUTED)
            draw.text((px+3, 2), f"{x*factor:.5g}", font=font, fill=MUTED)
    for y in ticks(y0, y1, step/5):
        py = camera.screen((0, y))[1]
        if 22 < py < h:
            draw.line((52, py, 55, py), fill=LINE)
    for y in ticks(y0, y1, step):
        py = camera.screen((0, y))[1]
        if 30 < py < h-10:
            draw.line((47, py, 55, py), fill=MUTED)
            draw.text((5, py-8), f"{y*factor:.5g}", font=font, fill=MUTED)
    length = grid_step(56/camera.scale, units)
    left, base = max(62, w-20-length*camera.scale), h-19
    right = left + length*camera.scale
    draw.rounded_rectangle((left-7, base-22, right+8, base+7), radius=5, fill=FIELD, outline=DIVIDER)
    draw.line((left, base, right, base), fill=INK, width=2)
    for x in (left, right):
        draw.line((x, base-4, x, base+3), fill=INK, width=2)
    draw.text((left+3, base-19), display_value(length, units), font=font, fill=INK)


def overlays(image, project, view, camera):
    _, _, image_draw, font = raster_tools()
    draw = image_draw.Draw(image)
    current = view["selection"]
    result = view["measurement"]
    refs = [*current["objects"], *(result["objects"] if result else ())]
    for ref in refs:
        _, _, feature = get_feature(project, ref)
        a, b, c, d = screen_box(camera, feature.bounds)
        draw.rectangle((a-3, b-3, c+3, d+3), width=2, outline=ACCENT)
    if current["area_mm"]:
        draw.rectangle(screen_box(camera, current["area_mm"]), outline=MUTED)
    if current["at_mm"]:
        x, y = camera.screen(current["at_mm"])
        draw.line((x-8, y, x+8, y), fill=ACCENT, width=1)
        draw.line((x, y-8, x, y+8), fill=ACCENT, width=1)
    if result and result["points_mm"]:
        positions = [camera.screen(point) for point in result["points_mm"]]
        if len(positions) >= 2:
            closed = result["mode"] == "area" and len(positions) >= 3
            stroke = [*positions, positions[0]] if closed else positions
            draw.line(stroke, fill=FIELD, width=5)
            draw.line(stroke, fill=ACCENT, width=2)
        for x, y in positions:
            draw.ellipse((x-4, y-4, x+4, y+4), fill=ACCENT, outline=FIELD, width=1)
        rulers_label = measurement_label(result, view["units"])
        if rulers_label:
            length = draw.textlength(rulers_label, font=font)
            x, y = positions[-1]
            x = max(62, min(camera.width-length-20, x+8))
            y = max(28, min(camera.height-61, y-25))
            draw.rounded_rectangle((x-5, y-3, x+length+5, y+18), radius=4, fill=FIELD, outline=ACCENT)
            draw.text((x, y), rulers_label, font=font, fill=ACCENT)
    rulers(draw, camera, view["units"], font)


class Renderer:
    def __init__(self):
        self.key = None
        self.masks = {}
        self.domain = None

    def render(self, project, view, width, height):
        image, chops, image_draw, _ = raster_tools()
        camera = Camera.from_view(view, project.bounds, width, height)
        base = image.new("RGB", (width, height), FIELD)
        if view["grid"]:
            grid(base, camera, view)
        ss = 2 if width*height <= 1_500_000 else 1
        film_camera = Camera(width*ss, height*ss, camera.center, camera.scale*ss, camera.mirror)
        if (project, film_camera) != self.key:
            self.key = project, film_camera
            self.masks.clear()
            self.domain = None

        def mask(layer):
            if layer.id not in self.masks:
                texture = film(layer, film_camera)
                self.masks[layer.id] = texture.resize(base.size, image.Resampling.BOX) if ss > 1 else texture
                if len(self.masks) > 16:
                    del self.masks[next(iter(self.masks))]
            active = self.masks[layer.id]
            if not view["layers"][layer.id]["inverted"]:
                return active
            if self.domain is None:
                self.domain = image.new("L", (film_camera.width, film_camera.height))
                draw = image_draw.Draw(self.domain)
                profile = profile_rings(project)
                if profile:
                    paint_polygons(self.domain, draw, profile, film_camera.screen, 255)
                elif project.bounds:
                    draw.rectangle(screen_box(film_camera, project.bounds), fill=255)
                if ss > 1:
                    self.domain = self.domain.resize(base.size, image.Resampling.BOX)
            return chops.subtract(self.domain, active)

        if view["compare"]:
            a, b = (mask(get_layer(project, key)) for key in view["compare"])
            for color, texture in zip(COMPARE_COLORS, (chops.subtract(a, b), chops.subtract(b, a), chops.darker(a, b))):
                base.paste(color, (0, 0, width, height), texture)
        else:
            for layer in reversed(list(visible_layers(project, view))):
                style = view["layers"][layer.id]
                opacity = style["opacity"] * (1 if layer.id == view["active_layer"] or view["solo"] else view["other_opacity"])
                texture = mask(layer)
                if opacity < 1:
                    texture = texture.point([round(value*opacity) for value in range(256)])
                base.paste(style["color"], (0, 0, width, height), texture)
        overlays(base, project, view, camera)
        return base, camera
