import re

from .apertures import NUMBER
from .geometry import MAX_COORD_MM, MAX_OBJECTS, arc_center, arc_points, feature, numeric
from .gerber import attribute


UNIT = re.compile(r"(METRIC|INCH)(?:,(LZ|TZ))?(?:,(0+)\.(0+))?")
FORMAT = re.compile(r"(?:FILE_FORMAT\s*=\s*|FORMAT\s*=\s*\{)(\d)\s*:\s*(\d)", re.I)
TOOL = re.compile(fr"T(\d+)(?:C({NUMBER}))?(?:[FSBH Z]{NUMBER})*")
MOTION = re.compile(r"G0?([01235])(?=[XYIJA]|$)")
REPEAT = re.compile(r"R(\d+)(.*)")
FIELD = re.compile(fr"([XYIJA])({NUMBER})")
HEADER = re.compile(r"(?:FMAT|VER|ATC|DETECT|TCST|AFS|RTE|UP|BLKD|CCW|CP|SG),.+")


class DrillReader:
    def __init__(self, checkpoint):
        self.checkpoint = checkpoint
        self.features = []
        self.file_attributes = {}
        self.tool_attributes = {}
        self.object_attributes = ()
        self.apertures = {}
        self.warnings = {}
        self.units = None
        self.factor = 1
        self.digits = None
        self.zeros = None
        self.incremental = False
        self.position = (0.0, 0.0)
        self.aperture = None
        self.mode = 5
        self.tool_down = False
        self.radius = None
        self.finished = False

    def read(self, data):
        offset = 0
        for number, raw in enumerate(data.splitlines(keepends=True), 1):
            if number % 256 == 0:
                self.checkpoint(offset / max(1, len(data)))
            offset += len(raw)
            cmd, _, comment = raw.partition(";")
            try:
                if comment:
                    self.comment(comment.strip())
                cmd = "".join(cmd.upper().split()).rstrip("*")
                if cmd:
                    self.command(cmd)
                if self.finished:
                    break
            except ValueError as exc:
                raise ValueError(f"Строка {number}. {exc}") from exc
        if not self.finished:
            self.warnings["missing_end"] = "В сверловке отсутствует завершающая команда M30."
        if self.units is None:
            self.warnings["implicit_units"] = "В сверловке не заданы единицы. Использованы миллиметры."
            self.units = "mm"
        self.checkpoint(1)
        return self

    def comment(self, text):
        fmt = FORMAT.search(text)
        if fmt:
            self.digits = int(fmt[1]), int(fmt[2])
        if text.startswith("#@!"):
            raw = text[3:].strip()
            name, values = attribute(raw)
            if raw.startswith("TF"):
                self.file_attributes[name] = values
            elif raw.startswith("TA"):
                self.tool_attributes[name] = values
            elif raw.startswith("TO"):
                self.object_attributes = tuple({**dict(self.object_attributes), name: values}.items())
            elif raw.startswith("TD"):
                if name:
                    self.tool_attributes.pop(name, None)
                    self.object_attributes = tuple(row for row in self.object_attributes if row[0] != name)
                else:
                    self.tool_attributes.clear()
                    self.object_attributes = ()
        lower = text.lower()
        if lower.startswith("format="):
            if "suppress leading zeros" in lower:
                self.zeros = "TZ"
            elif "suppress trailing zeros" in lower:
                self.zeros = "LZ"
            self.incremental = "incremental" in lower
        if "type=plated" in lower or "type=non_plated" in lower:
            self.file_attributes.setdefault("FileFunction", ("NonPlated" if "non_plated" in lower else "Plated",))

    def command(self, cmd):
        if cmd in ("M48", "M95", "%", "M47", "M75", "M80", "M81", "M17"):
            if cmd == "M17":
                self.tool_down = False
            return
        if cmd in ("M00", "M30", "M02"):
            self.finished = True
            return
        if cmd in ("M15", "M16"):
            self.tool_down = cmd == "M15"
            return
        if cmd in ("G90", "G91", "ICI,ON", "ICI,OFF"):
            self.incremental = cmd in ("G91", "ICI,ON")
            return
        units = UNIT.fullmatch(cmd)
        if units or cmd in ("M71", "M72"):
            metric = units[1] == "METRIC" if units else cmd == "M71"
            name = "mm" if metric else "inch"
            if self.units and self.units != name:
                raise ValueError("Единицы сверловки изменились внутри файла.")
            self.units, self.factor = name, (1 if metric else 25.4)
            if units:
                self.zeros = units[2] or self.zeros
                if units[3]:
                    self.digits = len(units[3]), len(units[4])
            return
        match = TOOL.fullmatch(cmd)
        if match:
            code = f"T{int(match[1]):02d}"
            if match[2] is not None:
                diameter = numeric(match[2]) * self.factor
                if diameter <= 0:
                    raise ValueError(f"Нулевой диаметр сверла {code}.")
                self.apertures[code] = {"diameter_mm": diameter, "attributes": dict(self.tool_attributes)}
            self.aperture = code
            return
        if cmd.startswith("G04") or cmd.startswith("M97") or cmd.startswith("M98") or HEADER.fullmatch(cmd):
            return
        if "G85" in cmd:
            start, end = cmd.split("G85", 1)
            a = self.point(self.fields(start), self.position)
            b = self.point(self.fields(end), a)
            self.position = b
            self.emit("slot", (a, b))
            return
        match = REPEAT.fullmatch(cmd)
        if match:
            self.repeat_hits(int(match[1]), self.fields(match[2]))
            return
        match = MOTION.match(cmd)
        if match:
            self.mode = int(match[1])
            cmd = cmd[match.end():]
            if self.mode in (0, 5):
                self.tool_down = False
        if cmd:
            self.motion(self.fields(cmd))

    def fields(self, cmd):
        fields = FIELD.findall(cmd)
        if "".join(letter + value for letter, value in fields) != cmd or len(dict(fields)) != len(fields):
            raise ValueError(f"Неподдерживаемая команда сверловки {cmd[:60]}.")
        return dict(fields)

    def coordinate(self, raw):
        digits = self.digits
        if self.zeros and digits is None and "." not in raw:
            digits = (2, 4) if self.units == "inch" else (3, 3)
            self.warnings["implicit_format"] = (
                f"Разрядность сверловки не задана. Принят формат {digits[0]}:{digits[1]}. Проверьте совмещение.")
        if not digits or "." in raw:
            value = numeric(raw)
        else:
            integer, fractional = digits
            digits_text = raw.lstrip("+-")
            if len(digits_text) > integer + fractional:
                raise ValueError("Координата сверловки не соответствует разрядности.")
            if self.zeros == "LZ":
                digits_text = digits_text.ljust(integer + fractional, "0")
            value = (-1 if raw.startswith("-") else 1) * int(digits_text)/10**fractional
        value *= self.factor
        if abs(value) > MAX_COORD_MM:
            raise ValueError("Координата сверловки вне диапазона.")
        return value

    def point(self, fields, old):
        return tuple(self.coordinate(fields[axis]) + (base if self.incremental else 0)
                     if axis in fields else base for axis, base in zip("XY", old))

    def motion(self, fields):
        old = self.position
        end = self.point(fields, old)
        self.position = end
        if self.mode == 5:
            if fields.keys() - {"X", "Y"}:
                raise ValueError("Параметры дуги в режиме сверления.")
            self.emit("hole", (end,))
        elif self.tool_down:
            path = (old, end)
            if self.mode in (2, 3):
                clockwise = self.mode == 2
                if "I" in fields or "J" in fields:
                    center = old[0] + self.coordinate(fields.get("I", "0")), old[1] + self.coordinate(fields.get("J", "0"))
                else:
                    if "A" in fields:
                        self.radius = self.coordinate(fields["A"])
                    if self.radius is None:
                        raise ValueError("Не задан радиус дуги сверловки.")
                    center = arc_center(old, end, self.radius, clockwise)
                path = arc_points(old, end, center, clockwise)
            self.emit("slot", path)

    def emit(self, kind, path):
        tool = self.apertures.get(self.aperture)
        if tool is None:
            raise ValueError(f"Не задан диаметр сверла {self.aperture or 'T' }.")
        if len(self.features) >= MAX_OBJECTS:
            raise ValueError("Слишком много объектов на слое сверловки.")
        self.features.append(feature(kind, path, tool["diameter_mm"], True, self.aperture,
                                     attributes=(*tool["attributes"].items(), *self.object_attributes)))

    def repeat_hits(self, count, fields):
        if fields.keys() - {"X", "Y"} or not fields or count > MAX_OBJECTS:
            raise ValueError("Некорректный повтор отверстий R.")
        x, y = (self.coordinate(fields[axis]) if axis in fields else 0 for axis in "XY")
        for index in range(count):
            if index % 256 == 0:
                self.checkpoint(None)
            self.position = self.position[0] + x, self.position[1] + y
            self.emit("hole", (self.position,))

    def tools(self):
        return self.apertures
