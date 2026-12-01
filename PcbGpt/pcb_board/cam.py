from collections import defaultdict
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from LibGpt.pcb_library.geometry import LibraryError, edges
from SchemGpt.pcb_schematic.drawing import Scene
from SchemGpt.pcb_schematic.model import choice
from SchemGpt.pcb_schematic.store import atomic_write, revision

from .checks import Geometry, drill_data, inspect
from .export_options import layer_options, object_defaults
from .model import boolean
from .view import LAYER_NAMES, board_scene, draw_geometry, layer_data, line_shape, project_rings


DRILL_LAYERS = {"drill_pth":"Сверловка · PTH", "drill_npth":"Сверловка · NPTH", "drill_all":"Сверловка · все отверстия"}
DEFAULT_GERBER_FORMAT = "rs274x"
GERBER_FORMATS = {"rs274x":"Gerber RS-274X", "x2":"Gerber X2"}
PROTEL_EXTENSIONS = {"top":"GTL", "bottom":"GBL", "outline":"GKO", "mask_top":"GTS", "mask_bottom":"GBS",
                     "silk_top":"GTO", "silk_bottom":"GBO", "paste_top":"GTP", "paste_bottom":"GBP"}


def preview_layers(board):
    names = {**{key:row["name"] for key,row in board.layers.items()}, **LAYER_NAMES, **DRILL_LAYERS}
    return {key:f"{name} ({key})" if list(names.values()).count(name)>1 else name for key,name in names.items()}


def checked_layers(board, layers):
    if layers is None:
        return list(board.layers) + list(LAYER_NAMES)
    if not isinstance(layers, list) or not layers or not all(isinstance(v,str) for v in layers):
        raise LibraryError("Перечислите один или несколько слоёв.")
    if set(layers) - board.layers.keys() - LAYER_NAMES.keys() or len(set(layers)) != len(layers):
        raise LibraryError("В списке есть неизвестный или повторный слой.")
    return layers


def unit_scale(units):
    return 1/25.4 if units == "inch" else 1


def gerber_grid(point, scale):
    x,y = point
    return x*scale*1000000, y*scale*1000000


def checked_panel(points, scale, name):
    grid = [tuple(map(round,gerber_grid(point,scale))) for point in points]
    area = sum(x*next_y-y*next_x for (x,y),(next_x,next_y) in edges(grid))
    if len(set(grid)) != len(grid) or area == 0:
        raise LibraryError(f"Контур площадки {name} вырождается при округлении координат Gerber. "
                           "Проверьте размер апертуры и единицы экспорта.")
    return grid


class Gerber:
    def __init__(self, function, *, negative=False, units="mm", g54=False, aligned=True, gerber_format="x2"):
        self.function = function
        self.negative = negative
        self.units = units
        self.scale = unit_scale(units)
        self.g54 = g54
        self.aligned = aligned
        self.gerber_format = gerber_format
        self.apertures = {}
        self.commands = []
        self.selected = None
        self.dark = True

    def point(self,p):
        x,y = gerber_grid(p,self.scale)
        return f"X{round(x)}Y{round(y)}"

    def polarity(self,dark):
        if dark != self.dark:
            self.dark = dark
            self.commands.append("%LPD*%" if dark else "%LPC*%")

    def aperture(self, size):
        size = round(size*self.scale,6)
        if size not in self.apertures:
            self.apertures[size] = len(self.apertures) + 10
        code = self.apertures[size]
        if self.selected != code:
            self.commands.append(f"{'G54' if self.g54 else ''}D{code}*")
            self.selected = code

    def path(self, points, diameter, closed=False):
        self.aperture(diameter)
        if closed:
            points = (*points, points[0])
        self.commands += [self.point(points[0]) + "D02*"]
        self.commands += [self.point(p) + "D01*" for p in points[1:]]

    def region(self, points):
        """Write one closed contour using coordinates on the Gerber file grid."""
        first,*rest = [(round(x),round(y)) for x,y in points]
        self.aperture(.01)
        self.commands.extend(("G36*",f"X{first[0]}Y{first[1]}D02*"))
        previous = first
        for x,y in (*rest,first):
            if (x,y) == previous:
                continue
            x_code = f"X{x}" if x != previous[0] else ""
            y_code = f"Y{y}" if y != previous[1] else ""
            self.commands.append(x_code+y_code+"D01*")
            previous = x,y
        self.commands.append("G37*")

    def shape(self, shape, project):
        pts = tuple(project(item) for item in shape.points)
        if shape.panel:
            coordinates = [f"X{x}Y{y}" for x,y in checked_panel(pts,self.scale,shape.name)]
            self.aperture(.01)
            self.commands += ["G36*", coordinates[0] + "D02*"]
            self.commands += [point + "D01*" for point in (*coordinates[1:], coordinates[0])]
            self.commands.append("G37*")
        elif pts[0] == pts[1]:
            self.aperture(2*shape.radius)
            self.commands.append(self.point(pts[0]) + "D03*")
        else:
            self.path(pts, 2*shape.radius)

    def finish(self):
        header = ["G04 PCB Board*", "%FSLAX46Y46*%", "%MOIN*%" if self.units == "inch" else "%MOMM*%"]
        if self.gerber_format == "x2":
            polarity = "Negative" if self.negative else "Positive"
            header.extend((f"%TF.FileFunction,{self.function}*%",f"%TF.FilePolarity,{polarity}*%"))
            if self.aligned:
                header.append("%TF.SameCoordinates*%")
        header.append("%LPD*%")
        defs = [f"%ADD{code}C,{width:.6f}*%" for width, code in self.apertures.items()]
        return ("\n".join([*header, *defs, "G01*", *self.commands, "M02*"])+"\n").encode("ascii")


