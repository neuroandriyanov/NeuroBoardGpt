from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from threading import Lock, Thread
from time import monotonic, sleep, time
from uuid import uuid4
from zipfile import BadZipFile

from neuroboard.paths import PROJECT_ROOT
from neuroboard.workspace import initialize, read_state, update_state

from .desktop import window_command
from .inspect import MEASUREMENT_MODES, get_layer, measure
from .project import MAX_SOURCES, LoadCancelled, read_project, safe_job_json
from .view import VIEW_FIELDS, boolean, check_selection, choice, default_view, integer, layer_changes, object_refs, point, view_changes


SESSION_FORMAT = "neuroboard-gerber-view"
SESSION_EXT = ".gerbview"
PROJECT = "gerber/project"
VIEW = "gerber/view"
LOAD = "gerber/load"
START_TIMEOUT = 60


def write_result(path, suffix, data, overwrite):
    boolean(overwrite)
    if not isinstance(path, str) or not path:
        raise ValueError("Укажите путь для сохранения.")
    target = Path(path).expanduser().absolute()
    if target.suffix.lower() != suffix:
        raise ValueError(f"Используйте расширение {suffix}.")
    if not overwrite and target.exists():
        raise ValueError("Файл уже существует.")
    stream = NamedTemporaryFile(dir=target.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        if overwrite:
            temporary.replace(target)
        elif os.name == "nt":
            temporary.rename(target)
        else:
            os.link(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return str(target)


def relative_path(path, parent):
    try:
        return os.path.relpath(path, parent)
    except ValueError:
        return str(path)


def read_session(path):
    with path.open("rb") as stream:
        data = stream.read(2*1024**2 + 1)
    if len(data) > 2*1024**2:
        raise ValueError("Файл сеанса больше 2 МиБ.")
    model = safe_job_json(data)
    if model.get("format") != SESSION_FORMAT or model.get("version") != 1 or not isinstance(model.get("view"), dict):
        raise ValueError("Неподдерживаемый формат сеанса GerbGpt.")
    paths = checked_paths(model.get("paths"), path.parent)
    if any(item.suffix.lower() == SESSION_EXT for item in paths):
        raise ValueError("Сеанс должен ссылаться на исходные файлы Gerber и сверловки.")
    return paths, model["view"], model.get("fingerprint")


def checked_paths(values, parent=PROJECT_ROOT):
    if (not isinstance(values, (list, tuple)) or not 1 <= len(values) <= MAX_SOURCES or
            not all(isinstance(item, str) and item.strip() for item in values)):
        raise ValueError("Укажите один или несколько путей к исходным файлам.")
    return tuple(dict.fromkeys((parent / Path(item).expanduser()).resolve() for item in values))


def restore_view(project, saved, fingerprint):
    view = default_view(project)
    if saved is None:
        return view
    old_styles = saved.get("layers", {})
    if not isinstance(old_styles, dict) or not isinstance(saved.get("order", []), list):
        raise ValueError("Повреждены настройки слоёв в сеансе.")
    changes = {key: old_styles[key] for key in view["layers"] if key in old_styles}
    order = [key for key in saved.get("order", []) if isinstance(key, str) and key in view["layers"]]
    order = list(dict.fromkeys([*order, *view["order"]]))
    view.update(layer_changes(view, changes, order))
    options = {key: saved[key] for key in VIEW_FIELDS if key in saved and key not in ("active_layer", "compare", "size_px")}
    active = saved.get("active_layer")
    if isinstance(active, str) and active in view["layers"]:
        options["active_layer"] = active
    pair = saved.get("compare")
    if isinstance(pair, list) and all(isinstance(key, str) and key in view["layers"] for key in pair):
        options["compare"] = pair
    view.update(view_changes(view, options))
    layer_info = {layer.id: {"objects": len(layer.features)} for layer in project.layers}
    selection = saved.get("selection", {})
    if not isinstance(selection, dict):
        raise ValueError("Повреждён контекст осмотра в сеансе.")
    if project.fingerprint != fingerprint:
        selection = {"note": selection.get("note", "")}
    view["selection"] = check_selection(selection, view["selection"], layer_info)
    result = saved.get("measurement")
    if project.fingerprint == fingerprint and isinstance(result, dict):
        mode = choice(result.get("mode"), MEASUREMENT_MODES, "Неизвестный режим измерения")
        refs = object_refs(result.get("objects", []), layer_info, limit=2)
        points = [] if mode == "clearance" else checked_points(result.get("points_mm", []))
        view["measurement"] = measure(project, mode, points, refs, boolean(result.get("complete", False)))
    return view


def checked_points(values):
    if not isinstance(values, list) or len(values) > 200:
        raise ValueError("Перечислите до 200 точек в миллиметрах.")
    return [point(item) for item in values]


def load_status(db):
    status = read_state(db, LOAD)
    if status.get("state") == "running" and time() - status["updated_at"] > START_TIMEOUT:
        status = {**status, "state": "failed", "error": "Открытие прервалось. Повторите загрузку комплекта."}
    return status or None


class GerberSession:
    def __init__(self, data_dir=None, *, background=True):
        self.root = (Path(data_dir) if data_dir else PROJECT_ROOT / "gerber-data").resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / "viewer.sqlite3"
        self.background = background
        self.cache = {}
        self.cache_lock = Lock()
        with self.connect(write=True) as db:
            initialize(db)

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.database, timeout=7)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    def log_failure(self, interface, message):
        logging.getLogger("GerbGpt").warning("%s · %s", interface, message)

    def status(self):
        with self.connect() as db:
            return {"data_dir": str(self.root), "project": read_state(db, PROJECT).get("active"),
                    "view": read_state(db, VIEW).get("active"), "load": load_status(db), "window_command": window_command(db)}

    def start(self, paths, *, append=False, reload=False, wait=False):
        append, reload, wait = boolean(append), boolean(reload), boolean(wait)
        selected = checked_paths(paths)
        if any(item.suffix.lower() == SESSION_EXT for item in selected) and (len(selected) != 1 or append):
            raise ValueError("Открывайте файл сеанса отдельно.")
        return self._start(selected, append=append, reload=reload, wait=wait)

    def reload(self, *, wait=False):
        boolean(wait)
        return self._start(None, reload=True, wait=wait)

    def retry(self, load_id, *, wait=False):
        boolean(wait)
        job = self.load(load_id)
        if job["state"] not in ("cancelled", "failed"):
            raise ValueError("Повтор доступен после остановки или ошибки загрузки.")
        return self.start(job["paths"], append=job["append"], reload=job["reload"], wait=wait)

    def _start(self, paths, *, append=False, reload=False, wait=False):
        with self.connect(write=True) as db:
            previous = load_status(db)
            if previous and previous["state"] == "running":
                raise ValueError("Идёт открытие комплекта. Дождитесь результата или остановите загрузку.")
            active = read_state(db, PROJECT).get("active")
            old_view = read_state(db, VIEW).get("active") if (append or reload) and active else None
            fingerprint = active["fingerprint"] if old_view is not None else None
            if paths is None:
                if not active:
                    raise ValueError("Сначала откройте комплект Gerber.")
                paths = tuple(Path(path) for path in active["paths"])
            original = paths
            if append and active:
                paths = tuple(dict.fromkeys([*(Path(path) for path in active["paths"]), *paths]))
            job = {"id": uuid4().hex, "state": "running", "progress": 0, "file": "Подготовка", "error": None,
                   "paths": [str(path) for path in original], "updated_at": time(), "project_id": None,
                   "append": append, "reload": reload}
            update_state(db, LOAD, job)
        args = (job["id"], paths, old_view, fingerprint)
        if self.background and not wait:
            Thread(target=self._load, args=args, name="GerbGpt loader", daemon=True).start()
            return job
        self._load(*args)
        return self.load(job["id"])

    def _load(self, load_id, paths, previous_view, fingerprint):
        next_update = 0.0

        def checkpoint(fraction, name):
            nonlocal next_update
            now = monotonic()
            if now < next_update:
                return
            next_update = now + .20
            with self.connect(write=True) as db:
                job = read_state(db, LOAD)
                if job.get("id") != load_id or job["state"] != "running":
                    raise LoadCancelled
                patch = {"file": name, "updated_at": time()}
                if fraction is not None:
                    patch["progress"] = min(.99, round(fraction, 3))
                update_state(db, LOAD, patch)

        try:
            if len(paths) == 1 and paths[0].suffix.lower() == SESSION_EXT:
                paths, previous_view, fingerprint = read_session(paths[0])
            project = read_project(paths, checkpoint)
            summary = {**project.summary(), "id": load_id}
            default = restore_view(project, previous_view, fingerprint)
            with self.connect(write=True) as db:
                job = read_state(db, LOAD)
                if job.get("id") != load_id or job["state"] != "running":
                    return
                if previous_view is not None and (job["append"] or job["reload"]):
                    # Layer controls and notes may have changed while the import was running.
                    latest = read_state(db, VIEW).get("active") or previous_view
                    if latest != previous_view:
                        default = restore_view(project, latest, fingerprint)
                self._cache(load_id, project)
                update_state(db, PROJECT, {"active": summary})
                update_state(db, VIEW, {"active": default})
                update_state(db, LOAD, {"state": "completed", "progress": 1, "file": "", "project_id": load_id,
                                        "updated_at": time()})
        except LoadCancelled:
            return
        except Exception as exc:
            if not isinstance(exc, (OSError, ValueError, TypeError, RuntimeError, BadZipFile, sqlite3.Error)):
                logging.getLogger("GerbGpt").exception("Ошибка загрузки")
            with self.connect(write=True) as db:
                job = read_state(db, LOAD)
                if job.get("id") == load_id and job["state"] == "running":
                    update_state(db, LOAD, {"state": "failed", "error": str(exc), "updated_at": time()})

    def _cache(self, key, project):
        with self.cache_lock:
            self.cache[key] = project
            if len(self.cache) > 2:
                del self.cache[next(iter(self.cache))]

    def load(self, load_id=None):
        with self.connect() as db:
            job = load_status(db)
            if load_id is not None and (job is None or job["id"] != load_id):
                raise ValueError("Загрузка с указанным идентификатором не найдена.")
            return job

    def wait(self, load_id, timeout_ms=5000):
        if not isinstance(load_id, str):
            raise ValueError("Укажите идентификатор загрузки.")
        timeout = integer(timeout_ms, 0, 10000, "Ожидание в миллисекундах")
        until = monotonic() + timeout/1000
        while True:
            job = self.load(load_id)
            remaining = until - monotonic()
            if job["state"] != "running" or remaining <= 0:
                return job
            sleep(min(.15, remaining))

    def cancel(self, load_id):
        with self.connect(write=True) as db:
            job = load_status(db)
            if not job or job["id"] != load_id:
                raise ValueError("Загрузка с указанным идентификатором не найдена.")
            if job["state"] == "running":
                return update_state(db, LOAD, {"state": "cancelled", "updated_at": time()})
            return job

    def close(self):
        with self.connect(write=True) as db:
            job = load_status(db)
            if job and job["state"] == "running":
                update_state(db, LOAD, {"state": "cancelled", "updated_at": time()})
            update_state(db, PROJECT, {"active": None})
            update_state(db, VIEW, {"active": None})
        return {"project": None}

    def active(self, db, expected_project=None, expected_revision=None):
        project = read_state(db, PROJECT).get("active")
        view = read_state(db, VIEW).get("active")
        if project is None:
            raise ValueError("Сначала откройте комплект Gerber.")
        if expected_project is not None and project["id"] != expected_project:
            raise ValueError("Активный комплект изменился. Прочтите состояние GerbGpt.")
        if expected_revision is not None and view["revision"] != expected_revision:
            raise ValueError("Вид изменился. Прочтите состояние GerbGpt.")
        return project, view

    def snapshot(self, expected_project=None):
        with self.connect() as db:
            return self.active(db, expected_project)

    def project_data(self, summary):
        key = summary["id"]
        with self.cache_lock:
            cached = self.cache.get(key)
        if cached is not None:
            return cached
        project = read_project(tuple(Path(path) for path in summary["paths"]))
        if project.fingerprint != summary["fingerprint"]:
            raise ValueError("Исходный комплект изменился. Выполните повторное открытие.")
        self._cache(key, project)
        return project

    def write_view(self, db, project, view, changes):
        new = {**view, **changes}
        if new != view:
            new["revision"] += 1
            update_state(db, VIEW, {"active": new})
        return {"project_id": project["id"], "view": new}

    def edit_view(self, *, changes=None, layers=None, order=None, selection=None,
                  expected_project=None, expected_revision=None):
        if changes is not None and not isinstance(changes, dict):
            raise ValueError("Изменения вида должны быть объектом.")
        with self.connect(write=True) as db:
            project, view = self.active(db, expected_project, expected_revision)
            patch = view_changes(view, changes) if changes is not None else {}
            if layers is not None or order is not None:
                patch.update(layer_changes(view, layers, order))
            if selection is not None:
                layer_info = {row["id"]: row for row in project["layers"]}
                patch["selection"] = check_selection(selection, view["selection"], layer_info)
            return self.write_view(db, project, view, patch)

    def update_view(self, changes, *, selection=None, expected_project=None, expected_revision=None):
        if not isinstance(changes, dict):
            raise ValueError("Изменения вида должны быть объектом.")
        return self.edit_view(changes=changes, selection=selection, expected_project=expected_project,
                              expected_revision=expected_revision)

    def update_layers(self, *, changes=None, order=None, view=None, selection=None, expected_project=None, expected_revision=None):
        return self.edit_view(changes=view, layers=changes, order=order, selection=selection,
                              expected_project=expected_project, expected_revision=expected_revision)

    def select(self, changes, *, expected_project=None, expected_revision=None):
        if not isinstance(changes, dict):
            raise ValueError("Контекст осмотра должен быть объектом.")
        return self.edit_view(selection=changes, expected_project=expected_project, expected_revision=expected_revision)

    def measurement(self, *, mode=None, points_mm=None, objects=None, final=True, show=True, expected_project=None,
                    expected_revision=None):
        summary, view = self.snapshot(expected_project)
        if expected_revision is not None and expected_revision != view["revision"]:
            raise ValueError("Вид изменился. Прочтите состояние GerbGpt.")
        final, show = boolean(final), boolean(show)
        result = None
        if mode is not None:
            choice(mode, MEASUREMENT_MODES, "Неизвестный режим измерения")
            layers = {row["id"]: row for row in summary["layers"]}
            points = checked_points([] if points_mm is None else points_mm)
            refs = object_refs([] if objects is None else objects, layers, limit=2)
            project = self.project_data(summary) if refs else None
            result = measure(project, mode, points, refs, final)
        elif points_mm is not None or objects is not None:
            raise ValueError("Для измерения укажите режим.")
        if show:
            with self.connect(write=True) as db:
                current, view = self.active(db, summary["id"], expected_revision)
                changes = {"measurement": result}
                if mode is not None:
                    changes["mode"] = mode
                return self.write_view(db, current, view, changes)
        return {"project_id": summary["id"], "measurement": result}

    def save(self, path, overwrite=False):
        project, view = self.snapshot()
        if not isinstance(path, str) or not path:
            raise ValueError("Укажите путь для сохранения сеанса.")
        parent = Path(path).expanduser().absolute().parent
        sources = [relative_path(item, parent) for item in project["paths"]]
        saved = {"format": SESSION_FORMAT, "version": 1, "paths": sources, "fingerprint": project["fingerprint"],
                 "view": view}
        data = json.dumps(saved, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
        return {"path": write_result(path, SESSION_EXT, data, overwrite), "project_id": project["id"]}

    def source(self, layer_id, start_line=1, limit=100):
        start_line = integer(start_line, 1, 10_000_000, "Начальная строка")
        limit = integer(limit, 1, 300, "Число строк")
        project, _ = self.snapshot()
        layer = get_layer(self.project_data(project), layer_id)
        lines = layer.source.read().decode("utf-8-sig", errors="replace").splitlines()
        end = min(len(lines), start_line-1+limit)
        page = lines[start_line-1:end]
        return {"layer_id": layer.id, "file": layer.source.name, "start_line": start_line, "line_count": len(lines),
                "next_line": end+1 if end < len(lines) else None, "lines": [line[:2000] for line in page],
                "truncated_lines": sum(len(line) > 2000 for line in page)}
