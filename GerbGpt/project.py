from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
from zipfile import BadZipFile, ZipFile

from .drill import DrillReader
from .geometry import combine_bounds, geometry, polygon_rings
from .gerber import GerberReader


MIB = 1024**2
MAX_FILE = 64*MIB
MAX_SOURCES = 300
MAX_PACKAGE = 256*MIB
DRILL_EXT = {".drl", ".xnc", ".xln", ".ncd", ".nc", ".tap", ".cnc", ".drd", ".exc"}
GERBER_EXT = {".gbr", ".grb", ".ger", ".gbx", ".pho", ".art", ".cmp", ".sol", ".plc", ".pls", ".stc", ".sts"}
EXT_ROLES = {".gtl": ("copper", "top"), ".gbl": ("copper", "bottom"), ".gko": ("profile", ""),
             ".gm1": ("profile", ""), ".gml": ("profile", ""), ".gts": ("mask", "top"),
             ".gbs": ("mask", "bottom"), ".gto": ("silk", "top"), ".gbo": ("silk", "bottom"),
             ".gtp": ("paste", "top"), ".gbp": ("paste", "bottom"), ".cmp": ("copper", "top"),
             ".sol": ("copper", "bottom"), ".plc": ("silk", "top"), ".pls": ("silk", "bottom"),
             ".stc": ("mask", "top"), ".sts": ("mask", "bottom")}
KINDS = {"copper": "Медь", "profile": "Контур платы", "mask": "Маска", "silk": "Шелкография",
         "paste": "Паста", "drill": "Сверловка", "component": "Компоненты", "other": "Графика"}
SIDES = {"top": "верх", "bottom": "низ", "inner": "внутренний", "pth": "PTH", "npth": "NPTH"}
FUNCTION_ROLES = {"copper": "copper", "profile": "profile", "soldermask": "mask", "legend": "silk",
                  "paste": "paste", "component": "component", "plated": "drill", "nonplated": "drill"}
COLORS = {"profile": "#F1CE80", "mask": "#6DD5B5", "silk": "#DEE8F1", "paste": "#B7A8D9",
          "drill": "#F2BCD9", "component": "#93D2E7", "other": "#92B1CB"}
COPPER = {"top": "#E69659", "bottom": "#679EDB", "inner": "#92BE83"}
RANK = {"drill": 0, "profile": 1, "silk": 2, "paste": 3, "mask": 4, "copper": 5, "component": 6, "other": 7}
OPACITY = {"mask": 0.38, "paste": 0.58, "copper": 0.90, "silk": 0.88, "drill": 0.95}
SIDE_NAMES = {"top": "top", "bot": "bottom", "bottom": "bottom", "inr": "inner"}
GERBER_HEADER = re.compile(rb"%(?:FS[LT]?[AI]?X\d\dY|MO(?:MM|IN)|ADD\d|TF\.FileFunction)")
DRILL_HEADER = re.compile(rb"(?m)^\s*(?:M48|T\d+C[.\d]|METRIC|INCH)(?=\b|[,.])")


class LoadCancelled(Exception):
    pass