def xnc(drills, project, copper_count, plated, units="mm"):
    scale = unit_scale(units)
    groups = defaultdict(list)
    for _, _, _, axis, diameter, hole_plated in drills:
        if plated == hole_plated:
            groups[round(diameter*scale,6)].append(axis)
    if not groups:
        return None

    def coordinate(p):
        x, y = project(p)
        return f"X{x*scale:.6f}Y{y*scale:.6f}"

    function = "Plated" if plated else "NonPlated"
    method = "PTH" if plated else "NPTH"
    types = [f"T{n:02d}C{size:.6f}" for n, size in enumerate(groups, 1)]
    unit_code = "INCH" if units == "inch" else "METRIC"
    data = ["M48", f"; #@! TF.FileFunction,{function},1,{copper_count},{method}", unit_code, *types, "%", "G05"]
    for n, axes in enumerate(groups.values(), 1):
        data.append(f"T{n:02d}")
        for start, stop in axes:
            if start == stop:
                data.append(coordinate(start))
            else:
                data += ["G00"+coordinate(start), "M15", "G01"+coordinate(stop), "M16", "G05"]
    return ("\n".join([*data, "M30"])+"\n").encode("ascii")


def cam_projection(board, mirror):
    x0, y0, x1, _ = board.bounds()
    settings = board.design["export_settings"]
    project_origin = settings["origin"] == "project"
    ox = 0 if project_origin else settings["offset_x_mm"]-x0
    oy = 0 if project_origin else settings["offset_y_mm"]-y0

    def project(point):
        x, y = point
        return ((x0+x1-x if mirror else x)+ox,y+oy)
    return project


def output_layer(board, layer, mirror=None, production=False):
    options = layer_options(board.design["export_settings"],layer)
    if production:
        options["mirror"] = False
        if layer in board.layers:
            options["objects"] = object_defaults(layer)
        elif layer in ("mask_top","mask_bottom"):
            options["objects"]["pad"] = True
    elif mirror is not None:
        options["mirror"] = mirror
    return options


def artwork_shapes(board, layer, data, options):
    objects = options["objects"]
    for shape in data[layer]:
        kind = shape.key[0]
        if objects.get(kind) or (kind == "via" and layer in ("mask_top","mask_bottom")):
            yield shape,True
    if objects.get("holes"):
        for key,name,net,axis,size,_ in drill_data(board):
            yield Geometry(key,net,name,axis,size/2),False


def project_shape(shape, project, options):
    x = shape.text_anchor_x
    if x is not None and options["mirror"] and not options["mirror_text"]:
        return lambda q: project((2*x-q[0],q[1]))
    return project


def write_zone_regions(image, areas, project):
    if not areas:
        return
    from .geometry_runtime import geometry
    from .zones import polygons

    geo = geometry()

    def project_to_grid(point):
        return gerber_grid(project(point),image.scale)

    projected = []
    for area in areas:
        outer,*holes = project_rings(area,project_to_grid)
        # Snap before writing regions so contours remain valid at the exported resolution.
        projected.append(geo.set_precision(geo.Polygon(outer,holes),1))
    layer = geo.union_all(projected)

    # A clear hole must be drawn before the copper islands enclosed by it.
    ordered = sorted(polygons(layer),key=lambda part:geo.Polygon(part.exterior).area,reverse=True)
    for part in ordered:
        image.polarity(True)
        image.region(part.exterior.coords)
        if part.interiors:
            image.polarity(False)
            for hole in part.interiors:
                image.region(hole.coords)


