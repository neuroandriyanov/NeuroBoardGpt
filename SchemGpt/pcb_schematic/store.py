from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from uuid import uuid4

from neuroboard.paths import PROJECT_ROOT
from neuroboard.workspace import (CATALOGUE, VIEWPORT, catalogue_changes, check_pair, initialize, read_state, update_state,
                                  view_scope, viewport_changes)

from LibGpt.pcb_library.geometry import LibraryError, checked_component
from LibGpt.pcb_library.store import ComponentNotFound, Library

from .component_search import COMPONENT_QUERY_LIMIT, component_matches
from .corrections import STATUSES, snapshot
from .edits import edit_sheet, sheet_view
from .ink_image import checked_images
from .ink_text import checked_texts
from .model import MAX_COMPONENTS, Document, ESKD_STAMPS, blank, choice, identifier, items, mapping, number, sheet_style, size, text, unit_symbols
from .reports import REPORTS, build_report, statistics


EVENT_LIMIT = 1000
SKETCH_WIDTH = 1200
SKETCH_HEIGHT = 800
PEN_MIN = 1
PEN_MAX = 12
PEN_DEFAULT = 1
FILE_EXT = ".pcbsch"
FILE_LIMIT = 128 * 1024**2
SCHEMATIC_VIEW = {**VIEWPORT, **CATALOGUE, "unit_id": None, "net_highlight": None}
COMPONENT_SEARCH = {"query": "", "match": None, "index": None, "total": 0, "request": 0, "opened": False}


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def revision(actual, expected):
    if type(expected) is not int or actual != expected:
        raise LibraryError(f"Ревизия изменилась. Получите документ заново. Текущая ревизия {actual}.")


def current_net_highlight(view, revision):
    highlight = view.get("net_highlight")
    if highlight is not None:
        view["net_highlight"] = (
            {"name": highlight["name"], "at": highlight["at"]} if highlight["revision"] == revision else None
        )
    return view


def checked_net_highlight(value, design, sheet, revision):
    if value is None:
        return None
    value = mapping(value, "Подсветка цепи")
    if value.keys() - {"name", "at"}:
        raise LibraryError("Подсветка цепи принимает name и at.")
    query = text(value.get("name"), "Имя цепи", 48).casefold()
    net = next((net for net in design["nets"] if net["name"].casefold() == query), None)
    if net is None or not any(item["sheet"] == sheet for group in ("wires", "ports") for item in net[group]):
        raise LibraryError("Цепь не найдена на выбранном листе.")
    at = value.get("at")
    if at is not None:
        width, height = size(next(item for item in design["sheets"] if item["id"] == sheet))
        check_pair(at, "Координаты на листе", limit=max(width, height))
        if not (0 <= at[0] <= width and 0 <= at[1] <= height):
            raise LibraryError("Координаты подсветки выходят за границы листа.")
        at = list(at)
    return {"name": net["name"], "at": at, "revision": revision}


def checked_strokes(strokes):
    result = []
    total = 0
    for row in items(strokes, "Штрихи", 4000):
        row = mapping(row, "Штрих")
        points = []
        for point in items(row.get("points"), "Точки штриха", 8000):
            if not isinstance(point, (list,tuple)) or len(point) != 2:
                raise LibraryError("Точка пера задаётся [x, y].")
            points.append([round(number(point[0], "X пера", 0, SKETCH_WIDTH), 2),
                           round(number(point[1], "Y пера", 0, SKETCH_HEIGHT), 2)])
        total += len(points)
        if not points or total > 150_000:
            raise LibraryError("Поддерживается до 150 000 точек эскиза. Каждый штрих содержит хотя бы одну точку.")
        result.append({"width": number(row.get("width", PEN_DEFAULT), "Толщина пера", PEN_MIN, PEN_MAX), "points": points})
    return result


def read_file(path):
    with path.open("rb") as stream:
        data = stream.read(FILE_LIMIT+1)
    if len(data) > FILE_LIMIT:
        raise LibraryError("Файл схемы больше 128 МиБ.")
    return data


def atomic_write(target, data):
    stream = NamedTemporaryFile(dir=target.parent,delete=False)
    staging = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        staging.replace(target)
    finally:
        staging.unlink(missing_ok=True)


