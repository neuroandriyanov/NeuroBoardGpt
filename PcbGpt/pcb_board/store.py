from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from contextlib import closing
from uuid import uuid4

from neuroboard.workspace import CATALOGUE, VIEWPORT, catalogue_changes, read_state, update_state, view_scope, viewport_changes

from LibGpt.pcb_library.geometry import LibraryError, checked_component
from SchemGpt.pcb_schematic.model import Document, identifier, items, mapping, text
from SchemGpt.pcb_schematic.store import PROJECT_ROOT, SchematicStore, checked_strokes, encode, read_file, revision, stamp

from . import specctra
from .checks import drill_data, inspect, ratsnest
from .model import Board, blank, boolean, metric, xy
from .schematic_sync import rebuild_design, schematic_diff
from .statistics import DRILL_SORT, board_statistics, drill_sort_changes, sort_drills
from .view import DEFAULT_VIEW, arrange, component_highlight, ordered_staging_refs, snapshot, staging, view_layers
from .view3d import DEFAULT_VIEW_3D, checked_camera


FILE_EXT = ".pcbboard"
EDIT_MAPS = ("placements", "trace_styles", "via_styles", "tracks", "vias", "holes", "cutouts", "zones",
             "colors", "fabrication", "silk_references", "silk_labels", "silk_markings", "keepouts")
EDIT_LISTS = ("outline", "grid_mm", "custom_grid_mm", "layers", "rules", "component_clearances")
COMPONENT_QUERY_LIMIT = 150
BOARD_VIEW = {**VIEWPORT, **CATALOGUE, "component_ref": None, "component_query": "",
              "component_search_request": 0, "probe_mode": None, "zone_context": None, "contact_context": None}
BOARD_3D_WINDOW = "board_3d_window"
BOARD_STATISTICS_WINDOW = "board_statistics_window"


class SchematicSourceUnavailable(LibraryError):
    pass


def payload_at(path):
    data = read_file(path)
    try:
        return mapping(json.loads(data.decode("utf-8-sig")), "Документ"), sha256(data).hexdigest()
    except UnicodeError as err:
        raise LibraryError("Файл должен быть JSON в кодировке UTF-8.") from err


def board_ref(value):
    ref = text(value, "Позиционное обозначение", 24).upper()
    if not re.fullmatch(r"[A-ZА-Я]+[1-9][0-9]*", ref):
        raise LibraryError(f"Недопустимое позиционное обозначение {ref}.")
    return ref


def matches_component(ref, part, card, words):
    fields = f"{ref} {card['design']['mpn']} {part['value']} {card['footprint']['mount_type']}".casefold()
    return all(word in fields for word in words)


def find_component(components, stored_cards, query):
    term = query.casefold()
    if not term:
        return None
    ref = next((ref for ref in components if ref.casefold() == term), None)
    if ref is not None:
        return ref
    ref = next((ref for ref in components if ref.casefold().startswith(term)), None)
    if ref is not None:
        return ref
    words = term.split()
    cards = json.loads(stored_cards)
    return next((ref for ref, part in components.items() if matches_component(ref,part,cards[ref],words)),None)


def merge_zone_settings(current, patch):
    zone = current | patch
    if "thermal" in patch:
        thermal = patch["thermal"]
        zone["thermal"] = {} if thermal is None else current.get("thermal",{}) | mapping(thermal,"Термобарьер")
    for field in ("thermal_by_kind","connections","via_connections","keepout_clearances_mm"):
        if field not in patch:
            continue
        if patch[field] is None:
            zone[field] = {}
            continue
        values = dict(current.get(field,{}))
        for key, setting in mapping(patch[field],field).items():
            if setting is None:
                values.pop(key,None)
            elif field == "keepout_clearances_mm":
                values[key] = setting
            else:
                values[key] = values.get(key,{}) | mapping(setting,"Термобарьер")
        zone[field] = values
    return zone