def gerber_filename(layer, numbers, gerber_format):
    if gerber_format == "x2":
        return f"L{numbers[layer]:02d}_{layer}.gbr" if layer in numbers else f"{layer}.gbr"
    extension = PROTEL_EXTENSIONS.get(layer)
    return f"board.{extension or f'G{numbers[layer]-1}'}"


def gerber_files(board, mirror=None, layers=None, include_drill=True, *, production=False, gerber_format="x2"):
    choice(gerber_format,GERBER_FORMATS,"Формат Gerber")
    layers = checked_layers(board, layers)
    data = layer_data(board,include_zone_faces=False)
    numbers = {key: i for i, key in enumerate(board.layers, 1)}
    settings = board.design["export_settings"]
    plots = {layer:output_layer(board,layer,mirror,production) for layer in layers}
    drill_mirror = bool(mirror)
    orientations = {options["mirror"] for options in plots.values()}
    if include_drill:
        orientations.add(drill_mirror)
    aligned = len(orientations) == 1
    writer = {"units":settings["units"],"g54":settings["g54"],"aligned":aligned,"gerber_format":gerber_format}

    zone_areas = defaultdict(list)
    if any(options["objects"].get("zone") for options in plots.values()):
        from .zones import fill_zones
        for island in fill_zones(board)[0]:
            if island.layer in plots and plots[island.layer]["objects"].get("zone"):
                zone_areas[island.layer].append(island.area)

    side_types = {"top": "Top", "bottom": "Bot"}
    layer_function = {"mask": "Soldermask", "silk": "Legend", "paste": "Paste"}
    files = {}
    for layer in layers:
        options = plots[layer]
        project = cam_projection(board,options["mirror"])
        filename = gerber_filename(layer,numbers,gerber_format)
        if layer in numbers:
            index = numbers[layer]
            position = side_types.get(layer, "Inr")
            image = Gerber(f"Copper,L{index},{position}",**writer)
            write_zone_regions(image,zone_areas[layer],project)
        elif layer == "outline":
            image = Gerber("Profile,NP",**writer)
            for ring in (board.design["outline"], *board.cutouts.values()):
                image.path([project(p) for p in ring],settings["outline_width_mm"],closed=True)
            files[filename] = image.finish()
            continue
        else:
            kind, side = layer.split("_")
            image = Gerber(f"{layer_function[kind]},{side_types[side]}",negative=kind == "mask",**writer)
        for shape,dark in artwork_shapes(board,layer,data,options):
            image.polarity(dark)
            image.shape(shape,project_shape(shape,project,options))
        files[filename] = image.finish()
    if include_drill:
        drills = list(drill_data(board))
        drill_project = cam_projection(board,drill_mirror)
        names = ("board-PTH.drl","board-NPTH.drl") if gerber_format == "rs274x" else ("plated.drl","nonplated.drl")
        for plated, name in zip((True,False),names):
            payload = xnc(drills,drill_project,len(numbers),plated,settings["units"])
            if payload is not None:
                files[name] = payload
    return files


def save_payload(store, summary, extension, data, path, overwrite):
    boolean(overwrite, "Замена файла")
    if path is None:
        return store.write_export(summary, extension, data)
    target = Path(path).resolve()
    if target.suffix.lower() != Path("file"+extension).suffix:
        raise LibraryError(f"Используйте расширение {extension}.")
    if target.exists() and not overwrite:
        raise LibraryError("Файл уже существует.")
    atomic_write(target, data)
    return str(target)


