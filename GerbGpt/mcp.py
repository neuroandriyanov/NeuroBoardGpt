from io import BytesIO

from LibGpt.pcb_library.mcp_server import BOOLEAN, INTEGER, STRING, ImageResult, schema
from neuroboard.desktop import WINDOW_ACTION, get_window
from neuroboard.workspace import PAIR

from .desktop import control_window
from .inspect import KINDS, MEASUREMENT_MODES, check_project, get_feature, get_layer, object_info, pick, search, snap_point
from .render import Renderer
from .session import write_result
from .view import SCALE_LIMIT, SIZE_LIMIT, SNAP_MODES, UNITS, VIEW_MODES, Camera, boolean, choice, integer, number, point


INSTRUCTIONS = ("Прочитайте GerbGpt/README.md и начните с gerber_info. Откройте ZIP PcbGpt, Gerber, сверловку или сеанс. "
                "Проверьте результат через get_gerber_load и check_gerber. "
                "Координаты и результаты измерений в MCP задаются в миллиметрах. "
                "Окно GerbGpt использует тот же вид, выбранные объекты и измерения.")
NUM = {"type": "number"}
BOUNDS = {"type": "array", "minItems": 4, "maxItems": 4, "items": NUM}
OBJECT_REF = schema({"layer_id": STRING, "object_id": {**INTEGER, "minimum": 1}}, ("layer_id", "object_id"))
EXPECT = {"expected_project": STRING, "expected_revision": {**INTEGER, "minimum": 0}}
LAYER = {"layer_id": STRING}
JOB = {"load_id": STRING}
WORK = {"wait": BOOLEAN}
PAGE = {"offset": {**INTEGER, "minimum": 0}, "limit": {**INTEGER, "minimum": 1, "maximum": 200}}
PNG = {"width": {**INTEGER, "minimum": SIZE_LIMIT[0], "maximum": SIZE_LIMIT[1]},
       "height": {**INTEGER, "minimum": SIZE_LIMIT[0], "maximum": SIZE_LIMIT[1]}}
OUTPUT = {"path": STRING, "overwrite": BOOLEAN}
ALPHA = {**NUM, "minimum": 0, "maximum": 1}


def nullable(value):
    return {"anyOf": [value, {"type": "null"}]}


def array(items, maximum, minimum=0):
    return {"type": "array", "items": items, "minItems": minimum, "maxItems": maximum}


VIEW = schema({
    "active_layer": STRING, "center_mm": nullable(PAIR),
    "scale_px_mm": nullable({**NUM, "minimum": SCALE_LIMIT[0], "maximum": SCALE_LIMIT[1]}),
    "fit_bounds_mm": nullable(BOUNDS), "size_px": array(PNG["width"], 2, 2), "mirror": BOOLEAN,
    "grid": BOOLEAN, "grid_mm": {**NUM, "minimum": 0.0001, "maximum": 10000},
    "units": {**STRING, "enum": list(UNITS)}, "solo": BOOLEAN, "other_opacity": ALPHA,
    "compare": nullable(array(STRING, 2, 2)), "snap": {**STRING, "enum": list(SNAP_MODES)},
    "mode": {**STRING, "enum": list(VIEW_MODES)},
})
STYLE = schema({"visible": BOOLEAN, "opacity": ALPHA, "color": {**STRING, "pattern": "^#[0-9a-fA-F]{6}$"},
                "inverted": BOOLEAN})
SELECTION = schema({"at_mm": nullable(PAIR), "area_mm": nullable(BOUNDS), "objects": array(OBJECT_REF, 20),
                    "note": {**STRING, "maxLength": 1000}})


