from base64 import b64decode, b64encode
from dataclasses import dataclass
import json
import sys

from neuroboard.desktop import WINDOW_ACTION, get_window, set_window
from neuroboard.workspace import PAIR, VIEWPORT_FIELDS

from .fabrication import DEFAULT_PROFILE_ID, POSITIVE_PROFILE_FIELDS, PROFILE_FIELDS, REQUIRED_PROFILE_FIELDS
from .geometry import ASSET_FORMATS, MAX_ASSET_BYTES, MOUNT_TYPES, LibraryError
from .store import PREVIEW_LAYERS, PREVIEW_MODES, json_text
from .taxonomy import CATEGORIES, TYPE_LABELS

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
STRING = {"type": "string"}
INTEGER = {"type": "integer"}
BOOLEAN = {"type": "boolean"}
OBJECT = {"type": "object"}
KINDS = {"type": "string", "enum": list(ASSET_FORMATS)}
LIBRARY_INSTRUCTIONS = ("Перед созданием элемента прочтите LibGpt/DESIGN.md и уточните технологию. Для обычной двухслойной FR-4 "
                        "используйте согласованный встроенный профиль из list_profiles. Для других плат возьмите "
                        "пользовательский профиль. Проверьте чертёж и распиновку производителя, укажите источники, "
                        "затем вызовите validate_component.")


@dataclass(frozen=True)
class ImageResult:
    metadata: dict
    data: bytes
    mime_type: str = "image/png"


def schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


PROFILE = schema({key: {"type": "number", "minimum": 0.001 if key in POSITIVE_PROFILE_FIELDS else 0,
                        "description": label + ", мм"}
                  for key, label in PROFILE_FIELDS.items()}, REQUIRED_PROFILE_FIELDS)
DESIGN = schema({
    "mpn": STRING, "manufacturer": STRING, "description": {"type": "string", "maxLength": 160},
    "display_name": {"type": ["string", "null"], "description": "Краткое название в дереве и карточке. Для типового пассивного компонента — типоразмер, например 1206. По умолчанию показывается mpn."},
    "category": {"type": "string", "enum": list(CATEGORIES)},
    "component_type": {"type": ["string", "null"], "description": "Код типа в выбранной категории из library_info. "
                       "Для нового компонента выберите тип по основной функции."},
    "tags": {"type": "array", "items": STRING, "description": "Поисковые метки для вторичных функций и рабочих параметров."},
    "sources": {"type": "array", "items": STRING, "description": "Документ с URL или ID и номером страницы/чертежа"},
    "pspice_pin_order": {"type": "array", "items": STRING, "description": "Физические номера площадок в порядке узлов .SUBCKT, если он известен."},
    "footprint": {**OBJECT, "description": "name, pads[], holes[], silkscreen[], silkscreen_text[]. "
        "Координаты в мм, +X вправо, +Y вверх. "
        "Каждая площадка: number (строка), x, y, kind. THT: kind=tht, diameter_mm, basis=lead для максимального "
        "размера вывода или finished_hole для диаметра готового отверстия из чертежа, pad_diameter_mm для размера "
        "медной площадки из чертежа, shape=circle/rect. Паз: diameter_mm — ширина, slot_length_mm — "
        "полная длина, angle_deg — направление длинной оси. SMD: kind=smd, width/height/angle_deg, basis=land для "
        "рекомендованного места или terminal для геометрии вывода, toe_direction=1/-1, paste=true/false, "
        "mask_expansion_mm для припуска раскрытия маски на сторону, mask_expansion_y_mm для отдельного припуска по местной Y. "
        "NPTH: x, y, diameter_mm. Шелкография: points [[x,y], ...], closed, width_mm. "
        "Надписи: text, x, y, height_mm, width_mm, angle_deg, align (left/center/right). "
        "Размеры по умолчанию берутся из техпрофиля. Смотрите DESIGN.md перед созданием."},
    "symbol": {"type": ["object", "null"], "description": "ref_prefix — буквенный префикс позиционного обозначения, например D, Q, X или DD. "
        "Для одного УГО: pins[] и graphics[]. Для нескольких секций: units[] с id, name, pins[] и graphics[] в каждой секции. "
        "Выводы: number, name, x, y, angle_deg, length, electrical. Угол от внешней точки к телу. "
        "show_name=false скрывает имя, оставляя физический номер и данные вывода. "
        "unused_pads[] задаёт физические номера неиспользуемых площадок без выводов на УГО. "
        "У общего физического вывода укажите shared=true во всех его секциях. Все секции используют одно посадочное место. "
        "Графика: points, closed. null, если УГО отсутствует."},
}, ("mpn", "manufacturer", "description", "category", "footprint"))


