from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from neuroboard.paths import PROJECT_ROOT
from neuroboard.workspace import VIEWPORT, check_pair, initialize, read_state, update_state, viewport_changes

from .fabrication import DEFAULT_PROFILE_ID, standard_profile
from .geometry import (ASSET_FORMATS, MAX_ASSET_BYTES, MOUNT_TYPES, LibraryError, checked_component,
                       mount_type_for_kinds, parameters, string)
from .taxonomy import CATEGORIES, TYPE_CATEGORIES, matches_component, normalize, reference_prefix


class ComponentNotFound(LibraryError):
    pass


PREVIEW_LAYERS = {"copper": "Медь", "silk": "Шелкография", "holes": "Отверстия",
                  "mask": "Маска", "paste": "Паста"}
PREVIEW_MODES = ("footprint", "symbol", "model_3d", "pspice")
LIBRARY_VIEW = {**VIEWPORT, "component_id": None, "mode": "footprint", "unit_id": None,
                "query": "", "archived": False, "rotation": [-0.7, 0.6],
                "layers": [key for key in PREVIEW_LAYERS if key not in ("mask", "paste")]}


def json_text(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def check_revision(row, expected):
    if row is None:
        raise LibraryError("Запись не найдена.")
    if not isinstance(expected, int) or isinstance(expected, bool) or row["revision"] != expected:
        raise LibraryError(f"Версия изменилась. Текущая ревизия: {row['revision']}. Получите запись заново.")


class Library:
    def __init__(self, root=None):
        default_root = PROJECT_ROOT / "library-data"
        self.root = Path(root or os.environ.get("PCB_LIBRARY_DATA") or default_root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.imports = self.root / "imports"
        self.exports = self.root / "exports"
        self.imports.mkdir(exist_ok=True)
        self.exports.mkdir(exist_ok=True)
        self.path = self.root / "library.sqlite3"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS profile (
                    id TEXT PRIMARY KEY, revision INTEGER NOT NULL, name TEXT NOT NULL,
                    config TEXT NOT NULL, notes TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS component (
                    id TEXT PRIMARY KEY, revision INTEGER NOT NULL, identity TEXT NOT NULL,
                    archived INTEGER NOT NULL DEFAULT 0, updated TEXT NOT NULL,
                    design TEXT NOT NULL, footprint TEXT NOT NULL, profile TEXT NOT NULL,
                    UNIQUE(identity)
                );
                CREATE TABLE IF NOT EXISTS asset (
                    component_id TEXT NOT NULL REFERENCES component(id), kind TEXT NOT NULL,
                    filename TEXT NOT NULL, digest TEXT NOT NULL, data BLOB NOT NULL,
                    PRIMARY KEY(component_id, kind)
                );
                CREATE TABLE IF NOT EXISTS event (
                    id INTEGER PRIMARY KEY, at TEXT NOT NULL, level TEXT NOT NULL,
                    actor TEXT NOT NULL, message TEXT NOT NULL
                );
            """)
            initialize(db)

    def get_view(self):
        with self.connect() as db:
            return {**LIBRARY_VIEW, **read_state(db, "library-view")}

    def set_view(self, **changes):
        viewport_changes(changes, min_zoom=0.25, max_zoom=10)
        if "mode" in changes and changes["mode"] not in PREVIEW_MODES:
            raise LibraryError("Неизвестная вкладка предпросмотра.")
        if "query" in changes and (not isinstance(changes["query"], str) or len(changes["query"]) > 1000):
            raise LibraryError("Поисковый запрос должен быть строкой до 1000 символов.")
        if "archived" in changes and type(changes["archived"]) is not bool:
            raise LibraryError("archived должно быть true или false.")
        if "rotation" in changes:
            check_pair(changes["rotation"], "Поворот модели", limit=10_000)
        if "layers" in changes:
            layers = changes["layers"]
            if not isinstance(layers, list) or any(layer not in PREVIEW_LAYERS for layer in layers):
                raise LibraryError("Указан неизвестный слой посадочного места.")
            changes["layers"] = [layer for layer in PREVIEW_LAYERS if layer in layers]
        with self.connect(write=True) as db:
            before = {**LIBRARY_VIEW, **read_state(db, "library-view")}
            component_id = changes.get("component_id", before["component_id"])
            if "component_id" in changes and component_id != before["component_id"]:
                changes.setdefault("unit_id", None)
            if "component_id" in changes or changes.get("unit_id") is not None:
                if component_id is not None and not isinstance(component_id, str):
                    raise LibraryError("ID компонента должен быть строкой.")
                units = ()
                if component_id is not None:
                    row = db.execute("SELECT design, archived FROM component WHERE id=?", (component_id,)).fetchone()
                    if row is None:
                        raise ComponentNotFound("Компонент не найден.")
                    units = (json.loads(row["design"]).get("symbol") or {}).get("units", ())
                    if "component_id" in changes:
                        changes.setdefault("archived", bool(row["archived"]))
                if changes.get("unit_id") is not None and not any(unit["id"] == changes["unit_id"] for unit in units):
                    raise LibraryError("Секция УГО не найдена.")
            return {**LIBRARY_VIEW, **update_state(db, "library-view", changes)}

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, timeout=8)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("PRAGMA foreign_keys=ON")
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    @staticmethod
    def record(db, actor, message, level="ok"):
        db.execute("INSERT INTO event (at, level, actor, message) VALUES (?, ?, ?, ?)",
                   (timestamp(), level, actor, message))

    def log_failure(self, actor, message):
        with self.connect(write=True) as db:
            self.record(db, actor, str(message)[:1000], "error")

    def events(self, limit=100):
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            raise LibraryError("limit должен быть целым от 1 до 200.")
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM event ORDER BY id DESC LIMIT ?", (limit,))]

    @staticmethod
    def profile_value(row):
        if row is None:
            raise LibraryError("Технологический профиль не найден.")
        return {"id": row["id"], "revision": row["revision"], "name": row["name"],
                "parameters": json.loads(row["config"]), "notes": row["notes"]}

    def profiles(self):
        with self.connect() as db:
            profiles = [self.profile_value(row) for row in db.execute("SELECT * FROM profile ORDER BY name, id")]
        return [standard_profile(), *profiles]

    def save_profile(self, name, config, notes="", profile_id=None, expected_revision=None, actor="MCP"):
        if profile_id == DEFAULT_PROFILE_ID:
            raise LibraryError("Для изменения стандартного профиля создайте его копию.")
        name = string(name, "Имя профиля", 100)
        config = parameters(config)
        if not isinstance(notes, str) or len(notes) > 2000:
            raise LibraryError("Заметка профиля должна содержать не более 2000 символов.")
        with self.connect(write=True) as db:
            if profile_id is None:
                profile_id, revision = uuid4().hex, 1
                db.execute("INSERT INTO profile VALUES (?, ?, ?, ?, ?)", (profile_id, revision, name, json_text(config), notes))
            else:
                row = db.execute("SELECT revision FROM profile WHERE id=?", (profile_id,)).fetchone()
                check_revision(row, expected_revision)
                revision = expected_revision + 1
                db.execute("UPDATE profile SET revision=?, name=?, config=?, notes=? WHERE id=?",
                           (revision, name, json_text(config), notes, profile_id))
            self.record(db, actor, f"Профиль {name} сохранён, редакция {revision}")
        return {"id": profile_id, "revision": revision, "name": name, "parameters": config, "notes": notes}

    def remove_profile(self, profile_id, expected_revision, actor="MCP"):
        if profile_id == DEFAULT_PROFILE_ID:
            raise LibraryError("Стандартный профиль встроен в библиотеку.")
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM profile WHERE id=?", (profile_id,)).fetchone()
            check_revision(row, expected_revision)
            if db.execute("SELECT 1 FROM component WHERE json_extract(profile, '$.id')=?", (profile_id,)).fetchone():
                raise LibraryError("Профиль используется компонентами. Их ссылки на профиль нужно перенести.")
            db.execute("DELETE FROM profile WHERE id=?", (profile_id,))
            self.record(db, actor, f"Профиль {row['name']} удалён")
        return {"id": profile_id}

    @staticmethod
    def component_row(db, component_id):
        row = db.execute("SELECT * FROM component WHERE id=?", (component_id,)).fetchone()
        if row is None:
            raise ComponentNotFound("Компонент не найден.")
        return row

    @staticmethod
    def asset_rows(db, component_id):
        return [dict(row) for row in db.execute(
            "SELECT kind, filename, digest AS sha256, length(data) AS bytes FROM asset WHERE component_id=? ORDER BY kind",
            (component_id,))]

    def component_value(self, db, row):
        design = json.loads(row["design"])
        design.setdefault("component_type", None)
        design.setdefault("tags", [])
        if design.get("symbol") is not None:
            design["symbol"].setdefault("ref_prefix", reference_prefix(design["category"], design["component_type"]))
        footprint = json.loads(row["footprint"])
        if "mount_type" not in footprint:
            footprint["mount_type"] = mount_type_for_kinds(pad["kind"] for pad in footprint["pads"])
        return {"id": row["id"], "revision": row["revision"], "archived": bool(row["archived"]),
                "updated": row["updated"], "design": design,
                "profile": json.loads(row["profile"]), "footprint": footprint,
                "assets": self.asset_rows(db, row["id"])}

    def list_components(self, query="", category=None, archived=False, component_type=None, mount_type=None):
        if not isinstance(query, str) or not isinstance(archived, bool):
            raise LibraryError("Неверные параметры поиска.")
        if category is not None and (not isinstance(category, str) or category not in CATEGORIES):
            raise LibraryError("Неизвестная категория.")
        if mount_type is not None and (not isinstance(mount_type, str) or mount_type not in MOUNT_TYPES):
            raise LibraryError("Неизвестный тип монтажа.")
        if component_type is not None:
            if not isinstance(component_type, str) or component_type not in TYPE_CATEGORIES:
                raise LibraryError("Неизвестный тип компонента.")
            if category is not None and TYPE_CATEGORIES[component_type] != category:
                raise LibraryError("Тип компонента не входит в выбранную категорию.")
            category = TYPE_CATEGORIES[component_type]
        tokens = normalize(query).split()
        with self.connect() as db:
            rows = db.execute("""
                SELECT id, revision, updated, json_extract(design, '$.mpn') AS mpn,
                       json_extract(design, '$.display_name') AS display_name,
                       json_extract(design, '$.manufacturer') AS manufacturer,
                       json_extract(design, '$.description') AS description,
                       json_extract(design, '$.category') AS category,
                       json_extract(design, '$.component_type') AS component_type,
                       json_extract(design, '$.footprint.name') AS footprint_name,
                       json_extract(footprint, '$.mount_type') AS mount_type,
                       CASE WHEN json_type(footprint, '$.mount_type') IS NULL THEN (
                           SELECT json_group_array(DISTINCT json_extract(value, '$.kind'))
                           FROM json_each(component.footprint, '$.pads')
                       ) END AS legacy_pad_kinds,
                       json_extract(design, '$.tags') AS tags
                FROM component WHERE archived=? ORDER BY identity
            """, (archived,))
            result = []
            for row in rows:
                entry = dict(row)
                if category is not None and entry["category"] != category:
                    continue
                if component_type is not None and entry["component_type"] != component_type:
                    continue
                legacy_pad_kinds = entry.pop("legacy_pad_kinds")
                if legacy_pad_kinds is not None:
                    entry["mount_type"] = mount_type_for_kinds(json.loads(legacy_pad_kinds))
                if mount_type is not None and entry["mount_type"] != mount_type:
                    continue
                entry["tags"] = json.loads(entry["tags"]) if entry["tags"] is not None else []
                if matches_component(entry, tokens):
                    result.append(entry)
            return result

    def get_component(self, component_id):
        with self.connect() as db:
            db.execute("BEGIN")
            return self.component_value(db, self.component_row(db, component_id))

    def prepare(self, db, design, profile_id, profile_revision):
        if profile_id is None:
            raise LibraryError("Выберите согласованный технологический профиль и укажите его ревизию.")
        if profile_id == DEFAULT_PROFILE_ID:
            profile = standard_profile()
        else:
            row = db.execute("SELECT * FROM profile WHERE id=?", (profile_id,)).fetchone()
            profile = self.profile_value(row)
        check_revision(profile, profile_revision)
        design, footprint = checked_component(design, profile["parameters"])
        return design, footprint, profile

    def validate_component(self, design, profile_id, profile_revision):
        with self.connect() as db:
            design, footprint, profile = self.prepare(db, design, profile_id, profile_revision)
            return {"footprint": footprint, "profile": profile, "symbol": design["symbol"]}

    def save_component(self, design, profile_id, profile_revision, component_id=None, expected_revision=None, actor="MCP"):
        with self.connect(write=True) as db:
            design, footprint, profile = self.prepare(db, design, profile_id, profile_revision)
            identity = json_text([design["manufacturer"].casefold(), design["mpn"].casefold()])
            other = db.execute("SELECT id FROM component WHERE identity=?", (identity,)).fetchone()
            if other is not None and other["id"] != component_id:
                raise LibraryError(f"Компонент с этим производителем и артикулом уже существует: {other['id']}.")
            fields = (identity, timestamp(), json_text(design), json_text(footprint), json_text(profile))
            if component_id is None:
                component_id = uuid4().hex
                db.execute("""INSERT INTO component (id, revision, identity, updated, design, footprint, profile)
                              VALUES (?, 1, ?, ?, ?, ?, ?)""", (component_id, *fields))
            else:
                row = self.component_row(db, component_id)
                check_revision(row, expected_revision)
                if row["archived"]:
                    raise LibraryError("Сначала восстановите компонент из архива.")
                db.execute("""UPDATE component SET identity=?, updated=?, design=?, footprint=?, profile=?,
                              revision=revision+1 WHERE id=?""", (*fields, component_id))
            row = self.component_row(db, component_id)
            self.record(db, actor, f"{design['mpn']} сохранён, редакция {row['revision']}")
            for warning in footprint["warnings"][:5]:
                self.record(db, actor, f"{design['mpn']} · {warning}", "warning")
            return self.component_value(db, row)

    def archive_component(self, component_id, expected_revision, archived=True, actor="MCP"):
        if not isinstance(archived, bool):
            raise LibraryError("archived должен быть true или false.")
        with self.connect(write=True) as db:
            row = self.component_row(db, component_id)
            check_revision(row, expected_revision)
            if bool(row["archived"]) != archived:
                db.execute("UPDATE component SET archived=?, revision=revision+1, updated=? WHERE id=?",
                           (archived, timestamp(), component_id))
                name = json.loads(row["design"])["mpn"]
                self.record(db, actor, f"{name} " + ("перенесён в архив" if archived else "восстановлен из архива"))
            return self.component_value(db, self.component_row(db, component_id))

    def attach_asset(self, component_id, expected_revision, kind, filename, data, actor="MCP"):
        filename = string(filename, "Имя файла", 180)
        if filename in (".", "..") or any(c in filename for c in "/\\:") or any(ord(c) < 32 for c in filename):
            raise LibraryError("Укажите имя файла без пути.")
        if kind not in ASSET_FORMATS or Path(filename).suffix.lower() not in ASSET_FORMATS[kind]:
            raise LibraryError("Расширение файла не подходит для этого вида модели.")
        if not isinstance(data, bytes) or not 0 < len(data) <= MAX_ASSET_BYTES:
            raise LibraryError("Размер файла должен быть от 1 байта до 32 МиБ.")
        digest = sha256(data).hexdigest()
        with self.connect(write=True) as db:
            row = self.component_row(db, component_id)
            check_revision(row, expected_revision)
            if row["archived"]:
                raise LibraryError("Сначала восстановите компонент из архива.")
            db.execute("""INSERT INTO asset VALUES (?, ?, ?, ?, ?)
                          ON CONFLICT(component_id,kind) DO UPDATE SET
                          filename=excluded.filename, digest=excluded.digest, data=excluded.data""",
                       (component_id, kind, filename, digest, data))
            db.execute("UPDATE component SET revision=revision+1, updated=? WHERE id=?", (timestamp(), component_id))
            self.record(db, actor, f"{json.loads(row['design'])['mpn']} · добавлен {filename}")
            return self.component_value(db, self.component_row(db, component_id))

    def detach_asset(self, component_id, expected_revision, kind, actor="MCP"):
        with self.connect(write=True) as db:
            row = self.component_row(db, component_id)
            check_revision(row, expected_revision)
            if row["archived"]:
                raise LibraryError("Сначала восстановите компонент из архива.")
            affected = db.execute("DELETE FROM asset WHERE component_id=? AND kind=?", (component_id, kind)).rowcount
            if not affected:
                raise LibraryError("Файл модели не найден.")
            db.execute("UPDATE component SET revision=revision+1, updated=? WHERE id=?", (timestamp(), component_id))
            self.record(db, actor, f"{json.loads(row['design'])['mpn']} · удалён файл {kind}")
            return self.component_value(db, self.component_row(db, component_id))

    def read_asset(self, component_id, kind):
        with self.connect() as db:
            row = db.execute("SELECT filename, data FROM asset WHERE component_id=? AND kind=?",
                             (component_id, kind)).fetchone()
            if row is None:
                raise LibraryError("Файл модели не найден.")
            return row["filename"], row["data"]

    def read_staged(self, filename):
        filename = string(filename, "Имя входного файла", 180)
        path = (self.imports / filename).resolve()
        if path.parent != self.imports.resolve() or filename != Path(filename).name or not path.is_file():
            raise LibraryError("Файл должен лежать непосредственно в каталоге imports.")
        return read_asset_file(path)

    def export_component(self, component_id):
        with self.connect() as db:
            db.execute("BEGIN")
            row = self.component_row(db, component_id)
            component = self.component_value(db, row)
            files = db.execute("SELECT kind, filename, data FROM asset WHERE component_id=?", (component_id,)).fetchall()
        filename = f"{component_id}-r{component['revision']}-{uuid4().hex[:8]}.zip"
        path = self.exports / filename
        try:
            with ZipFile(path, "x", ZIP_DEFLATED) as zip_file:
                zip_file.writestr("component.json", json.dumps(
                    {"schema_version": 1, **component}, ensure_ascii=False, indent=2))
                for file in files:
                    zip_file.writestr(f"assets/{file['kind']}/{file['filename']}", file["data"])
        except OSError:
            path.unlink(missing_ok=True)
            raise
        return {"path": str(path), "revision": component["revision"]}


def read_asset_file(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_ASSET_BYTES + 1)
    if len(data) > MAX_ASSET_BYTES:
        raise LibraryError("Файл модели превышает 32 МиБ.")
    return data