class SchematicStore:
    file_extension = FILE_EXT
    file_format = "pcb-schematic"
    empty_design = staticmethod(blank)
    created_message = "Создана схема"
    saved_file_message = "Файл схемы сохранён"
    workspace_defaults = SCHEMATIC_VIEW

    def __init__(self, directory=None, library_dir=None):
        self.root = Path(directory or os.environ.get("PCB_SCHEMATIC_DATA") or PROJECT_ROOT/"schematic-data").resolve()
        self.library = Library(library_dir)
        self.exports = self.root/"exports"
        self.archive = self.root/"logs"/"history.sqlite3"
        self.exports.mkdir(parents=True, exist_ok=True)
        self.archive.parent.mkdir(exist_ok=True)
        self.database = self.root/"schematics.sqlite3"
        with self.connect(archive=True) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS project (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, revision INTEGER NOT NULL, updated TEXT NOT NULL,
                    design TEXT NOT NULL, cards TEXT NOT NULL,
                    sketch_revision INTEGER NOT NULL DEFAULT 0, sketch TEXT NOT NULL DEFAULT '[]', sketch_updated TEXT
                );
                CREATE TABLE IF NOT EXISTS session (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), project_id TEXT, sheet TEXT, mode TEXT
                );
                INSERT OR IGNORE INTO session VALUES (1,NULL,NULL,'sheet');
                CREATE TABLE IF NOT EXISTS project_file (
                    project_id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, digest TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS correction (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
                    project_id TEXT NOT NULL, sheet TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    context TEXT NOT NULL, strokes TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued', created TEXT NOT NULL, updated TEXT NOT NULL,
                    result TEXT, applied_revision INTEGER
                );
                CREATE INDEX IF NOT EXISTS correction_project_sequence ON correction (project_id, sequence);
                CREATE TABLE IF NOT EXISTS event (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, level TEXT NOT NULL,
                    message TEXT NOT NULL, project_id TEXT
                );
                CREATE TABLE IF NOT EXISTS history.event (
                    id INTEGER PRIMARY KEY, at TEXT NOT NULL, level TEXT NOT NULL,
                    message TEXT NOT NULL, project_id TEXT
                );
            """)
            initialize(db)
            db.execute("UPDATE correction SET strokes='[]',context=json_remove(context,'$.items','$.texts','$.images') "
                       "WHERE status='applied' AND (strokes<>'[]' OR json_type(context,'$.texts') IS NOT NULL "
                       "OR json_type(context,'$.images') IS NOT NULL)")
            completed = {row["id"] for row in db.execute("SELECT id FROM correction WHERE status='applied'")}
        if completed:
            self.remove_correction_images(completed)

    def ink_window_geometry(self):
        try:
            return (self.root/"ink-window.txt").read_text(encoding="utf-8").strip() or None
        except FileNotFoundError:
            return None

    def remember_ink_window(self,geometry):
        atomic_write(self.root/"ink-window.txt", (geometry+"\n").encode("utf-8"))

    def ink_pen_width(self):
        try:
            width = int((self.root/"ink-pen-width.txt").read_text(encoding="utf-8"))
        except (OSError,ValueError):
            return PEN_DEFAULT
        return width if PEN_MIN <= width <= PEN_MAX else PEN_DEFAULT

    def ink_settings(self):
        return {"pen_width":self.ink_pen_width(),"window_geometry":self.ink_window_geometry()}

    def set_ink_settings(self,pen_width=None,window_geometry=None):
        if pen_width is not None and (type(pen_width) is not int or not PEN_MIN <= pen_width <= PEN_MAX):
            raise LibraryError(f"Толщина пера задаётся целым числом от {PEN_MIN} до {PEN_MAX}.")
        if window_geometry is not None and (not isinstance(window_geometry,str) or
                not re.fullmatch(r"[1-9][0-9]{0,4}x[1-9][0-9]{0,4}[+-]-?[0-9]{1,6}[+-]-?[0-9]{1,6}",window_geometry)):
            raise LibraryError("Положение окна задаётся в формате 800x615+120+90.")
        if pen_width is not None:
            atomic_write(self.root/"ink-pen-width.txt",f"{pen_width}\n".encode("utf-8"))
        if window_geometry is not None:
            self.remember_ink_window(window_geometry)
        return self.ink_settings()

    @contextmanager
    def connect(self, *, write=False, archive=False):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            if archive or write:
                db.execute("ATTACH DATABASE ? AS history", (str(self.archive),))
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def event(db, level, message, project_id=None):
        db.execute("INSERT INTO event(at,level,message,project_id) VALUES(?,?,?,?)", (stamp(),level,message,project_id))
        cutoff = db.execute("SELECT id FROM event ORDER BY id DESC LIMIT 1 OFFSET ?", (EVENT_LIMIT,)).fetchone()
        if cutoff:
            db.execute("INSERT INTO history.event SELECT * FROM event WHERE id <= ?", (cutoff[0],))
            db.execute("DELETE FROM event WHERE id <= ?", (cutoff[0],))

    def log(self, level, message, project_id=None):
        with self.connect(write=True) as db:
            self.event(db, level, message, project_id)

    def log_failure(self, actor, message):
        self.log("error", "Операция редактора не выполнена", (self.state()["project"] or {}).get("id"))

    @staticmethod
    def row(db, project_id):
        row = db.execute("SELECT * FROM project WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise LibraryError("Схема не найдена.")
        return row

    @staticmethod
    def summary(row):
        return {key: row[key] for key in ("id", "title", "revision", "updated", "sketch_revision", "sketch_updated")}

    def list(self):
        with self.connect() as db:
            return [self.summary(row) for row in db.execute(
                "SELECT id,title,revision,updated,sketch_revision,sketch_updated FROM project ORDER BY updated DESC,id")]

    def state(self):
        with self.connect() as db:
            db.execute("BEGIN")
            current = db.execute("SELECT project_id,sheet,mode FROM session WHERE singleton=1").fetchone()
            project = db.execute(
                "SELECT id,title,revision,updated,sketch_revision,sketch_updated FROM project WHERE id=?", (current[0],)).fetchone()
            event_id = db.execute("SELECT MAX(id) FROM event").fetchone()[0]
            view = read_state(db, view_scope(current[0], current[1])) if project else {}
            if project and self.file_extension == FILE_EXT:
                current_net_highlight(view, project["revision"])
            search = {"component_search": self.component_search_state(db, project)} if (
                project and self.file_extension == FILE_EXT
            ) else {}
            return {"project": self.summary(project) if project else None, "sheet": current[1],
                    "mode": current[2], "event_id": event_id or 0,"pen_width":self.ink_pen_width(),
                    "workspace_view": {**self.workspace_defaults, **view}, **search}

    @staticmethod
    def component_search_state(db, row):
        saved = read_state(db, f"schematic_component_search/{row['id']}")
        if saved.get("revision") != row["revision"]:
            return {**COMPONENT_SEARCH, "revision": row["revision"]}
        return {**COMPONENT_SEARCH, **saved}

    def get_schematic_component_search(self, project_id):
        with self.connect() as db:
            db.execute("BEGIN")
            row = self.row(db, project_id)
            return {"project_id": project_id, **self.component_search_state(db, row)}

    def find_schematic_component(self, project_id, query, sheet=None, next_match=False):
        query = text(query, "Поиск по схеме", COMPONENT_QUERY_LIMIT, True)
        if type(next_match) is not bool:
            raise LibraryError("Укажите next_match как true или false.")
        with self.connect(write=True) as db:
            row = self.row(db, project_id)
            design = json.loads(row["design"])
            current = db.execute("SELECT project_id,sheet,mode FROM session WHERE singleton=1").fetchone()
            if sheet is not None and sheet not in {item["id"] for item in design["sheets"]}:
                raise LibraryError("Лист не найден.")
            preferred = sheet
            if preferred is None and current["project_id"] == project_id:
                preferred = current["sheet"]
            previous = self.component_search_state(db, row)
            hits = component_matches(design, json.loads(row["cards"]), query) if query else []
            index = None
            match = None
            opened = False
            if hits:
                if next_match and previous["query"].casefold() == query.casefold() and previous["index"] is not None:
                    index = (previous["index"] + 1) % len(hits)
                else:
                    index = next((i for i, item in enumerate(hits) if item["sheet"] == preferred), 0)
                match = hits[index]
                sketch_open = current["mode"] == "sketch"
                opened = not sketch_open or current["project_id"] == project_id
                if opened:
                    db.execute("UPDATE session SET project_id=?,sheet=?,mode=? WHERE singleton=1",
                               (project_id, match["sheet"], "sketch" if sketch_open else "sheet"))
            result = update_state(db, f"schematic_component_search/{project_id}", {
                "revision": row["revision"], "query": query, "match": match, "index": index,
                "total": len(hits), "request": previous["request"] + 1, "opened": opened,
            })
        return {"project_id": project_id, **result}

    def view_sheet(self, db, project_id, sheet):
        row = self.row(db, project_id)
        design = json.loads(row["design"])
        sheets = [item["id"] for item in design["sheets"]]
        if sheet is None:
            current = db.execute("SELECT project_id,sheet FROM session WHERE singleton=1").fetchone()
            sheet = current[1] if current[0] == project_id and current[1] in sheets else sheets[0]
        if sheet not in sheets:
            raise LibraryError("Лист не найден.")
        return sheet, row["revision"], design

    def get_schematic_view(self, project_id, sheet=None):
        with self.connect() as db:
            db.execute("BEGIN")
            sheet, revision, _ = self.view_sheet(db, project_id, sheet)
            view = read_state(db, view_scope(project_id, sheet))
        return {"project_id": project_id, "sheet": sheet, **SCHEMATIC_VIEW, **current_net_highlight(view, revision)}

    def set_schematic_view(self, project_id, sheet=None, **changes):
        viewport_changes(changes)
        catalogue_changes(self.library, changes)
        with self.connect(write=True) as db:
            sheet, revision, design = self.view_sheet(db, project_id, sheet)
            scope = view_scope(project_id, sheet)
            before = read_state(db, scope)
            if "net_highlight" in changes:
                changes["net_highlight"] = checked_net_highlight(changes["net_highlight"], design, sheet, revision)
            current_card = changes.get("card_id", before.get("card_id"))
            if current_card != before.get("card_id"):
                changes.setdefault("unit_id", None)
            unit_id = changes.get("unit_id")
            if unit_id is not None:
                if not isinstance(unit_id, str) or current_card is None or unit_id not in unit_symbols(
                    self.library.get_component(current_card)
                ):
                    raise LibraryError("Секция УГО не найдена.")
            view = update_state(db, scope, changes)
        return {"project_id": project_id, "sheet": sheet, **SCHEMATIC_VIEW, **current_net_highlight(view, revision)}

    def create(self, title=None, activate=True, path=None, overwrite=False):
        if title is None and path is not None:
            title = Path(path).stem
        title = text(title, "Название схемы")
        with self.connect(write=True) as db:
            project_id = uuid4().hex
            db.execute("INSERT INTO project(id,title,revision,updated,design,cards) VALUES(?,?,1,?,?,?)",
                       (project_id, title, stamp(), encode(self.empty_design()), "{}"))
            row = self.row(db,project_id)
            self.event(db,"info",self.created_message,project_id)
            result = self.summary(row)
            if path is not None:
                saved = self.write_project_file(db,row,path,overwrite)
                result["path"] = saved["path"]
            if activate:
                db.execute("UPDATE session SET project_id=?,sheet='main',mode='sheet' WHERE singleton=1", (project_id,))
            return result

    def select(self, project_id, sheet=None, mode=None):
        if mode not in (None,"sheet","sketch","correction"):
            raise LibraryError("Режим должен быть sheet, sketch или correction.")
        with self.connect(write=True) as db:
            row = self.row(db, project_id)
            current = db.execute("SELECT project_id,sheet,mode FROM session WHERE singleton=1").fetchone()
            sheets = [item["id"] for item in json.loads(row["design"])["sheets"]]
            if sheet is None:
                sheet = current[1] if current[0] == project_id else sheets[0]
            if sheet not in sheets:
                raise LibraryError("Лист не найден.")
            if mode is None:
                mode = current[2] if current[0] == project_id else "sheet"
            db.execute("UPDATE session SET project_id=?,sheet=?,mode=? WHERE singleton=1", (project_id,sheet,mode))
            if current[0] != project_id:
                self.event(db,"info","Открыта схема",project_id)
            return {"project":self.summary(row), "sheet":sheet, "mode":mode}

    def close_ink_mode(self,project_id,mode):
        with self.connect(write=True) as db:
            db.execute("UPDATE session SET mode='sheet' WHERE singleton=1 AND project_id=? AND mode=?",(project_id,mode))

    def library_card(self, card_id, ref, fetched):
        if card_id not in fetched:
            try:
                fetched[card_id] = self.library.get_component(card_id)
            except ComponentNotFound as exc:
                raise LibraryError(f"{ref}: карточка {card_id} отсутствует в библиотеке. "
                                   "Сначала добавьте компонент в библиотеку.") from exc
        return fetched[card_id]

    def cards(self, design, existing):
        design = mapping(design, "Схема")
        cards = {}
        fetched = {}
        for part in items(design.get("components", []), "Компоненты", MAX_COMPONENTS):
            part = mapping(part, "Компонент")
            ref = text(part.get("ref"),"Поз. обозначение",24).upper()
            card_id = text(part.get("card_id"),"Карточка библиотеки",64)
            pinned = part.get("card_revision")
            current = existing.get(ref)
            if current and card_id == current["id"] and (pinned is None or pinned == current["revision"]):
                cards[ref] = current
                continue
            card = self.library_card(card_id, ref, fetched)
            if card["archived"]:
                raise LibraryError(f"{ref}: сначала восстановите карточку из архива библиотеки.")
            if pinned is not None:
                revision(card["revision"], pinned)
            cards[ref] = card
        return cards

    def validate(self, design, project_id=None):
        existing = {}
        if project_id is not None:
            with self.connect() as db:
                existing = json.loads(self.row(db,project_id)["cards"])
        doc = Document(design,self.cards(design,existing))
        return {"issues": doc.problems, "pins": doc.pin_positions(), "layout": doc.layout(), "design": doc.design}

    def save(self, project_id, expected_revision, design, title=None, *, fallback_sheet=None, report_issues=True):
        with self.connect(write=True) as db:
            row = self.row(db,project_id)
            revision(row["revision"],expected_revision)
            return self.write_design(db,row,design,title=title,fallback_sheet=fallback_sheet,report_issues=report_issues)

    def write_design(self,db,row,design,*,title=None,fallback_sheet=None,report_issues=True):
        project_id = row["id"]
        title = row["title"] if title is None else text(title,"Название схемы")
        cards = self.cards(design,json.loads(row["cards"]))
        doc = Document(design,cards)
        db.execute("UPDATE project SET title=?,revision=revision+1,updated=?,design=?,cards=? WHERE id=?",
                   (title,stamp(),encode(doc.design),encode(cards),project_id))
        current = db.execute("SELECT project_id,sheet FROM session WHERE singleton=1").fetchone()
        if current[0] == project_id and current[1] not in doc.sheets:
            db.execute("UPDATE session SET sheet=? WHERE singleton=1", (fallback_sheet or next(iter(doc.sheets)),))
        self.event(db,"info","Схема сохранена",project_id)
        if report_issues and doc.problems:
            errors = sum(issue["level"] == "error" for issue in doc.problems)
            self.event(db,"error" if errors else "warning",
                       f"Проверка схемы · ошибок {errors}, предупреждений {len(doc.problems)-errors}",project_id)
        return {**self.summary(self.row(db,project_id)),"issues":doc.problems}

    def document(self, project_id):
        with self.connect() as db:
            row = self.row(db,project_id)
            summary = self.summary(row)
            doc = Document(json.loads(row["design"]),json.loads(row["cards"]))
            return summary,doc

    def get(self, project_id):
        summary, doc = self.document(project_id)
        return {**summary,"design":doc.design,"pins":doc.pin_positions(),"layout":doc.layout(),"issues":doc.problems}

    def get_sheet(self, project_id, sheet):
        summary, doc = self.document(project_id)
        return {**summary, **sheet_view(doc, sheet)}

    def get_statistics(self, project_id):
        summary, doc = self.document(project_id)
        return {**summary, **statistics(doc)}

    def check(self, project_id, level=None, offset=0, limit=100):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 500:
            raise LibraryError("Укажите offset от 0 и limit от 1 до 500.")
        choice(level, (None, "error", "warning"), "Уровень проверки")
        summary, doc = self.document(project_id)
        counts = self.issue_counts(doc.problems)
        issues = doc.problems if level is None else [issue for issue in doc.problems if issue["level"] == level]
        return {**summary, **counts, "total": len(issues), "items": issues[offset:offset+limit],
                "next_offset": offset+limit if offset+limit < len(issues) else None}

    @staticmethod
    def issue_counts(issues):
        errors = sum(issue["level"] == "error" for issue in issues)
        return {"errors": errors, "warnings": len(issues) - errors}

    def edit(self, project_id, expected_revision, sheet, changes, preview=True, correction_id=None, result=None):
        if type(preview) is not bool or (result is not None and correction_id is None):
            raise LibraryError("Укажите логический preview. Поле result относится к рисунку в очереди.")
        with self.connect() as db:
            row = self.row(db, project_id)
            correction = self.correction_row(db, correction_id) if correction_id is not None else None
        if correction is not None:
            if correction["project_id"] != project_id or (correction["sheet"] or sheet) != sheet:
                raise LibraryError("Рисунок относится к другому проекту или листу.")
            if correction["status"] == "applied" and not preview:
                applied = self.apply_correction(correction_id, expected_revision, None, result, report_issues=False)
                return {"id": project_id, "revision": correction["applied_revision"], "preview": False,
                        "sheet": sheet, "correction": applied}
            if correction["base_revision"] != expected_revision or correction["status"] == "applied":
                raise LibraryError("Рисунок уже обработан или его исходная ревизия отличается.")
        revision(row["revision"], expected_revision)
        design, touched = edit_sheet(json.loads(row["design"]), sheet, changes)
        if preview:
            doc = Document(design, self.cards(design, json.loads(row["cards"])))
            issues = sorted(doc.problems, key=lambda issue: issue["level"] != "error")
            return {"id": project_id, "revision": row["revision"], "preview": True, "sheet": sheet,
                    "pins": [pin for pin in doc.pin_positions(sheet) if pin["ref"] in touched],
                    "layout": doc.layout()[sheet], **self.issue_counts(issues), "issues": issues[:30]}
        if correction is not None:
            applied = self.apply_correction(correction_id, expected_revision, design, result, report_issues=False)
            saved = {"id": project_id, "revision": applied["applied_revision"], "correction": applied}
            issues = applied.pop("issues", None)
        else:
            saved = self.save(project_id, expected_revision, design, report_issues=False)
            issues = saved.pop("issues")
        return {**saved, "sheet": sheet, "preview": False, **(self.issue_counts(issues) if issues is not None else {})}

    def add_sheet(self, project_id, expected_revision, title=None, format=None, orientation=None, stamp=None):
        _, doc = self.document(project_id)
        active = self.state()
        base = doc.sheets.get(active["sheet"]) if active["project"] and active["project"]["id"] == project_id else None
        base = base or list(doc.sheets.values())[-1]
        count = len(doc.sheets)+1
        if title is None:
            used_titles = {sheet["title"].casefold() for sheet in doc.sheets.values()}
            number = count
            while f"лист {number}" in used_titles:
                number += 1
            title = f"Лист {number}"
        sheet = {"id":"sheet_"+uuid4().hex[:10], "title":title,
                 "format":format or base["format"], "orientation":orientation or base["orientation"]}
        if stamp is not None or "stamp" in base:
            sheet["stamp"] = stamp if stamp is not None else base["stamp"]
        self.align_sheet(sheet,doc.design["stamp"],count-1)
        doc.design["sheets"].append(sheet)
        reply = self.save(project_id,expected_revision,doc.design)
        self.select(project_id,sheet["id"],"sheet")
        return dict(reply,sheet=sheet["id"])

    @staticmethod
    def align_sheet(sheet, default_stamp, index):
        if sheet["format"] == "A4" and sheet_style(sheet,default_stamp,index) in ESKD_STAMPS:
            sheet["orientation"] = "portrait"

    def set_sheet(self, project_id, expected_revision, sheet, title=None, format=None, orientation=None, stamp=None):
        _, doc = self.document(project_id)
        if sheet not in doc.sheets:
            raise LibraryError("Лист не найден.")
        row = doc.sheets[sheet]
        for field,value in (("title",title),("format",format),("orientation",orientation),("stamp",stamp)):
            if value is not None:
                row[field] = value
        self.align_sheet(row,doc.design["stamp"],list(doc.sheets).index(sheet))
        return self.save(project_id,expected_revision,doc.design)

    def delete_sheet(self, project_id, expected_revision, sheet):
        summary,doc = self.document(project_id)
        revision(summary["revision"],expected_revision)
        if sheet not in doc.sheets:
            raise LibraryError("Лист не найден.")
        if len(doc.sheets) == 1:
            raise LibraryError("В схеме должен остаться хотя бы один лист.")
        design = doc.design
        index = list(doc.sheets).index(sheet)
        design["sheets"] = [row for row in design["sheets"] if row["id"] != sheet]
        fallback_sheet = design["sheets"][min(index,len(design["sheets"])-1)]["id"]

        remaining = []
        for part in design["components"]:
            units = {key:placement for key,placement in part["units"].items() if placement["sheet"] != sheet}
            if units:
                remaining.append(dict(part,units=units))
        design["components"] = remaining
        for net in design["nets"]:
            for field in ("wires","ports"):
                net[field] = [item for item in net[field] if item["sheet"] != sheet]
        design["nets"] = [net for net in design["nets"] if net["wires"] or net["ports"]]
        design["notes"] = [note for note in design["notes"] if note["sheet"] != sheet]

        remaining_pins = {(ref,number):doc.anchor((ref,unit,number))
                          for (ref,unit,number),pin in doc.pins.items() if pin["sheet"] != sheet}
        design["no_connect"] = []
        for pin, anchor in doc.no_connect.items():
            if pin in remaining_pins:
                placement = doc.pins[(anchor["ref"],anchor["unit"],anchor["pin"])]
                design["no_connect"].append(anchor if placement["sheet"] != sheet else remaining_pins[pin])
        return self.save(project_id,expected_revision,design,fallback_sheet=fallback_sheet)

    def file_path(self, project_id):
        with self.connect() as db:
            row = db.execute("SELECT path FROM project_file WHERE project_id=?", (project_id,)).fetchone()
            return row[0] if row else None

    def save_file(self, project_id, expected_revision, path=None, overwrite=False):
        with self.connect(write=True) as db:
            row = self.row(db,project_id)
            revision(row["revision"],expected_revision)
            return self.write_project_file(db,row,path,overwrite)

    def write_project_file(self, db, row, path, overwrite):
        project_id = row["id"]
        attached = db.execute("SELECT path,digest FROM project_file WHERE project_id=?", (project_id,)).fetchone()
        if path is None and not attached:
            raise LibraryError("Укажите имя файла .pcbsch.")
        target = Path(path if path is not None else attached["path"]).resolve()
        if target.suffix.lower() != self.file_extension:
            raise LibraryError(f"Файл должен иметь расширение {self.file_extension}.")
        key = os.path.normcase(str(target))
        if target.exists() and not overwrite:
            if not attached or attached["path"] != key or sha256(read_file(target)).hexdigest() != attached["digest"]:
                raise LibraryError("Файл уже существует или изменился. Выберите другое имя либо подтвердите замену.")
        payload = {"format":self.file_format, "schema_version":1, "title":row["title"],
                   "design":json.loads(row["design"]), "cards":json.loads(row["cards"]), "sketch":json.loads(row["sketch"])}
        data = (json.dumps(payload,ensure_ascii=False,indent=2)+"\n").encode("utf-8")
        if len(data) > FILE_LIMIT:
            raise LibraryError("Файл схемы больше 128 МиБ.")
        atomic_write(target,data)
        self.bind_file(db,project_id,key,sha256(data).hexdigest())
        self.event(db,"info",self.saved_file_message,project_id)
        return {"path":str(target),"project_id":project_id,"revision":row["revision"]}

    @staticmethod
    def bind_file(db,project_id,path,digest):
        db.execute("DELETE FROM project_file WHERE path=? AND project_id<>?", (path,project_id))
        db.execute("INSERT INTO project_file VALUES(?,?,?) ON CONFLICT(project_id) DO UPDATE SET path=excluded.path,digest=excluded.digest",
                   (project_id,path,digest))

    def imported_document(self, payload):
        raw = mapping(payload.get("cards"), "Карточки схемы")
        design = mapping(payload.get("design"), "Схема")
        cards = {}
        fetched = {}
        try:
            for part in items(design.get("components", []), "Компоненты", MAX_COMPONENTS):
                part = mapping(part, "Компонент")
                ref = text(part.get("ref"), "Позиционное обозначение", 24).upper()
                card_id = text(part.get("card_id"), "Карточка библиотеки", 64)
                pinned = part["card_revision"]
                original = raw[ref]
                if original["id"] != card_id or type(pinned) is not int or pinned < 1 or original["revision"] != pinned:
                    raise LibraryError(f"Карточка {ref} не соответствует ссылке в файле.")
                current = self.library_card(card_id, ref, fetched)
                if pinned > current["revision"]:
                    raise LibraryError(f"{ref}: для открытия схемы обновите карточку {card_id} в библиотеке "
                                       f"до ревизии {pinned} или новее.")
                if pinned == current["revision"]:
                    cards[ref] = current
                    continue
                original_design, footprint = checked_component(original["design"], original["profile"]["parameters"])
                if any(original_design[key].casefold() != current["design"][key].casefold()
                       for key in ("mpn", "manufacturer")):
                    raise LibraryError(f"{ref}: артикул или производитель в файле отличается от карточки {card_id}. "
                                       "Откройте схему с соответствующей копией библиотеки.")
                cards[ref] = dict(original, design=original_design, footprint=footprint)
        except (KeyError, TypeError, IndexError, AttributeError) as exc:
            raise LibraryError("Повреждены данные компонентов в файле схемы.") from exc
        return Document(design, cards), cards

    def open_file(self, path):
        source = Path(path).resolve()
        if source.suffix.lower() != FILE_EXT:
            raise LibraryError("Выберите файл схемы .pcbsch.")
        data = read_file(source)
        key,digest = os.path.normcase(str(source)),sha256(data).hexdigest()
        payload = mapping(json.loads(data.decode("utf-8-sig")),"Файл схемы")
        if payload.get("format") != "pcb-schematic" or payload.get("schema_version") != 1:
            raise LibraryError("Неподдерживаемый формат файла схемы.")
        title, strokes = text(payload.get("title"),"Название схемы"), checked_strokes(payload.get("sketch",[]))
        with self.connect(write=True) as db:
            attached = db.execute("SELECT project_id FROM project_file WHERE path=? AND digest=?", (key,digest)).fetchone()
            if attached:
                project_id = attached["project_id"]
                row = self.row(db,project_id)
                first_sheet = json.loads(row["design"])["sheets"][0]["id"]
            else:
                doc, cards = self.imported_document(payload)
                project_id = uuid4().hex
                first_sheet = next(iter(doc.sheets))
                now = stamp()
                db.execute("INSERT INTO project VALUES(?,?,1,?,?,?,?,?,?)",
                           (project_id,title,now,encode(doc.design),encode(cards),int(bool(strokes)),encode(strokes),now if strokes else None))
                self.bind_file(db,project_id,key,digest)
                row = self.row(db,project_id)
            db.execute("UPDATE session SET project_id=?,sheet=?,mode='sheet' WHERE singleton=1", (project_id,first_sheet))
            self.event(db,"info","Файл схемы открыт",project_id)
            return {"project":self.summary(row),"sheet":first_sheet,"mode":"sheet","path":str(source)}

    def sketch(self, project_id):
        with self.connect() as db:
            row = self.row(db,project_id)
            return {"project_id":project_id,"revision":row["sketch_revision"],"updated":row["sketch_updated"],
                    "width":SKETCH_WIDTH,"height":SKETCH_HEIGHT,"strokes":json.loads(row["sketch"])}

    def sketch_status(self, project_id):
        with self.connect() as db:
            row = db.execute("SELECT sketch_revision,sketch_updated FROM project WHERE id=?", (project_id,)).fetchone()
            if row is None:
                raise LibraryError("Схема не найдена.")
            return {"project_id":project_id,"revision":row[0],"updated":row[1]}

    def save_sketch(self, project_id, expected_revision, strokes, *, announce=True):
        strokes = checked_strokes(strokes)
        with self.connect(write=True) as db:
            row = self.row(db,project_id)
            revision(row["sketch_revision"],expected_revision)
            if encode(strokes) == row["sketch"]:
                return {"project_id":project_id,"revision":expected_revision}
            db.execute("UPDATE project SET sketch_revision=sketch_revision+1,sketch=?,sketch_updated=? WHERE id=?",
                       (encode(strokes),stamp(),project_id))
            if announce:
                self.event(db,"info","Эскиз обновлён",project_id)
            return {"project_id":project_id,"revision":expected_revision+1}

    @staticmethod
    def correction_row(db, correction_id):
        row = db.execute("SELECT * FROM correction WHERE id=?",(correction_id,)).fetchone()
        if row is None:
            raise LibraryError("Рисунок не найден.")
        return row

    @staticmethod
    def correction_label(row):
        title = "Правка" if row["sheet"] else "Эскиз"
        return f"{title} №{row['sequence']}"

    @staticmethod
    def correction_value(row, *, include_ink=False):
        value = {key:row[key] for key in ("id","sequence","project_id","sheet","base_revision","status","created","updated",
                                         "result","applied_revision")}
        context = json.loads(row["context"])
        value["kind"] = "correction" if row["sheet"] else "sketch"
        value["sheet"] = row["sheet"] or None
        value.update({key:context.get(key) for key in ("anchor","sheet_title","view","marker")})
        if include_ink:
            value["items"] = context.get("items",[])
            value["texts"] = context.get("texts",[])
            value["images"] = context.get("images",[])
            value["strokes"] = json.loads(row["strokes"])
        return value

    def submit_correction(self,project_id,sheet,expected_revision,x,y,strokes,submission_id=None,*,
                          texts=None,images=None,context=None):
        sheet = identifier(sheet,"Лист")
        return self.submit_drawing(project_id,sheet,expected_revision,strokes,submission_id,(x,y),
                                   texts=texts,images=images,context=context)

    def submit_sketch(self,project_id,expected_revision,strokes,submission_id=None,*,texts=None,images=None):
        return self.submit_drawing(project_id,"",expected_revision,strokes,submission_id,texts=texts,images=images)

    def submit_drawing(self,project_id,sheet,expected_revision,strokes,submission_id,anchor=None,*,
                       texts=None,images=None,context=None):
        ink = encode(checked_strokes(strokes))
        notes = checked_texts([] if texts is None else texts)
        pictures = checked_images([] if images is None else images)
        if ink == "[]" and not notes and not pictures:
            raise LibraryError("Добавьте рисунок, текст или картинку перед отправкой.")
        key = uuid4().hex if submission_id is None else identifier(submission_id,"Идентификатор отправки")
        with self.connect(write=True) as db:
            found = db.execute("SELECT * FROM correction WHERE id=?",(key,)).fetchone()
            if found:
                previous = self.correction_value(found)
                if (found["project_id"],found["sheet"],found["base_revision"]) != (project_id,sheet,expected_revision):
                    raise LibraryError("Идентификатор отправки уже принадлежит другому рисунку.")
                if previous["status"] != "applied":
                    location = previous["anchor"]
                    context = json.loads(found["context"])
                    if (ink != found["strokes"] or notes != context.get("texts",[]) or pictures != context.get("images",[]) or
                            (anchor and (location["x"],location["y"]) != tuple(round(v,3) for v in anchor))):
                        raise LibraryError("Данные повторной отправки отличаются от сохранённого рисунка.")
                return previous
            project = self.row(db,project_id)
            revision(project["revision"],expected_revision)
            # The editor can provide the snapshot shown when the point was selected.
            if context is not None:
                context = context.copy()
            else:
                context = self.drawing_context(project, sheet, *anchor) if anchor is not None else {}
            if notes:
                context["texts"] = notes
            if pictures:
                context["images"] = pictures
            now = stamp()
            db.execute("INSERT INTO correction(id,project_id,sheet,base_revision,context,strokes,created,updated) VALUES(?,?,?,?,?,?,?,?)",
                       (key,project_id,sheet,expected_revision,encode(context),ink,now,now))
            saved = self.correction_row(db,key)
            suffix = "добавлена" if sheet else "добавлен"
            self.event(db,"info",f"{self.correction_label(saved)} {suffix} в очередь",project_id)
            return self.correction_value(saved)

    def drawing_context(self, project, sheet, x, y):
        doc = Document(json.loads(project["design"]), json.loads(project["cards"]))
        if sheet not in doc.sheets:
            raise LibraryError("Лист правки отсутствует в проекте.")
        return snapshot(self.summary(project), doc, sheet, x, y)

    def corrections(self,project_id,status=None,after_sequence=0,limit=30):
        if status is not None and status not in STATUSES:
            raise LibraryError("Неизвестный статус рукописной правки.")
        if type(after_sequence) is not int or after_sequence<0 or type(limit) is not int or not 1<=limit<=100:
            raise LibraryError("Укажите after_sequence от 0 и limit от 1 до 100.")
        with self.connect() as db:
            self.row(db,project_id)
            query = ("SELECT * FROM correction WHERE project_id=? AND sequence>? "
                     "AND ((? IS NULL AND status<>'applied') OR status=?) ORDER BY sequence LIMIT ?")
            rows = db.execute(query,(project_id,after_sequence,status,status,limit)).fetchall()
            return {"items":[self.correction_value(row) for row in rows]}

    def next_correction(self,project_id,after_sequence):
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM project WHERE id=?",(project_id,)).fetchone():
                raise LibraryError("Схема не найдена.")
            row = db.execute("SELECT * FROM correction WHERE project_id=? AND sequence>? AND status IN ('queued','received') "
                             "ORDER BY sequence LIMIT 1",(project_id,after_sequence)).fetchone()
            return self.correction_value(row) if row else None

    def get_correction(self,correction_id):
        with self.connect(write=True) as db:
            row = self.correction_row(db,correction_id)
            if row["status"] == "applied":
                raise LibraryError("Выполненный рисунок удалён из очереди.")
            if row["status"] == "queued":
                db.execute("UPDATE correction SET status='received',updated=? WHERE id=?",(stamp(),correction_id))
                suffix = "получена" if row["sheet"] else "получен"
                self.event(db,"info",f"{self.correction_label(row)} {suffix} через MCP",row["project_id"])
                row = self.correction_row(db,correction_id)
            return self.correction_value(row,include_ink=True)

    def clarify_correction(self,correction_id):
        with self.connect(write=True) as db:
            row = self.correction_row(db,correction_id)
            if row["status"] == "applied":
                raise LibraryError("Рисунок уже обработан.")
            if row["status"] != "needs_clarification":
                db.execute("UPDATE correction SET status='needs_clarification',updated=? WHERE id=?",(stamp(),correction_id))
                self.event(db,"warning",f"{self.correction_label(row)} требует уточнения",row["project_id"])
            return self.correction_value(self.correction_row(db,correction_id))

    def apply_correction(self,correction_id,expected_revision,design,result=None,*,report_issues=True):
        output = self.apply_corrections([correction_id],expected_revision,design,result,report_issues=report_issues)
        correction = output["corrections"][0]
        if "issues" in output:
            correction["issues"] = output["issues"]
        return correction

    def record_applied_correction(self, db, row, revision, result, updated):
        db.execute("UPDATE correction SET status='applied',updated=?,result=?,applied_revision=?,"
                   "strokes='[]',context=json_remove(context,'$.items','$.texts','$.images') WHERE id=?",
                   (updated,result,revision,row["id"]))
        suffix = "внесена" if row["sheet"] else "обработан"
        self.event(db,"info",f"{self.correction_label(row)} {suffix}",row["project_id"])

    def apply_corrections(self,correction_ids,expected_revision,design,result=None,*,report_issues=True):
        result = text(result if result is not None else "Схема скорректирована","Описание правки",160)
        ids = [identifier(key,"ID рисунка") for key in items(correction_ids,"Рисунки",100)]
        if not ids or len(set(ids)) != len(ids):
            raise LibraryError("Укажите один или несколько разных ID рисунков.")
        with self.connect(write=True) as db:
            rows = [self.correction_row(db,key) for key in ids]
            project_id = rows[0]["project_id"]
            if any(row["project_id"] != project_id for row in rows):
                raise LibraryError("Выберите рисунки одного проекта.")
            applied = [row["applied_revision"] for row in rows if row["status"] == "applied"]
            if applied:
                if len(applied) != len(rows) or len(set(applied)) != 1:
                    raise LibraryError("Один из рисунков уже обработан отдельно.")
                output = {"applied_revision":applied[0]}
            else:
                project = self.row(db,project_id)
                revision(project["revision"],expected_revision)
                if any(expected_revision != row["base_revision"] for row in rows):
                    raise LibraryError("Лист изменился после отправки рисунка. Проверьте текущий чертёж и запросите новую отметку.")
                saved = self.write_design(db,project,design,report_issues=report_issues)
                now = stamp()
                for row in rows:
                    self.record_applied_correction(db,row,saved["revision"],result,now)
                output = {"applied_revision":saved["revision"],"issues":saved["issues"]}
            output["corrections"] = [self.correction_value(self.correction_row(db,key)) for key in ids]
        self.remove_correction_images(set(ids))
        return output

    def write_correction_image(self,correction_id,data):
        with self.connect(write=True) as db:
            row = self.correction_row(db,correction_id)
            if row["status"] == "applied":
                raise LibraryError("Выполненный рисунок удалён из очереди.")
            target = self.exports/f"{row['id']}-r{row['base_revision']}.correction.png"
            if not target.is_file() or target.read_bytes() != data:
                atomic_write(target,data)
        return str(target)

    def remove_correction_images(self,completed):
        for path in self.exports.glob("*.correction.png"):
            # Both versions use the original ID followed by "-r" and a revision.
            owner,_,_ = path.name.rpartition("-r")
            if owner in completed:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    # Windows viewers may hold the file open. Retry on the next launch.
                    pass

    def events(self, limit=100, before=None, archived=False):
        if type(limit) is not int or not 1 <= limit <= EVENT_LIMIT or (before is not None and type(before) is not int):
            raise LibraryError("Укажите целый limit от 1 до 1000 и, при необходимости, целый before.")
        with self.connect(archive=archived) as db:
            table = "history.event" if archived else "event"
            rows = db.execute(f"SELECT * FROM {table} WHERE (? IS NULL OR id < ?) ORDER BY id DESC LIMIT ?",
                              (before,before,limit+1)).fetchall()
            return {"items":[dict(row) for row in rows[:limit]], "next_before":rows[limit-1]["id"] if len(rows)>limit else None}

    def write_export(self, summary, suffix, data):
        # A unique, complete file becomes visible only after a successful write.
        target = self.exports/f"{summary['id']}-r{summary['revision']}-{uuid4().hex[:8]}{suffix}"
        atomic_write(target,data)
        return str(target)

    def export_report(self, project_id, expected_revision, kind, *, path=None):
        summary, doc = self.document(project_id)
        revision(summary["revision"], expected_revision)
        data, suffix, groups = build_report(summary, doc, kind)
        if path is None:
            path = self.write_export(summary, suffix, data)
        else:
            target = Path(path).resolve()
            if target.suffix.lower() != ".xlsx":
                raise LibraryError("Для ведомости выберите файл .xlsx.")
            atomic_write(target, data)
            path = str(target)
        self.log("info", f"{REPORTS[kind][0]} · {Path(path).name}", project_id)
        return {"path": path, "project_id": project_id, "revision": summary["revision"],
                "part_groups": groups, "components": len(doc.components)}

    def export_board(self, project_id, expected_revision):
        summary,doc = self.document(project_id)
        revision(summary["revision"],expected_revision)
        payload = self.handoff(summary, doc)
        path = self.write_export(summary,".pcb-net.json",json.dumps(payload,ensure_ascii=False,indent=2).encode("utf-8"))
        self.log("info","Подготовлен файл для платы",project_id)
        return {"path":path,"schema_version":1,"components":len(payload["components"]),"nets":len(payload["nets"]),"issues":doc.problems}

    @staticmethod
    def handoff(summary, doc):
        if not doc.components:
            raise LibraryError("Разместите компоненты перед экспортом платы.")
        if any(issue["level"] == "error" for issue in doc.problems):
            raise LibraryError("Исправьте ошибки связности и геометрии перед экспортом платы.")
        components = []
        sheets = {key: index for index, key in enumerate(doc.sheets)}
        for ref, component in doc.components.items():
            card = doc.cards[ref]
            components.append({"ref":ref, "value":component["value"],"library_id":card["id"],
                               "library_revision":card["revision"],"mpn":card["design"]["mpn"],
                               "manufacturer":card["design"]["manufacturer"],"footprint":card["footprint"],
                               "fabrication":card["profile"],"placement":None,
                               "sheet_index": min(sheets[unit["sheet"]] for unit in component["units"].values())})
        nets = [{"name":net["name"],"class":net["class"],"pads":[{"ref":ref,"number":pin} for ref,pin in sorted(net["pins"])]}
                for net in doc.nets if net["pins"]]
        return {"format":"pcb-schematic-handoff","schema_version":1,"units":"mm","footprint_view":"top_y_up",
                   "source":{key:summary[key] for key in ("id","title","revision")},
                   "components":components,"nets":nets}