class BoardStore(SchematicStore):
    file_extension = FILE_EXT
    file_format = "pcb-board"
    empty_design = staticmethod(blank)
    created_message = "Создана плата"
    saved_file_message = "Файл платы сохранён"
    workspace_defaults = BOARD_VIEW

    def __init__(self, directory=None, library_dir=None):
        super().__init__(directory or os.environ.get("PCB_BOARD_DATA") or PROJECT_ROOT/"board-data", library_dir)
        with self.connect(write=True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS board_view "
                       "(project_id TEXT PRIMARY KEY, visible TEXT NOT NULL)")

    def log_failure(self, actor, message):
        self.log("error", str(message)[:500], (self.state()["project"] or {}).get("id"))

    @staticmethod
    def loaded(row):
        return Board(json.loads(row["design"]), json.loads(row["cards"]))

    def document(self, project_id):
        with self.connect() as db:
            row = self.row(db, project_id)
            return self.summary(row), self.loaded(row)

    def state(self, *, editor_pid=None):
        value = super().state()
        project = value["project"]
        with self.connect() as db:
            saved = db.execute("SELECT visible FROM board_view WHERE project_id=?",
                               (project["id"],)).fetchone() if project else None
            view_3d = self.board_3d_state(db, project, True) if project else None
            statistics_window = self.statistics_window_state(db,project["id"],editor_pid or os.getpid()) if project else None
        return {**value, "visible_layers": json.loads(saved["visible"]) if saved else None, "view_3d":view_3d,
                "statistics_window":statistics_window}

    def get_board_view(self, project_id):
        with self.connect() as db:
            db.execute("BEGIN")
            row = self.row(db, project_id)
            saved = db.execute("SELECT visible FROM board_view WHERE project_id=?", (project_id,)).fetchone()
            design = json.loads(row["design"])
            allowed = view_layers(design["layers"])
            view = {**BOARD_VIEW, **read_state(db, view_scope(project_id, "main"))}
        contact = view.get("contact_context")
        if contact is not None and contact["revision"] != row["revision"]:
            view["contact_context"] = None
        visible = json.loads(saved["visible"]) if saved else DEFAULT_VIEW
        highlight = component_highlight(view) if view["component_ref"] in design["components"] else None
        return {"project_id": project_id, "layers": allowed, "visible": [key for key in allowed if key in visible],
                **view, "component_highlight": highlight}

    def set_board_view(self, project_id, visible=None, **changes):
        if visible is not None:
            visible = items(visible, "Видимые слои", 40)
            if not all(isinstance(key, str) for key in visible):
                raise LibraryError("Укажите ID слоёв строками.")
        viewport_changes(changes)
        catalogue_changes(self.library, changes)
        if changes.get("probe_mode") not in (None, "net", "measure"):
            raise LibraryError("Неизвестный режим осмотра платы.")
        search = "component_query" in changes
        if search:
            query = text(changes["component_query"],"Поиск компонентов",COMPONENT_QUERY_LIMIT,True)
        with self.connect(write=True) as db:
            row = self.row(db, project_id)
            scope = view_scope(project_id, "main")
            if search or visible is not None or any(changes.get(key) is not None
                                                     for key in ("component_ref", "zone_context", "contact_context")):
                design = json.loads(row["design"])
            if changes.get("zone_context") is not None:
                context = mapping(changes["zone_context"],"Указанная область")
                if context.keys() - {"zone_id","layer","net","region_point"}:
                    raise LibraryError("Область принимает zone_id, layer, net и region_point.")
                layer = text(context.get("layer"),"Слой области")
                net = text(context.get("net"),"Цепь области")
                if layer not in {item["id"] for item in design["layers"]} or net not in design["nets"]:
                    raise LibraryError("Укажите существующий медный слой и цепь области.")
                point = context.get("region_point")
                changes["zone_context"] = {"zone_id":identifier(context.get("zone_id"),"ID полигона"),
                                           "layer":layer,"net":net,
                                           "region_point":None if point is None else xy(point,"Точка области")}
            if changes.get("contact_context") is not None:
                context = mapping(changes["contact_context"], "Выбранное примыкание")
                if context.keys() != {"id", "revision", "layer", "at"} or (
                    type(context["id"]) is not int or context["id"] < 1
                ):
                    raise LibraryError("Укажите id, revision, layer и at выбранного примыкания.")
                revision(row["revision"], context["revision"])
                layer = text(context["layer"], "Слой примыкания")
                if layer not in {item["id"] for item in design["layers"]}:
                    raise LibraryError("Укажите существующий медный слой.")
                changes["contact_context"] = {**context, "layer": layer, "at": xy(context["at"])}
            if search:
                if "component_ref" not in changes and changes.get("card_id") is None:
                    changes["component_ref"] = find_component(design["components"],row["cards"],query)
                    changes["card_id"] = None
                saved_view = read_state(db, scope)
                changes["component_search_request"] = saved_view.get("component_search_request",0)+1
            elif "component_ref" in changes or changes.get("card_id") is not None:
                changes["component_query"] = ""
            if changes.get("component_ref") is not None:
                ref = board_ref(changes["component_ref"])
                if ref not in design["components"]:
                    raise LibraryError("Компонент платы не найден.")
                changes["component_ref"] = ref
                changes["card_id"] = None
            if changes.get("card_id") is not None:
                changes["component_ref"] = None
            if visible is not None:
                allowed = view_layers(design["layers"])
                if set(visible) - allowed.keys():
                    raise LibraryError("Указан неизвестный слой или элемент поля.")
                visible = [key for key in allowed if key in visible]
                db.execute("INSERT INTO board_view VALUES (?,?) "
                           "ON CONFLICT(project_id) DO UPDATE SET visible=excluded.visible",
                           (project_id, encode(visible)))
            update_state(db, scope, changes)
        return self.get_board_view(project_id)

    @staticmethod
    def active_project_id(db):
        return db.execute("SELECT project_id FROM session WHERE singleton=1").fetchone()[0]

    def statistics_window_state(self, db, project_id, editor_pid):
        window = read_state(db, BOARD_STATISTICS_WINDOW)
        sort = read_state(db, view_scope(project_id, "statistics"))
        visible = bool(window.get("visible") and window.get("editor_pid") == editor_pid
                       and self.active_project_id(db) == project_id)
        return {**DRILL_SORT, **sort, "visible":visible, "request":window.get("request",0)}

    def get_board_statistics(self, project_id, *, editor_pid=None):
        with self.connect() as db:
            db.execute("BEGIN")
            row = self.row(db,project_id)
            window = self.statistics_window_state(db,project_id,editor_pid or os.getpid())
        stats = board_statistics(self.loaded(row))
        drills = stats["drills"]
        drills["by_diameter"] = sort_drills(drills["by_diameter"],window["sort_by"],window["descending"])
        return {"project_id":project_id,"title":row["title"],"revision":row["revision"],
                "window":window,**stats}

    def set_board_statistics_window(self, project_id, visible=None, *, editor_pid=None, sort_by=None, descending=None):
        if visible is not None:
            boolean(visible,"Видимость информации о плате")
        sort = drill_sort_changes(sort_by,descending)
        editor_pid = editor_pid or os.getpid()
        with self.connect(write=True) as db:
            row = self.row(db,project_id)
            if sort:
                update_state(db,view_scope(project_id,"statistics"),sort)
            active = self.active_project_id(db)
            if visible:
                if active != project_id:
                    self.activate_board(db,project_id,"sheet",active)
                previous = read_state(db,BOARD_STATISTICS_WINDOW)
                update_state(db,BOARD_STATISTICS_WINDOW,{"visible":True,"editor_pid":editor_pid,
                                                        "request":previous.get("request",0)+1})
            elif visible is False and active == project_id:
                update_state(db,BOARD_STATISTICS_WINDOW,{"visible":False,"editor_pid":None})
            return {"project_id":project_id,"revision":row["revision"],
                    **self.statistics_window_state(db,project_id,editor_pid)}

    @staticmethod
    def board_3d_state(db, project, is_active):
        project_id = project["id"]
        camera = read_state(db, view_scope(project_id, "3d"))
        window = read_state(db, BOARD_3D_WINDOW)
        visible = bool(is_active and window.get("visible"))
        report = window.get("report") if visible else None
        if report and (report["project_id"],report["revision"]) != (project_id,project["revision"]):
            report = None
        return {**DEFAULT_VIEW_3D, **camera, "project_id":project_id, "revision":project["revision"],
                "visible":visible, "request":window.get("request",0),
                "state":report["state"] if report else ("loading" if visible else "closed"),
                "diagnostics":report}

    def get_board_3d_view(self, project_id):
        with self.connect() as db:
            db.execute("BEGIN")
            project = self.row(db,project_id)
            return self.board_3d_state(db,project,self.active_project_id(db)==project_id)

    def set_board_3d_view(self, project_id, visible=None, **changes):
        if visible is not None:
            boolean(visible,"Видимость окна 3D")
        camera = checked_camera(changes)
        with self.connect(write=True) as db:
            project = self.row(db,project_id)
            active = self.active_project_id(db)
            if visible is True:
                if active != project_id:
                    self.activate_board(db,project_id,"sheet",active)
                    active = project_id
                window = read_state(db,BOARD_3D_WINDOW)
                update_state(db,BOARD_3D_WINDOW,{"visible":True,"request":window.get("request",0)+1})
            elif visible is False and active == project_id:
                update_state(db,BOARD_3D_WINDOW,{"visible":False,"report":None})
            update_state(db,view_scope(project_id,"3d"),camera)
            return self.board_3d_state(db,project,active==project_id)

    def report_board_3d(self, project_id, revision, **report):
        with self.connect(write=True) as db:
            if self.active_project_id(db) != project_id or not read_state(db,BOARD_3D_WINDOW).get("visible"):
                return
            if self.row(db,project_id)["revision"] == revision:
                update_state(db,BOARD_3D_WINDOW,{"report":{"project_id":project_id,"revision":revision,**report}})

    def activate_board(self, db, project_id, mode, previous):
        db.execute("UPDATE session SET project_id=?,sheet='main',mode=? WHERE singleton=1", (project_id,mode))
        if previous != project_id:
            self.event(db,"info","Открыта плата",project_id)

    def select(self, project_id, mode="sheet"):
        if mode not in ("sheet", "sketch", "correction"):
            raise LibraryError("Режим платы: sheet, sketch или correction.")
        with self.connect(write=True) as db:
            row = self.row(db, project_id)
            self.activate_board(db,project_id,mode,self.active_project_id(db))
            return {"project": self.summary(row), "mode": mode}

    def require_card(self, ref, card_id, pinned, cache, stored=None):
        card = self.library_card(text(card_id, "Карточка", 64), ref, cache)
        if type(pinned) is not int or pinned < 1:
            raise LibraryError(f"{ref}: укажите ревизию библиотечной карточки.")
        if stored is None and card["archived"]:
            raise LibraryError(f"{ref}: восстановите карточку из архива библиотеки.")
        if pinned == card["revision"]:
            return card
        if stored and pinned < card["revision"] and (stored.get("id"), stored.get("revision")) == (card_id, pinned):
            try:
                design, footprint = checked_component(stored["design"], stored["profile"]["parameters"])
            except (KeyError, TypeError) as exc:
                raise LibraryError(f"{ref}: сохранённая карточка повреждена.") from exc
            if all(design[field].casefold() == card["design"][field].casefold() for field in ("mpn", "manufacturer")):
                return dict(stored, design=design, footprint=footprint)
        raise LibraryError(f"{ref}: в библиотеке ревизия {card['revision']}, в файле {pinned}. "
                           "Обновите карточку в схеме и повторите экспорт либо откройте совпадающую копию библиотеки.")

    def from_handoff(self, payload, previous=None):
        if (payload.get("format"), payload.get("schema_version"), payload.get("units"),
                payload.get("footprint_view")) != ("pcb-schematic-handoff", 1, "mm", "top_y_up"):
            raise LibraryError("Ожидается файл передачи схемы *.pcb-net.json.")
        source = mapping(payload.get("source"), "Исходная схема")
        components, cards, cache, nets = {}, {}, {}, {}
        for row in items(payload.get("components"), "Компоненты схемы", 5000):
            row = mapping(row, "Компонент")
            ref = board_ref(row.get("ref"))
            if ref in components:
                raise LibraryError(f"Поз. обозначение {ref} повторяется.")
            old = previous.cards.get(ref) if previous is not None else None
            card = self.require_card(ref, row.get("library_id"), row.get("library_revision"), cache, old)
            fp = row.get("footprint")
            if fp is not None and fp != card["footprint"]:
                raise LibraryError(f"{ref}: геометрия файла отличается от карточки общей библиотеки.")
            components[ref] = {"library_id": card["id"], "library_revision": card["revision"],
                               "value": text(row.get("value", ""), "Номинал", 48, True)}
            if "sheet_index" in row:
                index = row["sheet_index"]
                if type(index) is not int or not 0 <= index <= 2000:
                    raise LibraryError(f"{ref}: неверный номер листа.")
                components[ref]["sheet_index"] = index
            cards[ref] = card
        if not cards:
            raise LibraryError("В схеме нет компонентов.")
        unique = set()
        for row in items(payload.get("nets"), "Цепи", 10000):
            row = mapping(row, "Цепь")
            name = text(row.get("name"), "Имя цепи", 48)
            if name.casefold() in unique:
                raise LibraryError(f"Цепь {name} повторяется.")
            unique.add(name.casefold())
            pads = [mapping(a, "Площадка") for a in items(row.get("pads"), "Площадки цепи", 40000)]
            nets[name] = {"class": text(row.get("class", "signal"), "Класс цепи", 48),
                          "pads": sorted((board_ref(a.get("ref")), text(a.get("number"), "Номер площадки", 32))
                                         for a in pads)}
        return components, cards, nets, {**source, "id": text(source.get("id"), "Исходный проект", 120),
                                        "title": text(source.get("title"), "Исходная схема"),
                                        "revision": source.get("revision")}

    @staticmethod
    def schematic_database():
        return Path(os.environ.get("PCB_SCHEMATIC_DATA") or PROJECT_ROOT/"schematic-data").resolve()/"schematics.sqlite3"

    def linked_schematic(self, *, project_id=None, path=None, digest=None):
        database = self.schematic_database()
        if not database.is_file():
            return None
        with closing(sqlite3.connect(database.as_uri()+"?mode=ro", uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            table = "SELECT p.*, f.path FROM project p LEFT JOIN project_file f ON p.id=f.project_id"
            if project_id is not None:
                return db.execute(table+" WHERE p.id=?", (project_id,)).fetchone()
            return db.execute(table+" WHERE f.path=? AND f.digest=?", (os.path.normcase(str(path)),digest)).fetchone()

    @staticmethod
    def schematic_source_root():
        root = os.environ.get("PCB_BOARD_SOURCE_ROOT")
        return Path(root).resolve() if root else PROJECT_ROOT

    @classmethod
    def portable_source_path(cls, path):
        root = cls.schematic_source_root()
        return (path.relative_to(root) if path.is_relative_to(root) else path).as_posix()

    def file_handoff(self, path):
        path = Path(path).resolve()
        payload, digest = payload_at(path)
        if path.suffix.lower() == ".pcbsch":
            if payload.get("format") != "pcb-schematic" or payload.get("schema_version") != 1:
                raise LibraryError("Неподдерживаемый файл схемы.")
            doc, _ = self.imported_document(payload)
            linked = self.linked_schematic(path=path,digest=digest)
            identity = {"id": digest, "title": payload.get("title"), "revision": None}
            if linked is not None:
                identity["id"] = linked["id"]
                # The file can lag behind unsaved changes in the schematic editor.
                if json.loads(linked["design"]) == payload.get("design"):
                    identity["revision"] = linked["revision"]
            payload = self.handoff(identity, doc)
        source = mapping(payload.get("source"), "Исходная схема")
        payload["source"] = {key: source.get(key) for key in ("id","title","revision")}
        payload["source"]["path"] = self.portable_source_path(path)
        return payload

    def linked_handoff(self, source, path=None):
        if path is not None:
            return self.file_handoff(path)
        if source:
            row = self.linked_schematic(project_id=source["id"])
            saved_path = Path(source["path"]) if source.get("path") else None
            source_path = self.schematic_source_root() / saved_path if saved_path is not None else None
            if (row is not None and row["path"] and saved_path is not None and not saved_path.is_absolute()
                    and os.environ.get("PCB_BOARD_SOURCE_ROOT") and source_path.is_file()
                    and Path(row["path"]).resolve() != source_path.resolve()):
                return self.file_handoff(source_path)
            if row is not None:
                doc = Document(json.loads(row["design"]),json.loads(row["cards"]))
                payload = self.handoff(self.summary(row), doc)
                if row["path"]:
                    payload["source"]["path"] = self.portable_source_path(Path(row["path"]))
                elif "path" in source:
                    payload["source"]["path"] = source["path"]
                return payload
            if source_path is not None:
                try:
                    return self.file_handoff(source_path)
                except FileNotFoundError:
                    pass
        raise SchematicSourceUnavailable("Исходная схема недоступна. Укажите файл .pcbsch или *.pcb-net.json.")

    def schematic_board(self, payload, previous=None):
        parts, cards, nets, source = self.from_handoff(payload, previous)
        return Board({**blank(), "components":parts, "nets":nets, "source":source}, cards)

    def check_schematic_source(self, board, report, path=None):
        linked = board.design["source"]
        if not linked and path is None:
            report["source_check"] = {"status":"not_linked"}
            return
        try:
            target = self.schematic_board(self.linked_handoff(linked, path), board)
            diff = schematic_diff(board, target)
            status = "different" if any(diff.values()) else "match"
            result = {"status":status, "source":target.design["source"], "changes":diff}
        except (OSError, ValueError, sqlite3.Error) as err:
            status = "unavailable"
            result = {"status":status, "source":linked, "message":str(err)}
        report["source_check"] = result
        if status == "match":
            return
        if status == "different":
            level, code = "error", "schematic_mismatch"
            message = "Состав или соединения платы отличаются от схемы. Выполните «Перестроить»."
        else:
            level, code = "warning", "schematic_unavailable"
            message = f"Не удалось сверить плату со схемой. {result['message']}"
        report["issues"].append({"level":level,"code":code,"message":message,"objects":[]})
        report["errors" if level == "error" else "warnings"] += 1

    def import_schematic(self, path, project_id=None, expected_revision=None, reset_routes=False, title=None,
                         preview=False, source_token=None):
        return self.update_schematic(path, project_id, expected_revision, reset_routes, title, preview, source_token)

    def rebuild_schematic(self, project_id, expected_revision, path=None, preview=True, source_token=None,
                          tracks=None, correction_id=None):
        return self.update_schematic(path, project_id, expected_revision, False, None, preview, source_token,
                                     tracks=tracks, correction_id=correction_id)

    def update_schematic(self, path, project_id, expected_revision, reset_routes, title, preview, source_token,
                         *, tracks=None, correction_id=None):
        boolean(reset_routes, "Сброс трасс")
        boolean(preview, "Предпросмотр")
        if (project_id is None) != (expected_revision is None):
            raise LibraryError("Для обновления платы укажите ID и ожидаемую ревизию.")
        with self.connect(write=not preview) as db:
            row = self.row(db, project_id) if project_id is not None else None
            correction = None
            if correction_id is not None:
                correction = self.correction_row(db, correction_id)
                if correction["project_id"] != project_id or correction["base_revision"] != expected_revision:
                    raise LibraryError("Рисунок относится к другой плате или ревизии.")
                if correction["status"] == "applied":
                    if preview:
                        raise LibraryError("Рисунок уже применён.")
                    return {"id":project_id, "revision":correction["applied_revision"], "preview":False,
                            "applied":True, "correction":self.correction_value(correction)}
            if row is not None:
                revision(row["revision"], expected_revision)
            previous = self.loaded(row) if row is not None else None
            payload = self.linked_handoff(previous.design["source"] if previous else None, path)
            draft = payload if tracks is None else {"source":payload, "tracks":tracks}
            token = sha256(json.dumps(draft, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
            if source_token is not None and source_token != token:
                subject = "Схема изменилась" if tracks is None else "Схема или дорожки изменились"
                raise LibraryError(f"{subject} после предпросмотра. Проверьте изменения ещё раз.")
            target = self.schematic_board(payload, previous)
            source = target.design["source"]
            design, diff = rebuild_design(previous or Board(blank(), {}), target, reset_routes)
            board = Board(design, target.cards)
            if tracks is not None:
                board = Board(self.merged(board, {"tracks":tracks}), target.cards)
            title = text(title, "Название платы") if title is not None else (row["title"] if row else source["title"])
            unchanged = row is not None and title == row["title"] and encode(board.design) == encode(previous.design)
            info = {"preview":preview, "applied":not (preview or unchanged), "source_token":token,
                    "source":source, "changes":diff, "unchanged":unchanged,
                    "components":len(board.components), "nets":len(board.nets)}
            if diff["plated_mounts"] or tracks is not None:
                report, _ = inspect(board)
                if report["errors"] and not preview and not unchanged:
                    error = next(item for item in report["issues"] if item["level"] == "error")
                    raise LibraryError(error["message"])
                info.update(report)
            if preview or unchanged:
                return {**(self.summary(row) if row is not None else {"title":title}), **info}
            if row:
                db.execute("UPDATE project SET title=?,revision=revision+1,updated=?,design=?,cards=? WHERE id=?",
                           (title, stamp(), encode(board.design), encode(board.cards), project_id))
            else:
                project_id = uuid4().hex
                db.execute("INSERT INTO project(id,title,revision,updated,design,cards) VALUES(?,?,1,?,?,?)",
                           (project_id, title, stamp(), encode(board.design), encode(board.cards)))
            db.execute("UPDATE session SET project_id=?,sheet='main',mode='sheet' WHERE singleton=1", (project_id,))
            self.event(db, "info", f"Обновление из схемы · сохранено размещений {diff['kept_placements']} "
                       f"· на раскладку {len(diff['staged_components'])}", project_id)
            saved = {**self.summary(self.row(db, project_id)), **info}
            if correction is not None:
                self.record_applied_correction(db, correction, saved["revision"], "Плата обновлена из схемы", stamp())
                saved["correction"] = self.correction_value(self.correction_row(db, correction_id))
        if correction_id is not None:
            self.remove_correction_images({correction_id})
        return saved

    def open_file(self, path):
        path = Path(path).resolve()
        if path.suffix.lower() != FILE_EXT:
            raise LibraryError(f"Выберите файл {FILE_EXT}.")
        payload, digest = payload_at(path)
        if (payload.get("format"), payload.get("schema_version")) != (self.file_format, 1):
            raise LibraryError("Неподдерживаемый файл платы.")
        key = os.path.normcase(str(path))
        title = text(payload.get("title"), "Название платы")
        strokes = checked_strokes(payload.get("sketch", []))
        with self.connect(write=True) as db:
            linked = db.execute("SELECT project_id FROM project_file WHERE path=? AND digest=?", (key, digest)).fetchone()
            if linked:
                project_id = linked["project_id"]
            else:
                try:
                    design = mapping(payload["design"], "Плата")
                    parts = mapping(design["components"], "Компоненты")
                    stored = mapping(payload["cards"], "Карточки")
                    cache = {}
                    cards = {board_ref(ref): self.require_card(
                        ref, part["library_id"], part["library_revision"], cache, stored.get(ref)
                    ) for ref, part in parts.items()}
                    board = Board(design, cards)
                except (KeyError, IndexError, AttributeError) as err:
                    raise LibraryError("Повреждены данные файла платы.") from err
                project_id = uuid4().hex
                now = stamp()
                db.execute("INSERT INTO project VALUES(?,?,1,?,?,?,?,?,?)",
                           (project_id, title, now, encode(board.design), encode(cards),
                            int(bool(strokes)), encode(strokes), now if strokes else None))
                self.bind_file(db, project_id, key, digest)
            db.execute("UPDATE session SET project_id=?,sheet='main',mode='sheet' WHERE singleton=1", (project_id,))
            self.event(db, "info", "Файл платы открыт", project_id)
            return {"project": self.summary(self.row(db, project_id)), "path": str(path), "mode": "sheet"}

    def drawing_context(self, project, sheet, x, y):
        if sheet != "main":
            raise LibraryError("Правка относится к области платы.")
        x, y = xy((x, y), "Отметка")
        return snapshot(self.loaded(project), project["title"], x, y, self.get_board_view(project["id"])["visible"])

    def submit_board_correction(self, project_id, expected_revision, x, y, strokes, submission_id=None, *,
                                texts=None, images=None, context=None):
        x, y = xy((x, y), "Отметка")
        return self.submit_correction(project_id, "main", expected_revision, x, y, strokes, submission_id,
                                      texts=texts,images=images,context=context)

    @staticmethod
    def merged(board, changes, snap=False):
        design = deepcopy(board.design)
        changes = mapping(changes, "Изменения")
        if changes.keys() - set(EDIT_MAPS) - set(EDIT_LISTS) - {"export_settings"}:
            raise LibraryError("Недопустимое поле правки платы. Компоненты и связи обновляются импортом схемы.")
        for key in EDIT_LISTS:
            if key in changes:
                design[key] = deepcopy(changes[key])
        options = design["export_settings"]
        if "layers" in changes:
            kept = Board.checked_layers(changes["layers"])
            for removed in board.layers.keys()-kept.keys():
                options["layers"].pop(removed,None)
        if "export_settings" in changes:
            patch = mapping(changes["export_settings"],"Настройки экспорта")
            for key, value in patch.items():
                if key != "layers":
                    options[key] = value
                    continue
                for layer, value in mapping(value,"Слои экспорта").items():
                    if value is None:
                        options["layers"].pop(layer,None)
                        continue
                    layer_patch = mapping(value,"Настройки слоя")
                    current = options["layers"].get(layer,{})
                    combined = current | layer_patch
                    if "objects" in layer_patch:
                        combined["objects"] = current.get("objects",{}) | mapping(layer_patch["objects"],"Объекты")
                    options["layers"][layer] = combined
        if "outline" in changes:
            design.pop("outline_spec", None)
        step = metric(design["grid_mm"], "Шаг сетки", .001, 50)

        def aligned(point):
            if isinstance(point, dict):
                return point
            return tuple(round(round(x/step)*step, 6) for x in xy(point))

        for key in EDIT_MAPS:
            for name, record in mapping(changes.get(key, {}), key).items():
                if record is None:
                    if key not in ("tracks", "vias", "holes", "cutouts", "zones", "keepouts", "placements", "trace_styles",
                                   "via_styles", "silk_references", "silk_labels", "silk_markings"):
                        raise LibraryError(f"{key}: поле {name} обязательно.")
                    design[key].pop(name, None)
                    continue
                if key in ("colors", "fabrication", "cutouts"):
                    design[key][name] = record
                    continue
                record = mapping(record, key)
                current = design[key].get(name, {})
                patch = deepcopy(record)
                if key == "zones":
                    value = merge_zone_settings(current,patch)
                else:
                    value = patch if key == "silk_markings" else current | patch
                if key in ("silk_references", "silk_labels"):
                    value = {field:setting for field,setting in value.items() if setting is not None}
                if key == "trace_styles" and "width_mm" in record and "min_width_mm" not in record:
                    if current.get("min_width_mm") == current.get("width_mm"):
                        value.pop("min_width_mm", None)
                if snap and key == "placements":
                    value["x"], value["y"] = aligned((value.get("x"), value.get("y")))
                elif snap and key in ("vias", "holes", "silk_references", "silk_labels", "silk_markings") and "at" in value:
                    value["at"] = aligned(value.get("at"))
                elif snap and key in ("tracks", "silk_markings") and "points" in record:
                    value["points"] = [aligned(point) for point in items(record["points"], "Точки", 2000)]
                design[key][name] = value
        return design

    def zone_draft(self, project_id, expected_revision, changes):
        changes = mapping(changes,"Правка заливок")
        if changes.keys() - {"zones","keepouts"}:
            raise LibraryError("Для предпросмотра заливок укажите zones или keepouts.")
        summary, board = self.document(project_id)
        revision(summary["revision"],expected_revision)
        draft = Board(self.merged(board,changes),board.cards)
        report, _ = inspect(draft)
        return draft, {**summary,"preview":True,**report}

    def write_design(self, db, row, design, *, title=None, fallback_sheet=None, report_issues=True):
        previous = self.loaded(row)
        if any(design.get(key) != previous.design[key] for key in ("source", "components", "nets")):
            raise LibraryError("Карточки и связи меняются только через импорт схемы.")
        board = Board(design, previous.cards)
        result, _ = inspect(board)
        return self.persist_board(db, row, board, result, report_issues=report_issues)

    def persist_board(self, db, row, board, result, *, report_issues=True, check_keepouts=True):
        if check_keepouts:
            violation = next((item for item in result["issues"] if item["code"] == "copper_keepout"), None)
            if violation is not None:
                raise LibraryError(violation["message"])
        project_id = row["id"]
        db.execute("UPDATE project SET design=?,revision=revision+1,updated=? WHERE id=?",
                   (encode(board.design), stamp(), project_id))
        self.event(db, "info", "Плата обновлена", project_id)
        if report_issues and result["issues"]:
            self.event(db, "error" if result["errors"] else "warning",
                       f"Проверка платы · ошибок {result['errors']} · неразведено {result['unrouted']}", project_id)
        return {**self.summary(self.row(db, project_id)), **result}

    def edit_board(self, project_id, expected_revision, changes, preview=True, snap=False,
                   correction_id=None, result=None):
        boolean(preview, "Предпросмотр")
        boolean(snap, "Привязка к сетке")
        with self.connect() as db:
            row = self.row(db, project_id)
            if correction_id is not None:
                correction = self.correction_row(db, correction_id)
                if correction["project_id"] != project_id or correction["base_revision"] != expected_revision:
                    raise LibraryError("Рисунок относится к другой плате или ревизии.")
                if correction["status"] == "applied":
                    if not preview:
                        return {"id": project_id, "revision": correction["applied_revision"], "preview": False,
                                "correction": self.correction_value(correction)}
                    raise LibraryError("Рисунок уже применён.")
            revision(row["revision"], expected_revision)
            previous = self.loaded(row)
        design = self.merged(previous, changes, snap)
        if preview:
            board = Board(design, previous.cards)
            report, _ = inspect(board)
            return {"id": project_id, "revision": expected_revision, "preview": True,
                    **report, "pads": list(board.pads.values())}
        if correction_id is not None:
            changed = self.apply_correction(correction_id, expected_revision, design, result or "Плата скорректирована")
            return {"id": project_id, "revision": changed["applied_revision"], "preview": False, "correction": changed}
        return {"preview": False, **self.save(project_id, expected_revision, design)}

    def clear_board_routes(self, project_id, expected_revision, preview=True):
        boolean(preview, "Предпросмотр")
        with self.connect(write=not preview) as db:
            row = self.row(db, project_id)
            revision(row["revision"], expected_revision)
            before = self.loaded(row)
            removed = {kind: len(before.design[kind]) for kind in ("tracks", "vias")}
            status = {"preview": preview, "removed": removed, "nets": len(before.nets)}
            if not any(removed.values()):
                return {**self.summary(row), **status, "applied": False}
            board = Board({**before.design, "tracks": {}, "vias": {}}, before.cards)
            report, _ = inspect(board)
            if preview:
                return {**self.summary(row), **report, **status, "applied": False}
            # Existing geometry outside the routing is retained, including any current DRC issues.
            saved = self.persist_board(db, row, board, report, check_keepouts=False)
            return {**saved, **status, "applied": True}

    def arrange_board(self, project_id, expected_revision, at=None, width=None, gap=3, preview=True):
        summary, board = self.document(project_id)
        revision(summary["revision"], expected_revision)
        x0, y0, x1, y1 = board.bounds()
        where = xy(at) if at is not None else (x0+2, y1-2)
        width = metric(width if width is not None else x1-x0-4, "Ширина раскладки")
        gap = metric(gap, "Интервал", .2, 100)
        refs = ordered_staging_refs(board)
        placements = arrange(board, refs, where, width, gap)
        result = self.edit_board(project_id, expected_revision, {"placements": placements}, preview)
        return {**result, "layout": placements}

    def board_info(self, *, editor_pid=None):
        from .model import GRID_STEPS
        return {"data_dir": str(self.root), "library_dir": str(self.library.root), "exports": str(self.exports),
                "units": "mm", "axis": "xy_up", "grid_steps": GRID_STEPS, "active": self.state(editor_pid=editor_pid)}

    @staticmethod
    def layout_pads(board, stage):
        return {**board.pads, **board.placed_pads(stage)}

    @staticmethod
    def component_info(board, ref, stage):
        part = board.components[ref]
        card = board.cards[ref]
        return {"ref":ref, **part, "mpn":card["design"]["mpn"],
                "mount_type":card["footprint"]["mount_type"], "placement":board.design["placements"].get(ref),
                "staging":stage.get(ref)}

    def list_board_components(self, project_id, query="", offset=0, limit=100):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 500:
            raise LibraryError("Укажите offset от 0 и limit от 1 до 500.")
        summary, board = self.document(project_id)
        stage = staging(board)
        words = text(query, "Поиск", COMPONENT_QUERY_LIMIT, True).casefold().split()
        results = [self.component_info(board,ref,stage) for ref, part in board.components.items()
                   if matches_component(ref,part,board.cards[ref],words)]
        end = offset+limit
        return {"revision":summary["revision"],"total":len(results),"items":results[offset:end],
                "next_offset":end if end < len(results) else None}

    def get_board_component(self, project_id, ref):
        summary, board = self.document(project_id)
        ref = board_ref(ref)
        if ref not in board.components:
            raise LibraryError(f"Компонент {ref} не импортирован.")
        stage = staging(board)
        where = board.design["placements"].get(ref) or stage[ref]
        pads = board.placed_pads({ref:where})
        card = board.cards[ref]
        return {**self.component_info(board, ref, stage), "revision":summary["revision"],
                "pads":list(pads.values()), "footprint":card["footprint"],
                "component_clearances":board.component_clearances.get(ref,{})}

    def export_board_routing(self, project_id, expected_revision, nets=None):
        from .zones import zone_summary
        summary, board = self.document(project_id)
        revision(summary["revision"], expected_revision)
        chosen = list(board.nets) if nets is None else items(nets, "Цепи", 10000)
        if not chosen or any(not isinstance(key, str) or key not in board.nets for key in chosen):
            raise LibraryError("Укажите существующие имена цепей.")
        selected = set(chosen)
        stage = staging(board)
        report, _ = inspect(board, include_air=True)
        pads = self.layout_pads(board, stage)
        design = board.design
        pads_out = [{**pad, "placed":pad["ref"] not in stage} for pad in pads.values()]
        payload = {
            "format":"pcb-routing-job", "schema_version":1, "units":"mm", "axis":"xy_up",
            "project_id":project_id, "base_revision":expected_revision, "title":summary["title"],
            **{key:design[key] for key in ("outline","cutouts","grid_mm","layers","fabrication","trace_styles",
                                           "via_styles","tracks","vias","holes","zones","component_clearances",
                                           "keepouts")},
            "cutout_rings":board.cutouts,
            "zone_copper":zone_summary(board,with_rings=True),
            "components":[self.component_info(board,ref,stage) for ref in board.components], "pads":pads_out,
            "drills":[{"owner":name,"net":net,"axis":points,"diameter_mm":diameter,"plated":plated}
                      for _,name,net,points,diameter,plated in drill_data(board)],
            "nets":{key:{**board.nets[key],"rule":board.rule(key)} for key in dict.fromkeys(chosen)},
            "airwires":[wire for wire in report["airwires"] if wire["net"] in selected],
        }
        path = self.write_export(summary, ".route-job.json", (encode(payload)+"\n").encode("utf-8"))
        return {"path":path,"revision":expected_revision,"nest":len(payload["airwires"]),
                "unplaced":len(stage),"errors":report["errors"],"target_nets":len(selected),
                "result":{"format":"pcb-routing-result","schema_version":1,"project_id":project_id,
                          "base_revision":expected_revision,"tracks":{},"vias":{}}}

    @staticmethod
    def get_board_routing_format():
        path = PROJECT_ROOT / "PcbGpt" / "ROUTING.md"
        return {"schema_version":1, "job":"pcb-routing-job", "result":"pcb-routing-result",
                "guide":str(path), "markdown":path.read_text(encoding="utf-8")}

    def export_board_dsn(self, project_id, expected_revision, path=None, overwrite=False):
        boolean(overwrite, "Перезапись")
        summary, board = self.document(project_id)
        revision(summary["revision"], expected_revision)
        default = self.exports / f"{project_id}-r{expected_revision}-{uuid4().hex[:8]}.dsn"
        target = Path(path).resolve() if path is not None else default
        if target.suffix.lower() != ".dsn":
            raise LibraryError("Для экспорта укажите файл .dsn.")
        dsn, do, warnings = specctra.export_design(board, target.name)
        with self.connect(write=True) as db:
            revision(self.row(db, project_id)["revision"], expected_revision)
            rules = specctra.write_design_pair(target, dsn, do, overwrite)
        return {"project_id": project_id, "revision": expected_revision, "dsn_path": str(target),
                "do_path": str(rules), "nets": len(board.nets), "warnings": warnings}

    def import_board_ses(self, project_id, expected_revision, path, preview=True, require_complete=False,
                         source_token=None):
        boolean(preview, "Предпросмотр")
        boolean(require_complete, "Только завершённая трассировка")
        target = Path(path).resolve()
        if target.suffix.lower() != ".ses":
            raise LibraryError("Для импорта укажите файл .ses.")
        session, digest = specctra.read_session(target)
        if source_token is not None and source_token != digest:
            raise LibraryError("Файл SES изменился после предпросмотра.")
        with self.connect(write=not preview) as db:
            row = self.row(db, project_id)
            revision(row["revision"], expected_revision)
            before = self.loaded(row)
            tracks, vias, nets, base_design = specctra.session_routes(before, session)
            design = {**before.design, **specctra.replace_routes(before, tracks, vias, nets)}
            result = self.finish_routing(db, row, Board(design, before.cards), preview, require_complete)
        return {**result, "path": str(target), "source_token": digest, "base_design": base_design,
                "imported": {"tracks": len(tracks), "vias": len(vias), "nets": len(nets)}}

    def import_board_routing(self, project_id, expected_revision, path, preview=True, snap=False,
                             require_complete=False):
        boolean(preview, "Предпросмотр")
        boolean(snap, "Привязка к сетке")
        boolean(require_complete, "Только завершённая трассировка")
        payload, _ = payload_at(Path(path).resolve())
        if (payload.get("format"), payload.get("schema_version")) != ("pcb-routing-result", 1):
            raise LibraryError("Ожидается файл pcb-routing-result версии 1.")
        if payload.get("project_id") != project_id or payload.get("base_revision") != expected_revision:
            raise LibraryError("Файл трассировки относится к другой плате или ревизии.")
        if payload.keys() - {"format","schema_version","project_id","base_revision","tracks","vias"}:
            raise LibraryError("Файл результата может менять только tracks и vias.")
        changes = {kind: mapping(payload.get(kind, {}), kind) for kind in ("tracks","vias")}
        if not any(changes.values()):
            raise LibraryError("В файле трассировки нет изменений.")
        with self.connect(write=not preview) as db:
            row = self.row(db, project_id)
            revision(row["revision"], expected_revision)
            before = self.loaded(row)
            board = Board(self.merged(before, changes, snap), before.cards)
            return self.finish_routing(db, row, board, preview, require_complete)

    def finish_routing(self, db, row, board, preview, require_complete):
        report, _ = inspect(board)
        complete = not (report["unrouted"] or any(issue["code"] in ("unplaced", "isolated_copper")
                                                 for issue in report["issues"]))
        status = {"preview": preview, "complete": complete}
        if preview or report["errors"] or (require_complete and not complete):
            return {**self.summary(row), **report, **status, "applied": False}
        return {**self.persist_board(db, row, board, report), **status, "applied": True}

    def get_board(self, project_id):
        summary, board = self.document(project_id)
        report, connected = inspect(board, include_connectivity=True)
        self.check_schematic_source(board, report)
        stage = staging(board)
        pads = self.layout_pads(board, stage)
        locations = {key:(pad["x"],pad["y"]) for key,pad in pads.items()}
        return {**summary, "design": board.design, "staging": stage, "pads": list(board.pads.values()),
                "ratsnest": ratsnest(board, locations, connected), **report}

    def get_board_keepouts(self, project_id):
        summary, board = self.document(project_id)
        return {"revision":summary["revision"],"layers":list(board.layers),"keepouts":board.design["keepouts"]}