def export_gerber(store, project_id, expected_revision, path=None, mirror=None, draft=False, overwrite=False,
                  layers=None, include_drill=True, gerber_format=None):
    if mirror is not None:
        boolean(mirror, "Зеркало")
    boolean(draft, "Черновик")
    boolean(include_drill, "Включить сверловку")
    if gerber_format is None:
        gerber_format = "x2" if draft else DEFAULT_GERBER_FORMAT
    choice(gerber_format,GERBER_FORMATS,"Формат Gerber")
    summary, board = store.document(project_id)
    revision(summary["revision"], expected_revision)
    report, _ = inspect(board)
    store.check_schematic_source(board, report)
    if not board.design["placements"] and not draft:
        raise LibraryError("Разместите компоненты перед производственным экспортом.")
    unfinished = {"unplaced", "unrouted", "isolated_copper", "zone_empty", "schematic_unavailable"}
    if not draft and (report["errors"] or any(i["code"] in unfinished for i in report["issues"])):
        raise LibraryError("Для производственного экспорта завершите разводку и устраните ошибки DRC.")
    if layers is not None and not draft and set(checked_layers(board, layers)) != set(checked_layers(board, None)):
        raise LibraryError("Для экспорта отдельных слоёв укажите draft=true.")
    if not include_drill and not draft:
        raise LibraryError("Для экспорта Gerber без сверловки укажите draft=true.")
    if mirror and not draft:
        raise LibraryError("Зеркальный выпуск доступен в черновом режиме. Производство использует вид сверху.")
    files = gerber_files(board,mirror,layers,include_drill,production=not draft,gerber_format=gerber_format)
    settings = board.design["export_settings"]
    mirrored = [layer for layer in checked_layers(board,layers) if output_layer(board,layer,mirror,not draft)["mirror"]]
    if include_drill and settings["drill_map"] != "none":
        artifact,_ = preview_scene(board,f"drill_{settings['drill_map']}",bool(mirror))
        files["drill-map.svg"] = artifact.svg().encode("utf-8")
    if draft or gerber_format == "x2":
        data = {"title": summary["title"], "revision": expected_revision, "units":settings["units"],
                "mirror_x":bool(mirror), "mirrored_layers":mirrored, "export_settings":settings,
                "draft":draft, "source":board.design["source"], "gerber_format":gerber_format, **report}
        files["inspection.json"] = (json.dumps(data, ensure_ascii=False, indent=2)+"\n").encode("utf-8")
        warning = "ЧЕРНОВОЙ ВЫПУСК\n" if draft else ""
        orientation = ("Весь комплект зеркалирован по X." if mirror else
                       "Зеркальные слои: "+", ".join(mirrored)+". Сверловка задана в виде сверху." if mirrored else
                       "Слои и сверловка заданы в виде сверху с общим началом координат.")
        files["README.txt"] = (warning+orientation+"\n").encode()
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as target:
        for name, value in files.items():
            target.writestr(name, value)
    suffix = ".draft.zip" if draft else ".gerber.zip"
    result = save_payload(store, summary, suffix, output.getvalue(), path, overwrite)
    store.log("warning" if draft else "info", "Экспорт Gerber · " + ("черновик" if draft else "производство"), project_id)
    return {"path":result, "revision":expected_revision, "files":list(files), "gerber_format":gerber_format,
            "draft":draft,"mirror":bool(mirror),
            "mirrored_layers":mirrored,
            "errors":report["errors"], "warnings":report["warnings"]}


def export_drill(store, project_id, expected_revision, path=None, mirror=False, overwrite=False, group="all"):
    boolean(mirror, "Зеркало")
    if group not in ("all","pth","npth"):
        raise LibraryError("Группа сверловки: all, pth или npth.")
    summary, board = store.document(project_id)
    revision(summary["revision"], expected_revision)
    drills = list(drill_data(board))
    if group != "all":
        drills = [row for row in drills if row[-1] == (group == "pth")]
    if not drills:
        raise LibraryError("На плате нет выбранных отверстий для экспорта.")

    project = cam_projection(board,mirror)
    output, files = BytesIO(), []
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for plated, name in ((True, "plated.drl"), (False, "nonplated.drl")):
            data = xnc(drills,project,len(board.layers),plated,board.design["export_settings"]["units"])
            if data is not None:
                archive.writestr(name, data)
                files.append(name)
        map_type = board.design["export_settings"]["drill_map"]
        if map_type != "none" and (group == "all" or map_type in ("all",group)):
            target_map = map_type if group == "all" else group
            artifact,_ = preview_scene(board,f"drill_{target_map}",mirror)
            archive.writestr("drill-map.svg",artifact.svg().encode("utf-8"))
            files.append("drill-map.svg")
    result = save_payload(store, summary, ".drill.zip", output.getvalue(), path, overwrite)
    store.log("info", "Экспорт файлов сверловки", project_id)
    return {"path":result, "revision":expected_revision, "files":files, "mirror":mirror, "group":group,
            "units":board.design["export_settings"]["units"]}