def registry(session):
    tools = {}
    renderer = Renderer()

    def add(name, description, fields, required, handler, *, read=False):
        tools[name] = ({"name": name, "description": description, "inputSchema": schema(fields, required),
                        "annotations": {"readOnlyHint": read, "destructiveHint": False, "openWorldHint": False}}, handler)

    def get_view():
        summary, view = session.snapshot()
        camera = Camera.from_view(view, summary["bounds_mm"], *view["size_px"])
        return {"project_id": summary["id"], "view": view, "viewport_bounds_mm": camera.world_bounds(),
                "effective_center_mm": camera.center, "effective_scale_px_mm": camera.scale}

    def list_layers():
        summary, view = session.snapshot()
        layers = {row["id"]: row for row in summary["layers"]}
        return {"project_id": summary["id"], "active_layer": view["active_layer"],
                "layers": [{**layers[key], **view["layers"][key]} for key in view["order"]]}

    def layer_details(layer_id):
        summary, view = session.snapshot()
        layer = get_layer(session.project_data(summary), layer_id)
        return {"project_id": summary["id"], "layer": {**layer.summary(), **view["layers"][layer.id]}, "codes": layer.tools}

    def find_objects(query="", layer_id=None, kind=None, offset=0, limit=60):
        if not isinstance(query, str) or len(query) > 200:
            raise ValueError("Запрос должен содержать до 200 символов.")
        if kind is not None:
            choice(kind, KINDS, "Неизвестный тип объекта")
        offset, limit = integer(offset, 0, 30_000_000, "Смещение"), integer(limit, 1, 200, "Размер страницы")
        summary, _ = session.snapshot()
        return {"project_id": summary["id"], **search(session.project_data(summary), query=query, layer_id=layer_id,
                                                     kind=kind, offset=offset, limit=limit)}

    def at(point_mm, tolerance_mm=0.15, layer_id=None, snap=None, select=False, limit=10):
        q = point(point_mm)
        tolerance = number(tolerance_mm, 0, 10000, "Допуск выбора")
        limit = integer(limit, 1, 100, "Число объектов")
        boolean(select)
        summary, view = session.snapshot()
        project = session.project_data(summary)
        mode = view["snap"] if snap is None else choice(snap, SNAP_MODES, "Неизвестная привязка")
        snap_result = snap_point(project, view, q, tolerance, mode, layer_id)
        hits = pick(project, view, q, tolerance, layer_id, limit)
        result = {"project_id": summary["id"], "point_mm": q, "snap": snap_result, "objects": hits}
        if select:
            refs = [{"layer_id": item["layer_id"], "object_id": item["object_id"]} for item in hits[:1]]
            current = session.select({"at_mm": q, "area_mm": None, "objects": refs}, expected_project=summary["id"])
            result["selection"] = current["view"]["selection"]
        return result

    def get_object(layer_id, object_id):
        summary, _ = session.snapshot()
        ref = {"layer_id": layer_id, "object_id": object_id}
        return {"project_id": summary["id"], "object": object_info(*get_feature(session.project_data(summary), ref))}

    def check():
        summary, _ = session.snapshot()
        return {"project_id": summary["id"], **check_project(session.project_data(summary))}

    def preview(width=None, height=None, path=None, overwrite=False):
        summary, view = session.snapshot()
        width = view["size_px"][0] if width is None else integer(width, *SIZE_LIMIT, "Ширина")
        height = view["size_px"][1] if height is None else integer(height, *SIZE_LIMIT, "Высота")
        if width*height > 8_500_000:
            raise ValueError("Размер изображения ограничен 8.5 мегапикселями.")
        boolean(overwrite)
        bitmap, camera = renderer.render(session.project_data(summary), view, width, height)
        output = BytesIO()
        bitmap.save(output, format="PNG")
        payload = output.getvalue()
        info = {"project_id": summary["id"], "view_revision": view["revision"], "size_px": bitmap.size,
                "bounds_mm": camera.world_bounds(), "scale_px_mm": camera.scale, "bytes": len(payload)}
        if path is not None:
            return {**info, "path": write_result(path, ".png", payload, overwrite)}
        return ImageResult(info, payload)

    add("gerber_info", "Активный комплект, слои, контекст и состояние загрузки.", {}, (), session.status, read=True)
    add("open_gerber", "Открыть ZIP, папку, файлы Gerber и сверловки или .gerbview. Возвращает идентификатор загрузки.",
        {"paths": array(STRING, 300, 1), "append": BOOLEAN, **WORK}, ("paths",), session.start)
    add("reload_gerber", "Повторно прочитать источники активного комплекта и сохранить настройки слоёв.",
        WORK, (), session.reload)
    add("close_gerber", "Закрыть активный комплект.", {}, (), session.close)
    add("get_gerber_load", "Получить состояние и ход последней загрузки.", JOB, (),
        lambda load_id=None: {"load": session.load(load_id)}, read=True)
    add("wait_gerber_load", "Дождаться результата или истечения timeout_ms.",
        {**JOB, "timeout_ms": {**INTEGER, "minimum": 0, "maximum": 10000}}, ("load_id",), session.wait, read=True)
    add("cancel_gerber_load", "Остановить чтение комплекта.", JOB, ("load_id",), session.cancel)
    add("retry_gerber_load", "Снова открыть источники после отмены или ошибки.", {**JOB, **WORK}, ("load_id",), session.retry)
    add("get_gerber_window", "Состояние окна GerbGpt.", {}, (), lambda: get_window(session), read=True)
    add("set_gerber_window", "Показать, скрыть или закрыть окно GerbGpt.", {"action": WINDOW_ACTION}, ("action",),
        lambda action: control_window(session, action))
    add("get_gerber_view", "Текущий вид, область окна, контекст осмотра и измерение.", {}, (), get_view, read=True)
    add("set_gerber_view", "Изменить масштаб, зеркало, сетку, сравнение, активный слой, фон и инструменты. "
        "Для вписывания передайте null в center_mm и scale_px_mm. fit_bounds_mm позволяет вписать область.",
        {"changes": VIEW, "selection": SELECTION, **EXPECT}, ("changes",), session.update_view)
    add("get_gerber_layers", "Слои и их настройки в порядке наложения сверху вниз.", {}, (), list_layers, read=True)
    add("set_gerber_layers", "Пакетно настроить видимость, цвет, непрозрачность и инверсию. order задаёт весь порядок.",
        {"changes": {"type": "object", "additionalProperties": STYLE}, "order": array(STRING, 300),
         "view": VIEW, "selection": SELECTION, **EXPECT},
        (), session.update_layers)
    add("get_gerber_layer", "Функция слоя, атрибуты, апертуры или таблица сверл.", LAYER, ("layer_id",), layer_details, read=True)
    add("get_gerber_source", "Читать исходный текст слоя постранично.",
        {**LAYER, "start_line": {**INTEGER, "minimum": 1}, "limit": {**INTEGER, "minimum": 1, "maximum": 300}},
        ("layer_id",), session.source, read=True)
    add("find_gerber_objects", "Найти объекты по D-коду, инструменту сверления или значению X2/X3, например сети или компоненту.",
        {**LAYER, **PAGE, "query": STRING, "kind": {**STRING, "enum": list(KINDS)}}, (), find_objects, read=True)
    add("get_gerber_object", "Свойства объекта по идентификаторам слоя и объекта.", OBJECT_REF["properties"],
        ("layer_id", "object_id"), get_object, read=True)
    add("inspect_gerber_at", "Найти геометрию в точке. select=true отмечает ближайший объект в окне.",
        {"point_mm": PAIR, "tolerance_mm": NUM, **LAYER, "snap": {**STRING, "enum": list(SNAP_MODES)},
         "select": BOOLEAN, "limit": {**INTEGER, "minimum": 1, "maximum": 100}}, ("point_mm",), at)
    add("set_gerber_selection", "Отметить объекты, координату или область и добавить заметку для совместного осмотра.",
        {"changes": SELECTION, **EXPECT}, ("changes",), session.select)
    add("measure_gerber", "Расстояние, ломаная, угол, площадь или зазор между объектами. show=true переносит результат в окно. "
        "Без mode снимает отметку. final=false позволяет передать незавершённое измерение.",
        {"mode": nullable({**STRING, "enum": list(MEASUREMENT_MODES)}), "points_mm": array(PAIR, 200),
         "objects": array(OBJECT_REF, 2), "final": BOOLEAN, "show": BOOLEAN, **EXPECT}, (), session.measurement)
    add("check_gerber", "Ошибки чтения, метки черновика и проверка положения сверловки по контуру платы.", {}, (), check, read=True)
    add("save_gerber_session", "Сохранить ссылки на источники и настройки вида в .gerbview.", OUTPUT, ("path",), session.save)
    add("preview_gerber", "PNG текущего вида. Без пути возвращает изображение через MCP.", {**PNG, **OUTPUT}, (), preview)
    return tools
