from math import dist, pi
import re

from .apertures import Aperture, NUMBER, draw_aperture, stamp
from .geometry import (MAX_COORD_MM, MAX_OBJECTS, arc_points, arc_sweep, contour_rings, feature,
                       geometry, matrix, numeric, transform_feature, transform_rings)


COMMAND = re.compile(r"%([^%]*)%|([^*%]+)\*")
FORMAT = re.compile(r"FS([LT]?)([AI]?)X([0-9])([0-9])Y([0-9])([0-9])")
OPERATION = re.compile(fr"(?:X({NUMBER}))?(?:Y({NUMBER}))?(?:I({NUMBER}))?(?:J({NUMBER}))?(?:D0?([123]))?")
SELECT = re.compile(r"D(\d+)")
GCODE = re.compile(r"G(\d{1,2})")
DEFINITION = re.compile(r"ADD(\d+)([^,]+)(?:,(.+))?")
REPEAT = re.compile(fr"SRX(\d+)Y(\d+)I({NUMBER})J({NUMBER})")
LEGACY_DEFAULTS = {"ASAXBY", "MIA0B0", "OFA0B0", "SFA1B1", "IR0", "IJA0B0"}


def attribute(raw):
    name, *values = raw[2:].split(",")
    return name.lstrip("."), tuple(values)