def preview_scene(board, layer, mirror=None, data=None, production=False, *, compact_zones=True, zone_source=None):
    if mirror is not None:
        boolean(mirror, "Зеркало")
    if layer not in preview_layers(board):
        raise LibraryError("Укажите медный, технологический слой, контур или сверловку.")
    bounds = board.bounds()
    options = output_layer(board,layer,mirror,production)
    to_cam = cam_projection(board,options["mirror"])
    corners = (to_cam(bounds[:2]),to_cam(bounds[2:]))
    xs,ys = map(sorted,zip(*corners))
    low,high = xs[0],ys[1]
    width,height = xs[1]-low,high-ys[0]
    pad = 1.5
    scene = Scene(width+2*pad,height+2*pad,colors={"outline":"#244844", "context":"#b0c3c1",
                  "feature":"#0e625b", "pth":"#0e625b", "npth":"#993f2c", "clear":"#ffffff"})

    def project(point):
        x,y = to_cam(point)
        return x-low+pad,high-y+pad

    rings = (board.design["outline"],*board.cutouts.values())
    for ring in rings:
        scene.line([project(p) for p in ring], "outline" if layer == "outline" else "context",
                   board.design["export_settings"]["outline_width_mm"] if layer == "outline" else .08,closed=True)
    if layer == "outline":
        return scene,len(rings)
    if layer in DRILL_LAYERS:
        selected = [row for row in drill_data(board) if layer == "drill_all" or row[-1] == (layer == "drill_pth")]
        for _,_,_,axis,diameter,plated in selected:
            draw_geometry(scene,line_shape(*axis,diameter),project,"pth" if plated else "npth")
        return scene,len(selected)
    if data is None:
        data = layer_data(board,include_zone_faces=not compact_zones)
    shapes = artwork_shapes(board,layer,data,options)
    scale = unit_scale(board.design["export_settings"]["units"])
    holes = []
    for shape,dark in shapes:
        if not dark:
            holes.append(shape)
        elif not compact_zones or shape.key[0] != "zone":
            if shape.panel and shape.key[0] != "zone":
                checked_panel((to_cam(point) for point in shape.points),scale,shape.name)
            draw_geometry(scene,shape,project_shape(shape,project,options),"feature")
    if compact_zones and options["objects"].get("zone"):
        from .zones import fill_zones
        for island in fill_zones(board if zone_source is None else zone_source)[0]:
            if island.layer == layer:
                scene.items.append(("region",project_rings(island.area,project),"feature"))
    for shape in holes:
        draw_geometry(scene,shape,project,"clear")
    return scene,len(scene.items)-len(rings)


def preview_export(store, project_id, expected_revision, layer, mirror=None, production=False):
    summary, board = store.document(project_id)
    revision(summary["revision"],expected_revision)
    boolean(production,"Производственный режим")
    scene,count = preview_scene(board,layer,mirror,production=production)
    actual = output_layer(board,layer,mirror,production)["mirror"]
    path = store.write_export(summary, f".{layer}{'.mirror' if actual else ''}.cam.svg",scene.svg().encode("utf-8"))
    settings = board.design["export_settings"]
    return {"path":path, "revision":summary["revision"], "layer":layer, "mirror":actual,"features":count,
            "units":settings["units"], "origin":settings["origin"],"offset_mm":[settings["offset_x_mm"],settings["offset_y_mm"]]}


def print_scene(board, layers, mirror, negative, holes):
    layers = checked_layers(board, layers or ["top"])
    for value, name in ((mirror,"Зеркало"), (negative,"Негатив"), (holes,"Сверловка")):
        boolean(value, name)
    return board_scene(board, layers=layers, view=False, mirror=mirror, negative=negative, holes=holes)


def export_print(store, project_id, expected_revision, layers=None, mirror=None, negative=False, holes=True,
                 path=None, overwrite=False, open_dialog=False, owner=0):
    boolean(open_dialog, "Диалог печати")
    summary, board = store.document(project_id)
    revision(summary["revision"], expected_revision)
    if mirror is None:
        picked = checked_layers(board,layers or ["top"])
        mirror = all(output_layer(board,layer)["mirror"] for layer in picked)
    scene = print_scene(board, layers, mirror, negative, holes)
    if open_dialog:
        from SchemGpt.pcb_schematic.win_print import print_pages
        scene.actual_size = True
        orientation = "landscape" if scene.width >= scene.height else "portrait"
        paper = {"format":"A4", "orientation":orientation}
        count = print_pages([scene], [paper], summary["title"], owner=owner, monochrome=False)
        if count:
            store.log("info", "Печатная форма отправлена на принтер", project_id)
        return {"printed":count, "revision":expected_revision}
    result = save_payload(store, summary, ".print.svg", scene.svg().encode("utf-8"), path, overwrite)
    store.log("info", "Печатная форма SVG сохранена · масштаб 1:1", project_id)
    return {"path":result, "revision":expected_revision, "width_mm":scene.width, "height_mm":scene.height}
