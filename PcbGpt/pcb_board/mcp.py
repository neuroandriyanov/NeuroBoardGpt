import os
from time import monotonic, sleep

from neuroboard.desktop import WINDOW_ACTION, get_window, set_window
from neuroboard.workspace import CATALOGUE_FIELDS, PAIR, VIEWPORT_FIELDS

from LibGpt.pcb_library.geometry import LibraryError
from LibGpt.pcb_library.mcp_server import BOOLEAN, INTEGER, OBJECT, STRING, registry as library_registry, schema
from SchemGpt.pcb_schematic.ink_image import IMAGES_SCHEMA
from SchemGpt.pcb_schematic.ink_text import TEXTS_SCHEMA
from SchemGpt.pcb_schematic.mcp import INK_SETTINGS_FIELDS, drawing_result
from SchemGpt.pcb_schematic.model import choice

from . import cam, signals, view3d
from .checks import inspect
from .contact_repair import preview_contact_repair
from .copper_contacts import KINDS, count_contacts
from .model import SILK_FABRICATION, ZONE_CONTACT_KINDS, ZONE_OFFSETS, boolean, metric, xy
from .probe import BoardProbe, measure, outline_dimensions
from .silkscreen import layout_silkscreen
from .statistics import DRILL_SORT_COLUMNS, drill_sort_changes
from .store import COMPONENT_QUERY_LIMIT
from .view import board_scene, view_layers
from .zones import fill_zones, zone_summary


INSTRUCTIONS = (
    "Прочтите PcbGpt/BOARD.md и LibGpt/DESIGN.md. Начните с board_info и сверьте путь общей библиотеки. "
    "Импортируйте .pcbsch или *.pcb-net.json. Пакеты размещения и дорожек сначала проверяйте через "
    "edit_board с preview=true. Проверьте check_board и сохраните .pcbboard. "
    "Рисунки приходят через wait_board_correction. Читайте PNG перед применением и соблюдайте base_revision."
)
ARRAY = {"type": "array"}
NUM = {"type": "number"}
ZONE_GAP = {**NUM,"minimum":0,"maximum":30}
ZONE_OUTLINE = {"oneOf":[
    {**ARRAY,"minItems":3,"maxItems":1000,"items":PAIR},
    schema({"type":{**STRING,"const":"circle"},"center":PAIR,"radius_mm":NUM},("type","center","radius_mm")),
    schema({"type":{**STRING,"const":"path"},"start":PAIR,
            "segments":{**ARRAY,"items":schema({"to":PAIR,"via":PAIR},("to",))}},("type","start","segments")),
]}
ZONE_THERMAL_FIELDS = schema({
    "mode":{**STRING,"enum":["solid","thermal","none"]},
    "gap_mm":{**NUM,"minimum":.01,"maximum":10,"description":"Зазор вокруг площадки или перехода."},
    "spoke_width_mm":{**NUM,"minimum":.01,"maximum":10,"description":"Полная ширина каждой перемычки."},
    "spokes":{**INTEGER,"enum":[2,4]},"min_spokes":{**INTEGER,"minimum":1,"maximum":4},"angle":NUM,
})
NULL = {"type":"null"}
CONTACT_PATCH = {"anyOf":[ZONE_THERMAL_FIELDS,NULL]}
ZONE_FIELDS = schema({
    "net":STRING,"layer":STRING,"priority":{**INTEGER,"minimum":-1000,"maximum":1000},
    "outline":ZONE_OUTLINE,"outline_mode":{**STRING,"enum":["manual","board"]},
    "region_point":{"anyOf":[PAIR,NULL],"description":"Точка внутри нужной области после обрезки по профилю и запретам."},
    "clearance_mm":ZONE_GAP, **{field:ZONE_GAP for field in ZONE_OFFSETS},
    "keepout_clearances_mm":{"anyOf":[{"type":"object","additionalProperties":{"anyOf":[ZONE_GAP,NULL]}},NULL]},
    "min_width_mm":{**ZONE_GAP,"description":"Удалять медь уже этой ширины. 0 отключает подрезку по ширине."},
    "corner_radius_mm":{**ZONE_GAP,"description":"Радиус подрезки острых выступов."},
    "min_area_mm2":{**NUM,"minimum":0,"maximum":1e6},"keep_islands":BOOLEAN,
    "thermal":CONTACT_PATCH,
    "thermal_by_kind":{"anyOf":[schema({kind:CONTACT_PATCH for kind in ZONE_CONTACT_KINDS}),NULL]},
    **{field:{"anyOf":[{"type":"object","additionalProperties":CONTACT_PATCH},NULL]}
       for field in ("connections","via_connections")},
})
KEEPOUT_FIELDS = schema({
    "outline":{**ARRAY,"minItems":3,"maxItems":1000,"items":PAIR},"label":STRING,"visible":BOOLEAN,
    "layers":{"type":["array","null"],"items":STRING,"minItems":1},
    "kinds":{**ARRAY,"items":{**STRING,"enum":["pad","track","via","zone"]}},
    "nets":{**ARRAY,"items":STRING},"except_nets":{**ARRAY,"items":STRING},
})
ZONE_CHANGES = {kind:{"type":"object","additionalProperties":{"anyOf":[fields,NULL]}}
                for kind,fields in (("zones",ZONE_FIELDS),("keepouts",KEEPOUT_FIELDS))}