def stat_key(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ino


def normalized_member(name):
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts or ":" in path.parts[0]:
        return None
    return str(path)


def known_name(name):
    path = PurePosixPath(name)
    ext = path.suffix.lower()
    if path.name.lower() == "inspection.json" or ext == ".gbrjob":
        return "metadata"
    if ext in DRILL_EXT:
        return "drill"
    if ext in GERBER_EXT or ext in EXT_ROLES or re.fullmatch(r"\.(?:g\d+|gp\d+|gm\d+)", ext):
        return "gerber"
    return ""


@dataclass(frozen=True, slots=True)
class Source:
    path: Path
    name: str
    layer_id: str
    size: int
    signature: tuple
    member: str | None = None

    def read(self):
        if self.size > MAX_FILE:
            raise ValueError("Файл слоя больше 64 МиБ.")
        if self.member is not None:
            with ZipFile(self.path) as archive, archive.open(self.member) as stream:
                data = stream.read(self.size + 1)
        else:
            with self.path.open("rb") as stream:
                data = stream.read(self.size + 1)
        if len(data) != self.size or stat_key(self.path) != self.signature:
            raise ValueError("Исходный файл изменился. Откройте комплект заново.")
        return data


def source(path, name, position, signature, *, member=None, size=None):
    layer_id = sha256(f"{position}:{name.casefold()}".encode("utf-8")).hexdigest()[:16]
    return Source(path, name, layer_id, signature[0] if size is None else size, signature, member)


def safe_job_json(raw):
    def reject_constant(value):
        raise ValueError(f"Недопустимое значение JSON {value}.")

    data = json.loads(raw, parse_constant=reject_constant)
    if not isinstance(data, dict):
        raise ValueError("Файл описания комплекта должен содержать объект JSON.")
    return data


def source_list(paths):
    inputs, ignored, issues = [], [], []
    for position, path in enumerate(paths):
        if path.suffix.lower() == ".zip":
            signature = stat_key(path)
            with ZipFile(path) as archive:
                names = set()
                for item in archive.infolist():
                    if item.is_dir():
                        continue
                    name = normalized_member(item.filename)
                    if not name or name.casefold() in names:
                        issues.append(issue("error", "archive_name", "Небезопасное или повторное имя в ZIP.", item.filename))
                        continue
                    names.add(name.casefold())
                    if known_name(name) or PurePosixPath(name).suffix.lower() in (".txt", ".out"):
                        inputs.append(source(path, name, position, signature, member=item.filename, size=item.file_size))
                    else:
                        ignored.append(name)
        elif path.is_dir():
            for entry in sorted(path.rglob("*")):
                name = entry.relative_to(path).as_posix()
                if entry.is_file() and known_name(name):
                    inputs.append(source(entry, name, position, stat_key(entry)))
        elif path.suffix.lower() == ".gbrjob":
            descriptor = source(path, path.name, position, stat_key(path))
            inputs.append(descriptor)
            data = safe_job_json(descriptor.read())
            base = path.parent.resolve()
            for name in job_listing(data):
                candidate = (base / name).resolve()
                if candidate.is_relative_to(base) and candidate.is_file():
                    inputs.append(source(candidate, name, position, stat_key(candidate)))
                else:
                    issues.append(issue("warning", "job_missing", "Файл из Gerber Job недоступен.", name))
        else:
            inputs.append(source(path, path.name, position, stat_key(path)))
    if len(inputs) > MAX_SOURCES or sum(min(item.size, MAX_FILE) for item in inputs) > MAX_PACKAGE:
        raise ValueError("Комплект превышает предел в 300 файлов или 256 МиБ распакованных данных.")
    return inputs, ignored, issues


def issue(severity, code, message, file=None):
    return {"severity": severity, "code": code, "message": message, "file": file}


def job_listing(data):
    files = data.get("FilesAttributes")
    if not isinstance(files, list):
        return {}
    return {name: row for row in files if isinstance(row, dict) and isinstance(row.get("Path"), str)
            and (name := normalized_member(row["Path"]))}


def layer_role(name, function, kind):
    path = PurePosixPath(name.lower())
    stem, ext = path.stem, path.suffix
    tag = [value.lower() for value in function]
    raw_role = tag[0] if tag else ""
    if kind == "drill" or raw_role in ("plated", "nonplated", "drill", "rout"):
        if raw_role == "nonplated" or re.search(r"npth|non.?plated", stem):
            return "drill", "npth", None
        if raw_role == "plated" or re.search(r"(?<![a-z])pth|plated", stem):
            return "drill", "pth", None
        return "drill", "", None
    explicit = FUNCTION_ROLES.get(raw_role)
    side = next((SIDE_NAMES[value] for value in tag if value in SIDE_NAMES), "")
    number = next((int(value[1:]) for value in tag if re.fullmatch(r"l\d{1,5}", value)), None)
    if explicit:
        return explicit, side, number
    if ext in EXT_ROLES:
        role, side = EXT_ROLES[ext]
        return role, side, 1 if role == "copper" and side == "top" else None
    if inner := re.fullmatch(r"\.g(?:p)?(\d{1,4})", ext):
        return "copper", "inner", int(inner[1]) + 1
    if re.search(r"outline|profile|edge[_ .-]?cuts", stem):
        return "profile", "", None
    if re.search(r"(^|[-_ .])f[-_ .]|top|front", stem):
        side = "top"
    elif re.search(r"(^|[-_ .])b[-_ .]|bottom|back", stem):
        side = "bottom"
    if stem in ("top", "bottom") or re.search(r"(^|[._-])cu($|[._-])|copper|^l\d+_", stem):
        layer_number = re.search(r"(?:^|[._-])(?:l|in)(\d{1,4})", stem)
        return "copper", side or "inner", int(layer_number[1]) if layer_number else None
    for role, pattern in (("mask", r"mask"), ("silk", r"silk|legend|overlay"), ("paste", r"paste|cream")):
        if re.search(pattern, stem):
            return role, side, None
    return "other", side, None


@dataclass(frozen=True, slots=True, eq=False)
class Layer:
    source: Source
    format: str
    role: str
    side: str
    number: int | None
    units: str
    attributes: dict
    tools: dict
    features: tuple
    bounds: tuple | None
    negative_image: bool

    @property
    def id(self):
        return self.source.layer_id

    def summary(self):
        name = KINDS[self.role]
        if self.side:
            name += " · " + SIDES[self.side]
        if self.side == "inner" and self.number:
            name += f" L{self.number}"
        counts = Counter(item.kind for item in self.features)
        drill_table = []
        if self.format == "drill":
            totals = Counter((item.code, item.kind) for item in self.features)
            drill_table = [{"tool": code, **data, "holes": totals[code, "hole"], "routs": totals[code, "slot"]}
                           for code, data in self.tools.items()]
        return {"id": self.id, "file": self.source.name, "name": name, "format": self.format, "kind": self.role,
                "side": self.side, "copper_layer": self.number, "units": self.units, "bounds_mm": self.bounds,
                "objects": len(self.features), "object_counts": dict(counts), "tools": len(self.tools),
                "negative_image": self.negative_image, "attributes": self.attributes, "drill_table": drill_table}

    def initial_style(self):
        color = COPPER.get(self.side, "#C39168") if self.role == "copper" else COLORS[self.role]
        if self.side == "npth":
            color = "#B4DBF5"
        return {"visible": self.side not in ("bottom", "inner"), "color": color,
                "opacity": OPACITY.get(self.role, 1), "inverted": self.negative_image}


@dataclass(frozen=True, slots=True, eq=False)
class Project:
    paths: tuple[Path, ...]
    fingerprint: str
    layers: tuple[Layer, ...]
    issues: tuple[dict, ...]
    ignored: tuple[str, ...]
    metadata: dict
    bounds: tuple | None

    def summary(self):
        return {"paths": [str(path) for path in self.paths], "fingerprint": self.fingerprint,
                "title": self.paths[0].stem if len(self.paths) == 1 else f"{len(self.paths)} файла",
                "bounds_mm": self.bounds, "layers": [layer.summary() for layer in self.layers],
                "diagnostics": self.issues, "ignored_files": self.ignored[:100],
                "ignored_count": len(self.ignored), "metadata": self.metadata}


def read_project(paths, checkpoint=lambda *_: None):
    checkpoint(0, "Чтение комплекта")
    inputs, ignored, issues = source_list(paths)
    fingerprint = sha256(repr(inputs).encode("utf-8")).hexdigest()
    metadata, job_attributes, drawings = {}, {}, []
    for item in inputs:
        if known_name(item.name) != "metadata":
            drawings.append(item)
            continue
        try:
            data = safe_job_json(item.read())
        except (OSError, RuntimeError, ValueError, BadZipFile) as exc:
            issues.append(issue("warning", "metadata", str(exc), item.name))
            continue
        if item.name.lower().endswith(".gbrjob"):
            parent = PurePosixPath(item.name).parent
            for name, attrs in job_listing(data).items():
                job_attributes[(item.path if item.member else item.path.parent, str(parent / name).casefold())] = attrs
            general = data.get("GeneralSpecs", {})
            if isinstance(general, dict):
                metadata["gerber_job"] = {key: general[key] for key in ("ProjectId", "Size", "LayerNumber", "BoardThickness") if key in general}
        else:
            fields = ("draft", "title", "revision", "gerber_format", "errors", "warnings", "mirrored_layers", "mirror_x", "units")
            metadata["inspection"] = {key: data[key] for key in fields if key in data}
            if data.get("draft") is True:
                issues.append(issue("warning", "draft", "Комплект помечен как черновик.", item.name))
            if data.get("mirrored_layers"):
                issues.append(issue("warning", "mirrored", "В черновике есть зеркальные слои. Проверьте совмещение.", item.name))

    layers = []
    total = sum(item.size for item in drawings)
    completed = 0
    for item in drawings:
        start = completed

        def progress(fraction):
            value = (start + item.size*fraction) / max(1, total) if fraction is not None else None
            checkpoint(value, item.name)

        progress(0)
        try:
            raw = item.read()
            header = raw[:65536]
            kind = ("gerber" if GERBER_HEADER.search(header) else "drill" if DRILL_HEADER.search(header)
                    else known_name(item.name))
            if kind not in ("gerber", "drill"):
                ignored.append(item.name)
                continue
            data = raw.decode("utf-8-sig", errors="replace")
            reader = (DrillReader if kind == "drill" else GerberReader)(progress).read(data)
            attrs = dict(reader.file_attributes)
            job = job_attributes.get((item.path if item.member else item.path.parent, item.name.casefold()), {})
            for key in ("FileFunction", "FilePolarity"):
                if key not in attrs and isinstance(job.get(key), str):
                    attrs[key] = tuple(job[key].split(","))
            role, side, number = layer_role(item.name, attrs.get("FileFunction", ()), kind)
            bounds = combine_bounds(f.bounds for f in reader.features)
            layer = Layer(item, kind, role, side, number, reader.units, attrs, reader.tools(), tuple(reader.features),
                          bounds, getattr(reader, "negative_image", False))
            layers.append(layer)
            issues.extend(issue("warning", code, message, item.name) for code, message in reader.warnings.items())
        except (OSError, ValueError, RuntimeError, BadZipFile) as exc:
            issues.append(issue("error", "read_layer", str(exc), item.name))
        finally:
            completed += item.size
    if not layers:
        message = issues[0]["message"] if issues else "В комплекте нет распознанных файлов Gerber или сверловки."
        raise ValueError(f"{issues[0]['file']}: {message}" if issues and issues[0]["file"] else message)
    if any(stat_key(item.path) != item.signature for item in inputs):
        raise ValueError("Исходный комплект изменился во время чтения. Повторите открытие.")
    layers.sort(key=lambda layer: (layer.side == "bottom", RANK[layer.role], layer.number or 0, layer.source.name.casefold()))
    if not any(layer.bounds for layer in layers):
        issues.append(issue("warning", "empty", "В загруженных слоях нет графических объектов."))
    bounds = combine_bounds(layer.bounds for layer in layers)
    checkpoint(1, "Комплект прочитан")
    return Project(tuple(paths), fingerprint, tuple(layers), tuple(issues), tuple(ignored), metadata, bounds)


@lru_cache(maxsize=2)
def profile_shape(project):
    geo = geometry()
    lines = []
    for layer in project.layers:
        if layer.role == "profile":
            for item in layer.features:
                if item.dark and len(item.path) > 1:
                    lines.append(geo.LineString(item.path))
                elif item.dark:
                    lines.extend(geo.LineString(ring) for part in item.polygons for ring in part)
    return geo.build_area(geo.union_all(lines)) if lines else geo.Polygon()


def profile_rings(project):
    return polygon_rings(profile_shape(project))