class GerberReader:
    def __init__(self, checkpoint):
        self.checkpoint = checkpoint
        self.features = []
        self.blocks = []
        self.repeat = None
        self.apertures = {}
        self.macros = {}
        self.file_attributes = {}
        self.aperture_attributes = {}
        self.object_attributes = ()
        self.warnings = {}
        self.fmt = None
        self.units = None
        self.factor = 1
        self.incremental = False
        self.position = (0.0, 0.0)
        self.aperture_code = None
        self.mode = 1
        self.operation = 1
        self.quadrant = 75
        self.dark = True
        self.negative_image = False
        self.mirror = "N"
        self.scale = 1.0
        self.angle = 0.0
        self.contours = None
        self.contour = None
        self.finished = False

    def read(self, data):
        offset = 0
        try:
            for index, command in enumerate(COMMAND.finditer(data)):
                if index % 4096 == 0:
                    self.checkpoint(command.start() / max(1, len(data)))
                if data[offset:command.start()].strip():
                    raise ValueError("Незавершённая команда.")
                offset = command.start()
                if command[1] is not None:
                    self.extended(command[1])
                else:
                    self.standard(command[2].strip())
                offset = command.end()
                if self.finished:
                    break
            if self.blocks or self.repeat or self.contours is not None:
                raise ValueError("Незакрытый блок, повтор или область.")
            if data[offset:].strip():
                raise ValueError("Неожиданные данные после последней команды.")
            if not self.finished:
                self.warnings["missing_end"] = "В файле отсутствует завершающая команда M02."
            if self.units is None:
                raise ValueError("В Gerber не заданы единицы измерения MO.")
            if self.fmt is None:
                raise ValueError("В Gerber отсутствует формат координат FS.")
        except (ValueError, geometry().GEOSException) as exc:
            raise ValueError(f"Строка {data.count(chr(10), 0, offset) + 1}. {exc}") from exc
        self.checkpoint(1)
        return self

    def extended(self, raw):
        commands = [part.strip() for part in raw.split("*") if part.strip()]
        if commands and commands[0].startswith("AM"):
            self.macros[commands[0][2:]] = tuple(commands[1:])
            return
        for cmd in commands:
            match cmd[:2]:
                case "FS":
                    match = FORMAT.fullmatch(cmd)
                    if not match:
                        raise ValueError(f"Некорректный формат координат {cmd[:60]}.")
                    zeroes, mode, ix, fx, iy, fy = match.groups()
                    self.fmt = (zeroes, int(ix) + int(fx), int(iy) + int(fy), 10**int(fx), 10**int(fy))
                    self.incremental = mode == "I"
                case "MO" if cmd in ("MOMM", "MOIN"):
                    self.set_units("mm" if cmd == "MOMM" else "inch")
                case "AD":
                    self.define_aperture(cmd)
                case "LP" if cmd in ("LPD", "LPC"):
                    self.dark = cmd == "LPD"
                case "LM" if cmd[2:] in ("N", "X", "Y", "XY"):
                    self.mirror = cmd[2:]
                case "LR":
                    self.angle = numeric(cmd[2:])
                case "LS":
                    self.scale = numeric(cmd[2:])
                    if not 0 < self.scale <= 1000:
                        raise ValueError("Недопустимый масштаб апертуры LS.")
                case "AB":
                    self.block(cmd[2:])
                case "SR":
                    self.step_repeat(cmd)
                case "TF" | "TA" | "TO" | "TD":
                    self.attributes(cmd)
                case "IP" if cmd in ("IPPOS", "IPNEG"):
                    self.negative_image = cmd == "IPNEG"
                case "IN" | "LN" | "PF":
                    continue
                case _ if cmd in LEGACY_DEFAULTS:
                    continue
                case _:
                    raise ValueError(f"Неподдерживаемая команда Gerber {cmd[:60]}.")

    def set_units(self, units):
        if self.units and self.units != units:
            raise ValueError("Единицы Gerber изменились внутри файла.")
        self.units = units
        self.factor = 1 if units == "mm" else 25.4

    def attributes(self, cmd):
        name, values = attribute(cmd)
        target = cmd[:2]
        if target == "TD":
            if name:
                self.aperture_attributes.pop(name, None)
                self.object_attributes = tuple(row for row in self.object_attributes if row[0] != name)
            else:
                self.aperture_attributes.clear()
                self.object_attributes = ()
        elif target == "TO":
            self.object_attributes = tuple({**dict(self.object_attributes), name: values}.items())
        else:
            attrs = self.aperture_attributes if target == "TA" else self.file_attributes
            attrs[name] = values

    def define_aperture(self, cmd):
        match = DEFINITION.fullmatch(cmd)
        if not match or self.units is None:
            raise ValueError(f"Некорректное определение апертуры {cmd[:60]}.")
        number, template, raw = match.groups()
        code = f"D{int(number)}"
        values = tuple(numeric(value) for value in re.split("[xX]", raw)) if raw else ()
        if template in ("C", "R", "O", "P"):
            minimum, maximum = {"C": (1, 3), "R": (2, 4), "O": (2, 4), "P": (2, 5)}[template]
            dimensions = values[:2] if template in ("R", "O") else values[:1]
            if (not minimum <= len(values) <= maximum or any(value < 0 for value in dimensions)
                    or (template != "C" and any(value == 0 for value in dimensions))
                    or (template == "P" and (values[1] != int(values[1]) or not 3 <= values[1] <= 12))):
                raise ValueError(f"Недопустимые размеры апертуры {code}.")
        elif not self.macros.get(template):
            raise ValueError(f"Апертура {code} ссылается на неизвестный макрос {template[:60]}.")
        self.apertures[code] = Aperture(code, template, values, self.factor,
                                       tuple(self.aperture_attributes.items()), self.macros.get(template, ()))

    def block(self, command):
        if self.contours is not None:
            raise ValueError("Блок апертуры внутри области.")
        if command:
            if not SELECT.fullmatch(command) or len(self.blocks) >= 24:
                raise ValueError("Некорректный блок апертуры.")
            self.blocks.append((f"D{int(command[1:])}", []))
        elif self.blocks:
            code, artwork = self.blocks.pop()
            self.apertures[code] = tuple(artwork)
        else:
            raise ValueError("Закрытие блока без начала.")
        self.position = (0.0, 0.0)

    def step_repeat(self, cmd):
        if self.blocks or self.contours is not None:
            raise ValueError("SR внутри области или блока апертуры.")
        if self.repeat is not None:
            nx, ny, dx, dy, artwork = self.repeat
            self.repeat = None
            if len(self.features) + nx*ny*len(artwork) > MAX_OBJECTS:
                raise ValueError("SR создаёт слишком много объектов.")
            if artwork:
                for ix in range(nx):
                    self.checkpoint(None)
                    for iy in range(ny):
                        if iy % 64 == 0:
                            self.checkpoint(None)
                        transform = matrix((ix*dx, iy*dy))
                        self.features.extend(transform_feature(item, transform) for item in artwork)
            self.position = (0.0, 0.0)
        if cmd != "SR":
            match = REPEAT.fullmatch(cmd)
            if not match:
                raise ValueError("Некорректный шаг повторения SR.")
            x, y, dx, dy = match.groups()
            nx, ny = int(x), int(y)
            if not 1 <= nx*ny <= MAX_OBJECTS or min(nx, ny) < 1:
                raise ValueError("Недопустимое число повторений SR.")
            self.repeat = (nx, ny, numeric(dx)*self.factor, numeric(dy)*self.factor, [])

    def emit(self, *items):
        target = self.blocks[-1][1] if self.blocks else self.repeat[-1] if self.repeat else self.features
        if len(target) + len(items) > MAX_OBJECTS:
            raise ValueError("Слишком много объектов на слое.")
        target.extend(items)

    def coordinate(self, raw, axis):
        if self.fmt is None or self.units is None:
            raise ValueError("Задайте FS и единицы MO до координат.")
        zeroes, nx, ny, fx, fy = self.fmt
        if "." in raw:
            value = numeric(raw)
        else:
            digits = raw.lstrip("+-")
            size = (nx, ny)[axis]
            if len(digits) > size:
                raise ValueError(f"Координата {raw[:30]} не соответствует формату FS.")
            if zeroes == "T":
                digits = digits.ljust(size, "0")
            value = (-1 if raw.startswith("-") else 1) * int(digits) / (fx, fy)[axis]
        value *= self.factor
        if abs(value) > MAX_COORD_MM:
            raise ValueError("Координата Gerber вне диапазона.")
        return value

    def standard(self, cmd):
        if cmd.startswith("G04") or cmd.startswith("G4 "):
            text = cmd[3:].strip()
            if text.startswith("#@!"):
                attr = text[3:].strip()
                if attr[:2] in {"TF", "TA", "TO", "TD"}:
                    self.attributes(attr)
            return
        if cmd in ("M00", "M02", "M2"):
            self.finished = True
            return
        if cmd.startswith("G"):
            match = GCODE.match(cmd)
            if not match:
                raise ValueError(f"Некорректная команда {cmd[:60]}.")
            self.gcode(int(match[1]))
            cmd = cmd[match.end():]
        if not cmd:
            return
        match = SELECT.fullmatch(cmd)
        if match and int(match[1]) >= 10:
            self.aperture_code = f"D{int(match[1])}"
            return
        match = OPERATION.fullmatch(cmd)
        if not match:
            raise ValueError(f"Неизвестная операция {cmd[:60]}.")
        x, y, i, j, op = match.groups()
        if not (x or y or i or j) and op in ("1", "2"):
            self.operation = int(op)
            return
        self.plot(x, y, i, j, int(op) if op else self.operation)

    def gcode(self, code):
        if code in (1, 2, 3):
            self.mode = code
        elif code in (74, 75):
            self.quadrant = code
        elif code == 36:
            if self.contours is not None:
                raise ValueError("Вложенная область G36.")
            self.contours = []
        elif code == 37:
            self.close_region()
        elif code in (70, 71):
            self.set_units("inch" if code == 70 else "mm")
        elif code in (90, 91):
            self.incremental = code == 91
        elif code not in (54, 55):
            raise ValueError(f"Неподдерживаемая команда G{code:02d}.")

    def close_region(self):
        if self.contours is None:
            raise ValueError("G37 без начала области G36.")
        for contour in self.contours:
            if len(contour) < 3:
                continue
            if contour[0] != contour[-1]:
                self.warnings["open_region"] = "Незамкнутый контур области был замкнут при показе."
            polygons = contour_rings(contour)
            if polygons:
                self.emit(feature("region", (), 0, self.dark, self.aperture_code or "", polygons,
                                  self.object_attributes))
            else:
                self.warnings["zero_region"] = "Область нулевой площади пропущена."
        self.contours = self.contour = None

    def plot(self, x, y, i, j, op):
        old = self.position
        end = tuple((self.coordinate(raw, axis) + (old[axis] if self.incremental else 0))
                    if raw is not None else old[axis] for axis, raw in enumerate((x, y)))
        self.position, self.operation = end, op
        if op == 2:
            if self.contours is not None:
                self.contour = [end]
                self.contours.append(self.contour)
            return
        if self.contours is not None and op == 3:
            raise ValueError("Вспышка апертуры внутри области.")
        kind, path = ("flash", (end,)) if op == 3 else ("draw", (old, end))
        if op == 1 and self.mode in (2, 3):
            kind, path = "arc", self.arc(old, end, i, j)
        if self.contours is not None:
            if self.contour is None:
                self.contour = [old]
                self.contours.append(self.contour)
            self.contour.extend(point for index, point in enumerate(path[1:]) if point != path[index])
            return
        self.aperture_graphic(kind, path, end)

    def arc(self, old, end, i, j):
        dx = self.coordinate(i, 0) if i else 0
        dy = self.coordinate(j, 1) if j else 0
        cw = self.mode == 2
        center = old[0] + dx, old[1] + dy
        if self.quadrant == 74:
            candidates = [(old[0] + sx*abs(dx), old[1] + sy*abs(dy)) for sx in (-1, 1) for sy in (-1, 1)]
            candidates = [c for c in candidates if abs(arc_sweep(old, end, c, cw)[1]) <= pi/2 + 0.005]
            if not candidates:
                raise ValueError("Не удалось определить центр одноквадрантной дуги.")
            center = min(candidates, key=lambda c: abs(dist(old, c) - dist(end, c)))
        radius, end_radius = dist(old, center), dist(end, center)
        if abs(radius - end_radius) > max(0.002, max(radius, end_radius)*.001):
            self.warnings["arc_deviation"] = "У дуг различаются начальный и конечный радиусы."
        return arc_points(old, end, center, cw)

    def aperture_graphic(self, kind, path, end):
        aperture = self.apertures.get(self.aperture_code)
        if aperture is None:
            raise ValueError(f"Не определена выбранная апертура {self.aperture_code or 'D-код' }.")
        if isinstance(aperture, tuple):
            if kind != "flash":
                raise ValueError("Блок апертуры применим только ко вспышкам.")
            transform = matrix(end, self.scale, self.mirror, self.angle)
            self.emit(*(transform_feature(item, transform, not self.dark) for item in aperture))
            return
        attrs = (*aperture.attributes, *self.object_attributes)
        width, polygons = 0, ()
        if aperture.solid_circle:
            width = aperture.diameter * self.scale
            if width == 0 and kind == "flash":
                return
        else:
            if kind == "flash":
                polygons = transform_rings(stamp(aperture, self.scale, self.mirror, self.angle), matrix(end))
            else:
                polygons = draw_aperture(aperture, path, self.scale, self.mirror, self.angle)
            if not polygons:
                return
        self.emit(feature(kind, path, width, self.dark, aperture.code, polygons, attrs))

    def tools(self):
        return {code: {"template": ap.template, "parameters": ap.parameters, "units": self.units,
                       "attributes": dict(ap.attributes)} if isinstance(ap, Aperture) else
                {"template": "AB", "objects": len(ap)} for code, ap in self.apertures.items()}