SILK_LABEL_FIELDS = schema({
    field:{"anyOf":[kind,NULL]} for field,kind in {
        "at":PAIR,"angle_deg":NUM,"height_mm":NUM,"width_mm":NUM,"scale":NUM,"mirror_x":BOOLEAN,"visible":BOOLEAN,
    }.items()
})
SILK_LABELS = {"type":"object","additionalProperties":{"anyOf":[SILK_LABEL_FIELDS,NULL]}}
SILK_MARKING_COMMON = {"side":{**STRING,"enum":["top","bottom"]},"width_mm":NUM}
SILK_MARKINGS = {"type":"object","additionalProperties":{"oneOf":[
    schema({**SILK_MARKING_COMMON,"kind":{**STRING,"const":"text"},"text":{**STRING,"maxLength":160},
            "at":PAIR,"angle_deg":NUM,"height_mm":NUM},("kind","text","at")),
    schema({**SILK_MARKING_COMMON,"kind":{**STRING,"const":"line"},"closed":BOOLEAN,
            "points":{**ARRAY,"minItems":2,"maxItems":300,"items":PAIR}},("kind","points")),
    NULL,
]}}


def registry(store):
    source = library_registry(store.library)
    tools = {key: source[key] for key in ("library_info", "search_components", "get_component", "list_profiles")}
    board = {"project_id": STRING}
    rev = {**board, "expected_revision": INTEGER}
    changed = {**rev, "changes": {**OBJECT,"properties":{**ZONE_CHANGES,"silk_labels":SILK_LABELS,
                                                       "silk_markings":SILK_MARKINGS}}, "snap": BOOLEAN,
               "correction_id": STRING, "result": STRING}

    def add(name, title, fields, required, handler, read=False):
        tools[name] = ({"name": name, "description": title, "inputSchema": schema(fields, required),
                        "annotations": {"readOnlyHint": read, "openWorldHint": False}}, handler)

    def check(project_id, level=None, offset=0, limit=100, schematic_path=None, with_connectivity=False):
        if level not in (None, "error", "warning") or type(offset) is not int or not 0 <= offset or (
            type(limit) is not int or not 1 <= limit <= 500
        ):
            raise LibraryError("Укажите уровень error или warning, offset от 0 и limit до 500.")
        boolean(with_connectivity,"Группы соединений")
        summary, doc = store.document(project_id)
        report, _ = inspect(doc, include_connectivity=with_connectivity)
        store.check_schematic_source(doc, report, schematic_path)
        rows = report.pop("issues")
        rows = [row for row in rows if level is None or row["level"] == level]
        return {**summary, **report, "total": len(rows), "items": rows[offset:offset+limit],
                "next_offset": offset+limit if len(rows) > offset+limit else None}

    def contacts(project_id, layer=None, kind=None, offset=0, limit=100):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 500:
            raise LibraryError("Укажите offset от 0 и limit от 1 до 500.")
        summary, doc = store.document(project_id)
        if layer is not None:
            choice(layer, doc.layers, "Слой меди")
        if kind is not None:
            choice(kind, KINDS, "Тип примыкания")
        result = dict(count_contacts(doc))
        rows = [row for row in result.pop("issues")
                if (layer is None or row["layer"] == layer) and (kind is None or row["kind"] == kind)]
        return {**summary, **result, "total": len(rows), "items": rows[offset:offset+limit],
                "next_offset": offset+limit if len(rows) > offset+limit else None}

    def net(project_id, name):
        summary, doc = store.document(project_id)
        if name not in doc.nets:
            raise LibraryError(f"Цепь {name} отсутствует.")
        definition = doc.nets[name]
        rule = doc.rule(name)
        return {"revision": summary["revision"], "name": name, **definition, "rule": rule,
                "trace_style":doc.design["trace_styles"][rule["trace"]],
                "via_style":doc.design["via_styles"][rule["via"]],
                "placed_pads": [pad for p in definition["pads"] for pad in doc.pads_by_number.get(tuple(p), ())],
                "tracks": {k: v for k, v in doc.design["tracks"].items() if v["net"] == name},
                "vias": {k: v for k, v in doc.design["vias"].items() if v["net"] == name},
                "zones": {k:{"layer":v["layer"],"priority":v["priority"]}
                          for k,v in doc.design["zones"].items() if v["net"] == name}}

    def visible_layers(project_id, doc, layers):
        if layers is None:
            return store.get_board_view(project_id)["visible"]
        options = view_layers(doc.design["layers"])
        if not isinstance(layers,list) or any(not isinstance(key,str) or key not in options for key in layers):
            raise LibraryError("Укажите ID слоёв или элементов поля.")
        return layers

    def render(project_id, layers=None):
        summary, doc = store.document(project_id)
        layers = visible_layers(project_id,doc,layers)
        connected = inspect(doc)[1] if "airwires" in layers else None
        scene = board_scene(doc, layers=layers, connections=connected)
        path = store.write_export(summary, ".board.svg", scene.svg().encode("utf-8"))
        return {"path": path, "revision": summary["revision"]}

    def clearances(project_id):
        summary, doc = store.document(project_id)
        return {"revision":summary["revision"],"min_copper_gap_mm":doc.design["fabrication"]["min_copper_gap_mm"],
                "trace_styles":doc.design["trace_styles"],"net_rules":doc.design["rules"],
                "component_clearances":doc.design["component_clearances"],"effective_by_ref":doc.component_clearances}

    def silkscreen(project_id, with_strokes=False):
        boolean(with_strokes,"Линии шелкографии")
        summary,doc = store.document(project_id)
        result = layout_silkscreen(doc)
        value = {"revision":summary["revision"],
                 "fabrication":{key:doc.design["fabrication"][key] for key in SILK_FABRICATION},
                 "references":result["references"],"overrides":doc.design["silk_references"],
                 "labels":result["labels"],"label_overrides":doc.design["silk_labels"],"markings":result["markings"],
                 "omitted_text":result["omitted_text"],"issues":result["issues"]}
        if with_strokes:
            value["layers"] = {f"silk_{side}":[{"id":shape.key,"text":shape.name,"points":shape.points,
                                               "width_mm":2*shape.radius} for shape in artwork]
                               for side,artwork in result["artwork"].items()}
        return value

    def probe_at(project_id, at=None, mode="net", anchor=None, tolerance_mm=.5, layers=None):
        choice(mode,("net","measure"),"Режим осмотра")
        if at is None and (mode == "net" or anchor is not None):
            raise LibraryError("Укажите at для осмотра цепи или измерения пары объектов.")
        point = xy(at) if at is not None else None
        radius = metric(tolerance_mm,"Допуск наведения",0,20)
        summary,doc = store.document(project_id)
        layers = visible_layers(project_id,doc,layers)
        result = {"revision":summary["revision"],"mode":mode,"at":point}
        if point is None:
            return {**result,"outline":outline_dimensions(doc.design["outline"]),"hole":None,
                    "feature":None,"other":None,"measurement":None}
        connected = inspect(doc)[1] if "airwires" in layers else None
        scene = board_scene(doc,layers=layers,connections=connected,inspectable=True)
        probe = BoardProbe(*scene.probe_data)
        if mode == "net":
            if anchor is not None:
                raise LibraryError("Точка anchor используется при измерении.")
            item = probe.pick(point,radius,"net")
            name = item.copper.net if item is not None else None
            return {**result,"feature":item.info() if item is not None else None,"net":name,
                    "components":probe.references(name) if name is not None else [],
                    "features":[feature.info() for feature in probe.net_features[name]]}
        first = probe.pick(xy(anchor),radius,"measure") if anchor is not None else None
        if anchor is not None and first is None:
            raise LibraryError("Возле anchor нет площадки, перехода или дорожки на видимом слое.")
        a,b = probe.subject(point,radius,first)
        return {**result,"outline":probe.dimensions,"hole":probe.hole_at(point) if anchor is None else None,
                "feature":a.info() if a is not None else None,"other":b.info() if b is not None else None,
                "measurement":measure(a,b,point) if b is not None else None}

    def wait(project_id, after_sequence=0, timeout_ms=15000):
        if type(after_sequence) is not int or after_sequence < 0 or type(timeout_ms) is not int or not 0 <= timeout_ms <= 15000:
            raise LibraryError("Укажите after_sequence от 0 и timeout_ms до 15000.")
        end = monotonic()+timeout_ms/1000
        while True:
            value = store.next_correction(project_id, after_sequence)
            left = end-monotonic()
            if value is not None or left <= 0:
                return {"correction": value}
            sleep(min(left,.18))

    def apply(project_id, expected_revision, changes, correction_id, snap=False, result=None):
        return store.edit_board(project_id, expected_revision, changes, False, snap, correction_id, result)

    def gerber(**args):
        return cam.export_gerber(store, **args)

    def printing(**args):
        return cam.export_print(store, **args)

    def set_3d_view(project_id, visible=None, **changes):
        result = store.set_board_3d_view(project_id,visible,**changes)
        if visible:
            result["desktop"] = set_window(store,"board","show")
        return result

    def editor_pid():
        return get_window(store)["pid"] if os.name == "nt" else None

    def get_statistics(project_id):
        return store.get_board_statistics(project_id,editor_pid=editor_pid())

    def set_statistics_window(project_id, visible=None, sort_by=None, descending=None):
        desktop = None
        if visible is True:
            drill_sort_changes(sort_by,descending)
            with store.connect() as db:
                store.row(db,project_id)
            desktop = set_window(store,"board","show")
            if not desktop["pid"]:
                raise LibraryError("Не удалось открыть редактор плат. Повторите команду.")
        elif os.name == "nt":
            desktop = get_window(store)
        result = store.set_board_statistics_window(project_id,visible,editor_pid=desktop["pid"] if desktop else None,
                                                   sort_by=sort_by,descending=descending)
        if visible is True:
            result["desktop"] = desktop
        return result

    def zones(project_id, with_rings=False, with_details=False):
        boolean(with_rings,"Контуры меди")
        boolean(with_details,"Подробности заливки")
        summary, doc = store.document(project_id)
        result = {"revision":summary["revision"],"zones":doc.design["zones"],
                  "copper":zone_summary(doc,with_rings,with_details=with_details)}
        if with_details:
            result["issues"] = [{"code":code,"message":message,"objects":objects,"layer":layer,"level":"warning"}
                                for code,message,objects,layer in fill_zones(doc)[1]]
        return result

    def preview_zones(project_id, expected_revision, changes, with_rings=True, with_details=True):
        boolean(with_rings,"Контуры меди")
        boolean(with_details,"Подробности заливки")
        doc, result = store.zone_draft(project_id,expected_revision,changes)
        return {**result,"zones":doc.design["zones"],"keepouts":doc.design["keepouts"],
                "copper":zone_summary(doc,with_rings,with_details=with_details)}

    def export_settings(project_id):
        summary, doc = store.document(project_id)
        return {**summary,"export_settings":doc.design["export_settings"],
                "gerber_formats":list(cam.GERBER_FORMATS),"default_gerber_format":cam.DEFAULT_GERBER_FORMAT,
                "fabrication":{key:doc.design["fabrication"][key] for key in
                               ("mask_expansion_mm","paste_reduction_mm","paste_smd_only")},
                "via_styles":doc.design["via_styles"],
                "layers":{key:{"name":name,"draft":cam.output_layer(doc,key),
                               "production":cam.output_layer(doc,key,production=True)}
                          for key,name in cam.preview_layers(doc).items()}}

    add("board_info", "Пути общей библиотеки, активная плата и шаги сетки.", {}, (),
        lambda: store.board_info(editor_pid=editor_pid()), True)
    add("get_board_window", "Состояние окна редактора плат.", {}, (), lambda: get_window(store), True)
    add("set_board_window", "Показать, скрыть или закрыть окно редактора плат.", {"action": WINDOW_ACTION}, ("action",),
        lambda action: set_window(store, "board", action))
    add("list_boards", "Список плат и ревизий.", {}, (), store.list, True)
    add("create_board", "Создать плату. Поле path записывает переносимый файл .pcbboard.",
        {"title":STRING,"path":STRING,"overwrite":BOOLEAN,"activate":BOOLEAN}, (), store.create)
    add("select_board", "Открыть плату. sketch открывает окно эскиза, correction включает выбор точки для правки.",
        {**board,"mode":{**STRING,"enum":["sheet","sketch","correction"]}}, board, store.select)
    add("open_board_file", "Открыть переносимую плату .pcbboard и проверить ссылки на библиотеку.",
        {"path":STRING}, ("path",), store.open_file)
    add("save_board_file", "Сохранить .pcbboard по связанному или указанному пути.",
        {**rev,"path":STRING,"overwrite":BOOLEAN}, rev, store.save_file)
    add("import_board_schematic", "Импортировать .pcbsch или *.pcb-net.json. ID и ревизия обновляют существующую плату. "
        "preview=true перечисляет изменения до записи. reset_routes=true удаляет всю разводку.",
        {**rev,"path":STRING,"reset_routes":BOOLEAN,"title":STRING,"preview":BOOLEAN,"source_token":STRING},
        ("path",), store.import_schematic)
    add("rebuild_board_from_schematic", "Сверить плату с последней версией связанной схемы или с указанным path. "
        "Сохраняет размещение и разводку при изменении диаметра круглых отверстий под выводы и при металлизации "
        "существующих крепёжных отверстий площадками без цепи. tracks принимает локальные правки дорожек по ID. "
        "Предпросмотр таких изменений включает DRC. Для применения передайте preview=false, ревизию платы, "
        "source_token и тот же пакет дорожек. correction_id закрывает правку при записи платы.",
        {**rev,"path":STRING,"preview":BOOLEAN,"source_token":STRING,"tracks":OBJECT,"correction_id":STRING},
        rev, store.rebuild_schematic)
    add("get_board", "Геометрия платы, компоненты, связи, координаты площадок, нити и DRC.",
        board, board, store.get_board, True)
    add("get_board_statistics", "Количество компонентов по типу монтажа, площадок пайки, цепей и переходов. "
        "Сверловка в миллиметрах в порядке, выбранном для окна «Информация о плате».",board,board,get_statistics,True)
    add("set_board_statistics_window", "Настроить сортировку сверловки или видимость окна «Информация о плате». "
        "visible=true выбирает плату и открывает окно.",
        {**board,"visible":BOOLEAN,"sort_by":{**STRING,"enum":list(DRILL_SORT_COLUMNS)},"descending":BOOLEAN},
        board,set_statistics_window)
    add("list_board_components", "Позиции платы, посадочные карточки и координаты. Поиск по ref, mpn, номиналу или типу монтажа.",
        {**board,"query":STRING,"offset":INTEGER,"limit":INTEGER}, board, store.list_board_components, True)
    add("get_board_component", "Получить корпус, координаты и физические слои всех площадок по ref.",
        {**board,"ref":STRING}, (*board,"ref"), store.get_board_component, True)
    add("get_board_view", "Слои, положение поля, поиск, режим осмотра, указанные область заливки и дефект меди.",
        board, board, store.get_board_view, True)
    add("set_board_view", "Изменить слои, положение поля, выбранный компонент или режим осмотра. "
        "component_query находит компонент и подсвечивает его красным. Пустая строка очищает поиск и подсветку. "
        "Ревизия геометрии сохраняется.",
        {**board, "visible": ARRAY, **VIEWPORT_FIELDS, **CATALOGUE_FIELDS,
         "component_query": {**STRING,"maxLength":COMPONENT_QUERY_LIMIT},
         "zone_context":{"anyOf":[schema({"zone_id":STRING,"layer":STRING,"net":STRING,
                                          "region_point":{"anyOf":[PAIR,NULL]}},("zone_id","layer","net")),NULL]},
         "contact_context":{"anyOf":[schema({"id":INTEGER,"revision":INTEGER,"layer":STRING,"at":PAIR},
                                             ("id","revision","layer","at")),NULL]},
         "component_ref": {"type": ["string", "null"]}, "probe_mode": {"enum": [None, "net", "measure"]}},
        board, store.set_board_view)
    add("get_board_3d_view", "Прочитать состояние окна 3D, ракурс, масштаб, сдвиг и толщину текстолита в мм.",
        board, board, store.get_board_3d_view, True)
    add("set_board_3d_view", "Показать или закрыть окно 3D-просмотра и настроить камеру. visible=true выбирает эту плату. "
        "Настройки 3D не меняют ревизию платы.", {**board,"visible":BOOLEAN,**view3d.VIEW_3D_FIELDS},board,set_3d_view)
    pixels = {**INTEGER,"minimum":320,"maximum":2800}
    add("export_board_3d_view", "Сохранить PNG текущего ракурса с линейками или открыть печать Windows с open_dialog=true.",
        {**rev,"path":STRING,"overwrite":BOOLEAN,"open_dialog":BOOLEAN,"width_px":pixels,"height_px":pixels},
        rev, lambda **args: view3d.export_view(store,**args))
    add("get_board_net", "Физические площадки, дорожки, переходы, идентификаторы полигонов и правила цепи.",
        {**board,"name":STRING}, (*board,"name"), net, True)
    add("edit_board", "Пакет размещения и разводки. changes: placements, tracks, vias, holes, outline, cutouts, zones, keepouts, "
        "grid_mm, custom_grid_mm, layers, colors, trace_styles, via_styles, rules, component_clearances, fabrication, "
        "silk_references, silk_labels, silk_markings, export_settings. Маркировка платы silk_markings по ID "
        "принимает надпись или линию целиком. null удаляет маркировку. Надписи по ref или по id из get_board_silkscreen "
        "принимают at, angle_deg, height_mm, width_mm, scale и mirror_x. null сбрасывает поле или всю настройку. "
        "У библиотечных подписей silk_labels видимость можно переключать через visible. "
        "Правила зазоров выбираются по ref и/или mpn. inside_gap_mm действует между площадками одного корпуса, "
        "pad_clearance_mm задаёт собственный зазор от площадок до меди. Контур и вырезы "
        "принимают точки, circle или path с дугами. Для дорожки widths_mm задаёт ширину каждого участка; "
        "null использует общую ширину. preview по умолчанию true. snap привязывает свободные точки к сетке. "
        "zones по ID задаёт слой, цепь, контур, отступы, подрезку и термобарьеры. "
        "keepouts по ID задаёт outline, label и необязательный список layers. "
        "kinds ограничивает типы меди, nets и except_nets фильтруют цепи, visible управляет показом. "
        "В placements/tracks/vias/holes/cutouts/zones/keepouts null удаляет запись. Слои и правила заменяются целиком.",
        {**changed,"preview":BOOLEAN}, (*rev,"changes"), store.edit_board)
    add("get_board_zones", "Получить настройки полигонов, площадь и число островков по каждому. "
        "with_rings добавляет итоговые границы, with_details добавляет контакты, спицы, отступы и удалённые островки.",
        {**board,"with_rings":BOOLEAN,"with_details":BOOLEAN}, board, zones, True)
    add("preview_board_zones", "Рассчитать итоговую медь и DRC для пакета changes.zones и changes.keepouts без записи. "
        "Возвращает параметры, контуры, отступы и спицы. Ошибки copper_keepout для заливок добавляют "
        "координаты at и зазоры actual_mm и required_mm. Применяйте тот же пакет через edit_board с expected_revision.",
        {**rev,"changes":schema(ZONE_CHANGES),"with_rings":BOOLEAN,"with_details":BOOLEAN},
        (*rev,"changes"),preview_zones,True)
    add("get_board_keepouts", "Получить контуры зон запрета меди и области действия по слоям, цепям и типу объектов.",
        board,board,store.get_board_keepouts,True)
    add("calculate_board_impedance", "Оценить импеданс и задержку по стеку. kind: microstrip или stripline. "
        "height_mm от поверхности меди до плоскости. gap_mm между краями пары. Укажите ширину или целевой импеданс.",
        {"kind":STRING,"er":NUM,"height_mm":NUM,"thickness_mm":NUM,"width_mm":NUM,"gap_mm":NUM,
         "target_ohm":NUM,"length_mm":NUM}, ("kind","er","height_mm"), signals.impedance, True)
    pair = {"pair_id":STRING,"positive":STRING,"negative":STRING,"layer":STRING,"centerline":ARRAY,
            "width_mm":NUM,"gap_mm":NUM}
    add("route_board_pair", "Построить две дорожки по осевой линии и измерить длины, минимальный зазор и перекос. "
        "preview=false сохраняет при отсутствии ошибок DRC и выполнении max_skew_mm, если он задан.",
        {**rev,**pair,"max_skew_mm":NUM,"preview":BOOLEAN}, (*rev,*pair), lambda **args: signals.route_pair(store,**args))
    add("tune_board_delay", "Добавить меандр на участке дорожки. segment отсчитывается от нуля. Укажите "
        "added_length_mm или target_delay_ps вместе со стеком kind, er, height_mm, thickness_mm. "
        "preview=false сохраняет при отсутствии ошибок DRC.",
        {**rev,"track_id":STRING,"segment":INTEGER,"turns":INTEGER,"pitch_mm":NUM,"side":STRING,
         "added_length_mm":NUM,"target_delay_ps":NUM,"stackup":OBJECT,"preview":BOOLEAN},
        (*rev,"track_id","segment","turns","pitch_mm"), lambda **args: signals.delay_line(store,**args))
    add("arrange_board", "Рядная раскладка неразмещённых корпусов. at — верхний левый угол в координатах платы.",
        {**rev,"at":ARRAY,"width":NUM,"gap":NUM,"preview":BOOLEAN}, rev, store.arrange_board)
    add("check_board", "Проверить условия DRC, разрывы, изолированную медь и соответствие схеме. "
        "schematic_path задаёт файл для сверки, with_connectivity=true возвращает группы площадок по цепям.",
        {**board,"level":STRING,"offset":INTEGER,"limit":INTEGER,"schematic_path":STRING,
         "with_connectivity":BOOLEAN}, board, check, True)
    add("check_board_contacts", "Сосчитать площадки, переходы, дорожки и примыкания по слоям. "
        "Находит касания, слабые перекрытия, заходы мимо центра и просветы в меди одной цепи. "
        "layer и kind фильтруют список дефектов. Координаты и ID примыканий относятся к возвращённой ревизии.",
        {**board,"layer":STRING,"kind":{**STRING,"enum":list(KINDS)},"offset":INTEGER,"limit":INTEGER},
        board, contacts, True)
    add("preview_board_contact_repair", "Подобрать локальное исправление дефекта из check_board_contacts. "
        "Возвращает changes для edit_board, результат DRC и safe_to_apply. При отсутствии допустимого "
        "перестроения возвращает manual_required.",
        {**rev,"contact_id":{**INTEGER,"minimum":1}}, (*rev,"contact_id"),
        lambda **args: preview_contact_repair(store, **args), True)
    add("get_board_clearances", "Получить технологический минимум, зазоры стилей цепей и правила компонентов.",
        board,board,clearances,True)
    add("get_board_silkscreen", "Получить технологию шелкографии, поз. обозначения с координатами и замечания. "
        "with_strokes=true также возвращает линии реальных слоёв.",
        {**board,"with_strokes":BOOLEAN},board,silkscreen,True)
    add("inspect_board_at", "Осмотреть геометрию платы в мм. mode=net возвращает цепь около at. "
        "mode=measure без at возвращает габариты контура. Укажите at внутри видимого отверстия для диаметра и расстояний до контура. "
        "Для меди возвращаются размеры или зазор между объектами. anchor фиксирует первый объект.",
        {**board,"at":{**PAIR,"description":"Точка в мм. Опустите при mode=measure для одних габаритов контура."},
         "mode":{**STRING,"enum":["net","measure"]},"anchor":PAIR,"tolerance_mm":NUM,
         "layers":{**ARRAY,"items":STRING,"description":"Укажите drill для измерения сверловки. По умолчанию используются видимые слои."}},
        board,probe_at,True)
    add("render_board", "Экспортировать SVG вида платы и нитей связи.",
        {**board,"layers":ARRAY}, board, render)
    add("export_board_routing", "Сохранить компактное задание JSON с координатами площадок, слоями, препятствиями, "
        "правилами, трассами и незавершёнными связями. nets ограничивает целевые цепи.",
        {**rev,"nets":ARRAY}, rev, store.export_board_routing)
    add("get_board_routing_format", "Прочитать описание файлов задания и результата трассировки JSON с примерами.",
        {},(),store.get_board_routing_format,True)
    add("clear_board_routes", "Удалить все дорожки и переходы, сохранив цепи, компоненты и остальные объекты платы. "
        "По умолчанию вернёт предпросмотр. Для удаления передайте preview=false.",
        {**rev, "preview": BOOLEAN}, rev, store.clear_board_routes)
    add("export_board_dsn", "Выгрузить плату и правила трассировки в пару Specctra DSN и DO. "
        "path задаёт файл .dsn, рядом создаётся одноимённый .do. Без path используется каталог экспорта.",
        {**rev, "path": STRING, "overwrite": BOOLEAN}, rev, store.export_board_dsn)
    add("import_board_ses", "Принять дорожки и переходы Specctra SES и заменить разводку цепей из файла. "
        "preview=false применяет результат после DRC. Передайте source_token из предпросмотра "
        "для проверки неизменности файла SES.",
        {**rev, "path": STRING, "preview": BOOLEAN, "require_complete": BOOLEAN, "source_token": STRING},
        (*rev, "path"), store.import_board_ses)
    add("import_board_routing", "Прочитать файл pcb-routing-result. Проверяет ревизию и DRC. "
        "preview=false применяет дорожки и переходы при отсутствии ошибок. "
        "require_complete=true запрещает запись при незавершённых связях, неразмещённых корпусах или изолированной меди.",
        {**rev,"path":STRING,"preview":BOOLEAN,"snap":BOOLEAN,"require_complete":BOOLEAN},
        (*rev,"path"), store.import_board_routing)
    add("get_board_export_settings", "Общие настройки выпуска, настройки каждого слоя, стили переходов "
        "и технологические параметры маски и пасты. Меняйте через edit_board.",
        board,board,export_settings,True)
    add("preview_board_export", "SVG выбранного слоя Gerber, контура или сверловки drill_pth, drill_npth, drill_all. "
        "production=true показывает производственные настройки. mirror переопределяет ориентацию черновика.",
        {**rev,"layer":STRING,"mirror":BOOLEAN,"production":BOOLEAN}, (*rev,"layer"),
        lambda **args: cam.preview_export(store,**args))
    add("export_board_gerber", "Экспортировать ZIP Gerber и сверловки. Для производства по умолчанию используется "
        "RS-274X с именами Protel. gerber_format=x2 добавляет атрибуты Gerber X2. Производство использует общее "
        "начало и вид сверху. mirror зеркалирует весь черновой комплект. Отдельные слои доступны в черновом режиме.",
        {**rev,"path":STRING,"mirror":BOOLEAN,"draft":BOOLEAN,"overwrite":BOOLEAN,"layers":ARRAY,
         "include_drill":BOOLEAN,"gerber_format":{**STRING,"enum":list(cam.GERBER_FORMATS)}}, rev, gerber)
    add("export_board_drill", "Экспортировать XNC файлы в ZIP. group: all, pth или npth.",
        {**rev,"path":STRING,"mirror":BOOLEAN,"overwrite":BOOLEAN,"group":STRING}, rev,
        lambda **args: cam.export_drill(store, **args))
    add("export_board_print", "Подготовить SVG 1:1 или открыть принтер Windows. layers, mirror, negative и holes задают изображение.",
        {**rev,"layers":ARRAY,"mirror":BOOLEAN,"negative":BOOLEAN,"holes":BOOLEAN,"path":STRING,
         "overwrite":BOOLEAN,"open_dialog":BOOLEAN}, rev, printing)
    add("get_board_ink_settings", "Получить толщину пера и запомненное положение окон эскиза и правки платы.",
        {}, (), store.ink_settings, True)
    add("set_board_ink_settings", "Сохранить толщину пера, размер и положение окон эскиза и правки платы.",
        INK_SETTINGS_FIELDS, (), store.set_ink_settings)
    add("submit_board_sketch", "Отправить эскиз со штрихами, текстом или изображениями. Поле 1200×800.",
        {**rev,"strokes":ARRAY,"texts":TEXTS_SCHEMA,"images":IMAGES_SCHEMA,"submission_id":STRING}, (*rev,"strokes"), store.submit_sketch)
    add("submit_board_correction", "Отправить рисунок, текст или изображения с отметкой X,Y в миллиметрах платы, Y вверх.",
        {**rev,"x":NUM,"y":NUM,"strokes":ARRAY,"texts":TEXTS_SCHEMA,"images":IMAGES_SCHEMA,"submission_id":STRING},
        (*rev,"x","y","strokes"), store.submit_board_correction)
    add("wait_board_correction", "Ждать до 15 секунд эскиз или правку.",
        {**board,"after_sequence":INTEGER,"timeout_ms":INTEGER}, board, wait, True)
    add("list_board_corrections", "Прочитать очередь эскизов и правок.",
        {**board,"status":STRING,"after_sequence":INTEGER,"limit":INTEGER}, board, store.corrections, True)
    add("get_board_correction", "Получить итоговый PNG и отметку. include_image_data=true добавляет исходные PNG вставок.",
        {"correction_id":STRING,"include_image_data":BOOLEAN},("correction_id",),lambda **args:drawing_result(store,**args))
    add("clarify_board_correction", "Отметить правку, требующую уточнения.", {"correction_id":STRING},
        ("correction_id",), store.clarify_correction)
    add("apply_board_correction", "Сохранить пакет изменений и закрыть рисунок той же ревизии.",
        changed, (*rev,"changes","correction_id"), apply)
    add("list_board_events", "Журнал платы и архив событий.",
        {"limit":INTEGER,"before":INTEGER,"archived":BOOLEAN}, (), store.events, True)
    return tools
