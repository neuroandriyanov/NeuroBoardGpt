from math import ceil, floor

from SchemGpt.pcb_schematic.ink_image import pillow

from .checks import Spatial


class BoardImage:
    """Draw the visible board as a single Tk image. Keep the scene in board units."""

    def __init__(self, canvas):
        _, image = pillow()
        from PIL import ImageDraw, ImageTk

        self.canvas = canvas
        self.image, self.draw, self.photo_image = image, ImageDraw.Draw, ImageTk.PhotoImage
        self.scene = self.index = None
        self.photo = self.item = None
        self.frame = self.overview = None

    def set_scene(self, scene):
        self.scene = scene
        self.frame = self.overview = None
        self.index = Spatial(max(8, max(scene.width, scene.height)/48))
        self.bounds = []
        for i, item in enumerate(scene.items):
            kind = item[0]
            if kind == "text":
                x, y, value, height = item[1:5]
                dx, dy = height*len(value), height
                bounds = x-dx, y-dy, x+dx, y+dy
            elif kind == "dot":
                x, y, radius = item[1:4]
                bounds = x-radius, y-radius, x+radius, y+radius
            else:
                points, radius = (item[1][0], 0) if kind == "region" else (item[1], item[3]/2)
                xs, ys = zip(*points)
                bounds = min(xs)-radius, min(ys)-radius, max(xs)+radius, max(ys)+radius
            self.bounds.append(bounds)
            self.index.add(i, bounds)

    def clear(self):
        if self.item is not None:
            self.canvas.delete(self.item)
        self.scene = self.index = self.item = self.photo = None
        self.frame = self.overview = None
        self.bounds = []

    def present(self, image, above=None):
        width, height = image.size
        if self.photo is None or self.photo.width() != width or self.photo.height() != height:
            self.photo = self.photo_image(image, master=self.canvas)
            if self.item is None:
                self.item = self.canvas.create_image(0,0,anchor="nw",image=self.photo)
                if above is None:
                    self.canvas.tag_lower(self.item)
                else:
                    self.canvas.tag_raise(self.item,above)
            else:
                self.canvas.itemconfigure(self.item,image=self.photo)
        else:
            self.photo.paste(image)

    def preview(self, scene, scale, left, top, width, height, background, *, above=None):
        if self.scene is not scene or self.frame is None or self.frame[0].size != (width,height):
            return False
        image = self.image.new(self.frame[0].mode, (width,height), background)

        def transform(frame):
            source, old_scale, old_left, old_top = frame
            ratio = scale/old_scale
            x, y = left-old_left*ratio, top-old_top*ratio
            x0, y0 = max(0,ceil(x)), max(0,ceil(y))
            x1, y1 = min(width,floor(x+source.width*ratio)), min(height,floor(y+source.height*ratio))
            return source, (x0,y0,x1,y1), (1/ratio,0,(x0-x)/ratio,0,1/ratio,(y0-y)/ratio)

        detail = transform(self.frame)
        shapes = [detail]
        if self.overview is not None and self.overview is not self.frame and detail[1] != (0,0,width,height):
            shapes.insert(0, transform(self.overview))
        for source,(x0,y0,x1,y1),affine in shapes:
            if x0 < x1 and y0 < y1:
                part = source.transform((x1-x0,y1-y0),self.image.Transform.AFFINE,affine,self.image.Resampling.BILINEAR)
                image.paste(part,(x0,y0))
        self.present(image,above=above)
        return True

    def paint(self, scene, scale, left, top, width, height, background, *, grid=None, above=None):
        if self.scene is not scene:
            self.set_scene(scene)
        mode = "RGBA" if background is None else "RGB"
        image = self.image.new(mode, (width, height), background)
        draw = self.draw(image)
        if grid is not None:
            spacing, color = grid
            while spacing < 11:
                spacing *= 2
            ox, oy = scene.origin
            first_x = (left-ox*scale) % spacing
            first_y = (top+oy*scale) % spacing
            xs = [round(first_x+i*spacing) for i in range(floor((width-first_x)/spacing)+1)]
            ys = [round(first_y+i*spacing) for i in range(floor((height-first_y)/spacing)+1)]
            draw.point([(x,y) for x in xs for y in ys], fill=color)

        clip = ((-left-2)/scale, (-top-2)/scale, (width-left+2)/scale, (height-top+2)/scale)
        x0, y0, x1, y1 = clip

        def pixel(point):
            x, y = point
            return left+x*scale, top+y*scale

        texts = []
        for i in self.index.close(clip, 0):
            a, b, c, d = self.bounds[i]
            if a > x1 or b > y1 or c < x0 or d < y0:
                continue
            kind, *values = scene.items[i]
            if kind == "text":
                texts.append(scene.items[i])
            elif kind == "region":
                rings,tone = values
                mask = self.image.new("L", (width,height))
                region = self.draw(mask)
                region.polygon(list(map(pixel,rings[0])), fill=255)
                for ring in rings[1:]:
                    region.polygon(list(map(pixel,ring)), fill=0)
                image.paste(scene.colors[tone], (0,0,width,height), mask)
            elif kind == "dot":
                x, y, radius, tone = values
                px, py = pixel((x,y))
                r = radius*scale
                draw.ellipse((px-r,py-r,px+r,py+r), fill=scene.colors[tone])
            else:
                points, tone, stroke, closed, fill = values
                coords = list(map(pixel,points))
                color = scene.colors[tone]
                weight = max(1,round(scale*stroke))
                if fill:
                    draw.polygon(coords, fill=color)
                    if weight == 1:
                        continue
                if closed:
                    coords.append(coords[0])
                draw.line(coords, fill=color, width=weight, joint="curve")
                if not closed and weight > 2:
                    r = (weight-1)/2
                    for px,py in (coords[0],coords[-1]):
                        draw.ellipse((px-r,py-r,px+r,py+r), fill=color)

        self.frame = image, scale, left, top
        if background is not None and (self.overview is None or scale <= self.overview[1] or self.overview[0].size != image.size):
            self.overview = self.frame
        self.present(image, above=above)
        return texts