def registry(library):
    tools = {}

    def add(name, description, fields, required, handler, read_only=False, destructive=False):
        tools[name] = ({
            "name": name, "description": description, "inputSchema": schema(fields, required),
            "annotations": {"readOnlyHint": read_only, "destructiveHint": destructive, "openWorldHint": False},
        }, handler)

    def info():
        return {"schema_version": 1, "categories": CATEGORIES, "component_types": TYPE_LABELS, "mount_types": MOUNT_TYPES,
                "profile_fields_mm": PROFILE_FIELDS, "default_profile_id": DEFAULT_PROFILE_ID,
                "data_dir": str(library.root),
                "imports": str(library.imports), "exports": str(library.exports), "max_asset_bytes": MAX_ASSET_BYTES,
                "design_guide": "LibGpt/DESIGN.md",
                "authoring": "Перед созданием компонента прочтите LibGpt/DESIGN.md. Уточните технологию платы. "
                             "Для обычной двухслойной FR-4 с медью 35 мкм доступен готовый профиль "
                             "из list_profiles. Для другой технологии выберите или сохраните согласованный профиль. "
                             "Выберите category и component_type по основной функции из документации. "
                             "Вторичные функции можно указать в tags. Проверьте чертёж производителя "
                             "и передайте геометрию в validate_component."}

    def put_asset(component_id, expected_revision, kind, filename, staged_file=None, text=None, base64=None):
        if sum(value is not None for value in (staged_file, text, base64)) != 1:
            raise LibraryError("Укажите один источник: staged_file, text или base64.")
        if staged_file is not None:
            data = library.read_staged(staged_file)
        elif text is not None:
            if kind != "pspice" or not isinstance(text, str):
                raise LibraryError("Поле text предназначено для текста PSpice.")
            data = text.encode("utf-8")
        else:
            if not isinstance(base64, str) or len(base64) > 4*((MAX_ASSET_BYTES + 2)//3):
                raise LibraryError("Неверный размер данных base64.")
            data = b64decode(base64, validate=True)
        return library.attach_asset(component_id, expected_revision, kind, filename, data)

    def get_asset(component_id, kind, offset=0, length=16384):
        if any(not isinstance(value, int) or isinstance(value, bool) for value in (offset, length)) or offset < 0 or not 1 <= length <= 49152:
            raise LibraryError("offset должен быть целым от 0, length — от 1 до 49152.")
        filename, data = library.read_asset(component_id, kind)
        chunk = data[offset:offset+length]
        end = offset + len(chunk)
        return {"filename": filename, "offset": offset, "total_bytes": len(data),
                "next_offset": end if end < len(data) else None,
                "base64": b64encode(chunk).decode("ascii")}

    def get_model_text(component_id):
        filename, payload = library.read_asset(component_id, "pspice")
        try:
            model = payload[:131072].decode("utf-8-sig")
        except UnicodeDecodeError:
            model = payload[:131072].decode("cp1251", errors="replace")
        return {"filename": filename, "text": model, "truncated": len(payload) > 131072}

    def search(query="", category=None, archived=False, offset=0, limit=100, component_type=None, mount_type=None):
        if any(not isinstance(value, int) or isinstance(value, bool) for value in (offset, limit)) or offset < 0 or not 1 <= limit <= 500:
            raise LibraryError("offset должен быть целым от 0, limit — от 1 до 500.")
        entries = library.list_components(query, category, archived, component_type, mount_type)
        end = offset + limit
        return {"items": entries[offset:end], "total": len(entries), "next_offset": end if end < len(entries) else None}

    component_key = {"component_id": STRING}
    component_version = {**component_key, "expected_revision": INTEGER}
    profile_version = {"profile_id": STRING, "expected_revision": INTEGER}
    draft = {"design": DESIGN, "profile_id": STRING, "profile_revision": INTEGER}
    add("library_info", "Категории и типы, входная папка, выходная папка и правила создания элемента.", {}, (), info, True)
    add("get_library_window", "Состояние окна библиотеки.", {}, (), lambda: get_window(library), True)
    add("set_library_window", "Показать, скрыть или закрыть окно библиотеки.", {"action": WINDOW_ACTION}, ("action",),
        lambda action: set_window(library, "library", action))
    add("get_library_view", "Выбранная в окне карточка, вкладка, секция УГО, слои, фильтр и вид предпросмотра.",
        {}, (), library.get_view, True)
    add("set_library_view", "Выбрать карточку и вкладку или настроить то, что видно в окне библиотеки.",
        {**VIEWPORT_FIELDS, "zoom": {"type": "number", "minimum": 0.25, "maximum": 10},
         "component_id": {"type": ["string", "null"]}, "mode": {**STRING, "enum": list(PREVIEW_MODES)},
         "unit_id": {"type": ["string", "null"]}, "layers": {"type": "array", "items": {"enum": list(PREVIEW_LAYERS)}},
         "query": STRING, "archived": BOOLEAN, "rotation": {**PAIR, "description": "Азимут и наклон в радианах."}},
        (), library.set_view)
    add("list_profiles", "Встроенный профиль по умолчанию и пользовательские профили с параметрами и ревизиями.",
        {}, (), library.profiles, True)
    add("save_profile", "Создать или изменить согласованный производственный профиль. Все размеры в мм.",
        {"name": STRING, "config": PROFILE, "notes": STRING, **profile_version}, ("name", "config"), library.save_profile)
    add("remove_profile", "Удалить незадействованный технологический профиль.", profile_version, profile_version,
        library.remove_profile, destructive=True)
    add("search_components", "Поиск по артикулу, описанию, функции, производителю, корпусу или меткам. "
        "Можно ограничить поиск категорией, типом компонента, типом монтажа и архивом.",
        {"query": STRING, "category": STRING, "component_type": STRING, "archived": BOOLEAN,
         "mount_type": {"type": "string", "enum": list(MOUNT_TYPES)},
         "offset": INTEGER, "limit": INTEGER}, (), search, True)
    add("get_component", "Карточка, исходная геометрия, рассчитанные площадки, УГО, профиль и перечень файлов.",
        component_key, component_key, library.get_component, True)
    add("validate_component", "Рассчитать площадки и проверить зазоры, выводы и секции УГО без записи в базу.",
        draft, draft, library.validate_component, True)
    add("save_component", "Создать компонент или обновить его по ID и ожидаемой ревизии. Приложенные модели сохраняются.",
        {**draft, **component_version}, draft, library.save_component)
    add("archive_component", "Перенести элемент в архив или восстановить его с archived=false.",
        {**component_version, "archived": BOOLEAN}, component_version, library.archive_component)
    add("attach_asset", "Добавить или заменить PSpice, 3D-файл или сетку STL/OBJ для просмотра STEP. "
        "Укажите имя файла и ровно один источник: staged_file из каталога imports, text или base64.",
        {**component_version, "kind": KINDS, "filename": STRING, "staged_file": STRING, "text": STRING, "base64": STRING},
        (*component_version, "kind", "filename"), put_asset)
    add("detach_asset", "Удалить файл модели из карточки.", {**component_version, "kind": KINDS},
        (*component_version, "kind"), library.detach_asset, destructive=True)
    add("read_asset", "Прочитать исходный файл по частям в base64.",
        {**component_key, "kind": KINDS, "offset": INTEGER, "length": INTEGER}, (*component_key, "kind"), get_asset, True)
    add("read_pspice", "Прочитать текст PSpice до 128 КиБ.", component_key, component_key, get_model_text, True)
    add("export_component", "Создать локальный ZIP с карточкой, УГО, посадочным местом и исходными моделями.",
        component_key, component_key, library.export_component)
    add("list_events", "Последние события из журнала, от новых к старым.", {"limit": INTEGER}, (), library.events, True)
    return tools


def error_response(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def dispatch(request, tools, library, *, name="pcb-library", instructions=LIBRARY_INSTRUCTIONS):
    if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
        return error_response(None, -32600, "Invalid Request")
    if "id" not in request:
        return None
    request_id, method = request["id"], request["method"]
    params = request.get("params", {})
    if not isinstance(params, dict):
        return error_response(request_id, -32602, "Invalid params")
    if method == "initialize":
        version = params.get("protocolVersion")
        result = {"protocolVersion": version if version in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                  "capabilities": {"tools": {}}, "serverInfo": {"name": name, "version": "1.0.0"},
                  "instructions": instructions}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [entry for entry, _ in tools.values()]}
    elif method == "tools/call":
        name, arguments = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or name not in tools or not isinstance(arguments, dict):
            return error_response(request_id, -32602, "Unknown tool or invalid arguments")
        entry, handler = tools[name]
        try:
            input_schema = entry["inputSchema"]
            missing = set(input_schema["required"]) - arguments.keys()
            unexpected = arguments.keys() - input_schema["properties"].keys()
            if missing or unexpected:
                raise LibraryError(f"Обязательные поля: {', '.join(sorted(missing)) or '—'}. "
                                   f"Неизвестные поля: {', '.join(sorted(unexpected)) or '—'}.")
            output = handler(**arguments)
            image = output if isinstance(output, ImageResult) else None
            if image is not None:
                output = image.metadata
            output = output if isinstance(output, dict) else {"items": output}
            result = {"content": [{"type": "text", "text": json_text(output)}], "structuredContent": output}
            if image is not None:
                result["content"].append({"type": "image", "mimeType": image.mime_type,
                                          "data": b64encode(image.data).decode("ascii")})
        except (ValueError, TypeError, OSError) as exc:
            result = {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
            if not entry["annotations"]["readOnlyHint"]:
                library.log_failure("MCP", f"{name} · {exc}")
    else:
        return error_response(request_id, -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def serve(library, tools=None, **identity):
    tools = registry(library) if tools is None else tools
    for raw in sys.stdin.buffer:
        try:
            request = json.loads(raw)
        except (ValueError, UnicodeError):
            reply = error_response(None, -32700, "Parse error")
        else:
            try:
                reply = dispatch(request, tools, library, **identity)
            except Exception as exc:
                print(f"MCP internal error: {exc}", file=sys.stderr, flush=True)
                request_id = request.get("id") if isinstance(request, dict) else None
                reply = error_response(request_id, -32603, "Internal error")
        if reply is not None:
            sys.stdout.buffer.write((json_text(reply) + "\n").encode("utf-8"))
            sys.stdout.buffer.flush()
