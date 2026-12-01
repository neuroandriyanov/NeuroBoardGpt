from collections import Counter, defaultdict
from dataclasses import dataclass, field

from LibGpt.pcb_library.geometry import MOUNT_TYPES, drill_axis, mount_type_for_kinds, rectangle

from .model import choice
from .report_workbook import Workbook


REPORTS = {
    "soldering": ("Ведомость пайки", "пайка", ".soldering.xlsx"),
    "order": ("Список для заказа", "заказ", ".order.xlsx"),
}
IC_CATEGORIES = {"analog", "controllers", "drive", "interfaces", "logic", "power", "rf", "sensors", "timing"}
MODULE_TYPES = {"ac_dc", "power_sources", "wireless", "oscillators", "rf_passives"}
GENERIC_MANUFACTURERS = {"универсальный", "generic"}


def reference_key(ref):
    prefix = ref.rstrip("0123456789")
    return prefix, int(ref[len(prefix):])


def mount_type(footprint):
    return footprint.get("mount_type") or mount_type_for_kinds(pad["kind"] for pad in footprint["pads"])


def footprint_size(footprint):
    points = [
        xy for pad in footprint["pads"]
        for xy in rectangle(pad["x"], pad["y"], pad["width"], pad["height"], pad.get("angle_deg", 0))
    ]
    for hole in footprint.get("holes", ()):
        diameter = hole["drill"]
        for x, y in drill_axis(hole):
            points.extend(((x - diameter / 2, y - diameter / 2), (x + diameter / 2, y + diameter / 2)))
    points.extend(xy for stroke in footprint.get("silkscreen", ()) for xy in stroke["points"])
    xs, ys = zip(*points)
    width, height = max(xs) - min(xs), max(ys) - min(ys)
    return round(max(width, height), 3), round(width * height, 3)


@dataclass
class PartGroup:
    mpn: str
    manufacturer: str
    value: str
    package: str
    mount: str
    references: list[str] = field(default_factory=list)
    priority: tuple = ()


def part_groups(doc):
    groups = {}
    sizes = {}
    for ref, part in doc.components.items():
        card = doc.cards[ref]
        design, footprint = card["design"], card["footprint"]
        package = footprint["name"].removesuffix(" · ручная пайка")
        mpn, manufacturer = design["mpn"], design["manufacturer"]
        value, mount = part["value"], mount_type(footprint)
        key = tuple(field.casefold() for field in (mpn, manufacturer, package, mount))
        if manufacturer.casefold() in GENERIC_MANUFACTURERS:
            key += (value.casefold(),)
        group = groups.get(key)
        if group is None:
            group = groups[key] = PartGroup(mpn, manufacturer, value, package, mount)
        elif group.value.casefold() != value.casefold():
            group.value = group.mpn
        group.references.append(ref)
        lead_count = len({p["number"] for p in footprint["pads"]})
        is_ic = lead_count >= 8 and design["category"] in IC_CATEGORIES and design.get("component_type") not in MODULE_TYPES
        priority = (0, -lead_count) if is_ic else (1, 0)
        card_key = card["id"], card["revision"]
        if card_key not in sizes:
            sizes[card_key] = footprint_size(footprint)
        size = sizes[card_key]
        if not group.priority or (*priority, *size) < group.priority:
            group.priority = (*priority, *size)
    for group in groups.values():
        group.references.sort(key=reference_key)
    return sorted(groups.values(), key=lambda group: (group.priority, reference_key(group.references[0])))


def statistics(doc):
    sheet_order = {sheet: index for index, sheet in enumerate(doc.sheets)}
    units = Counter(place["sheet"] for _, _, place, _, _ in doc.units)
    homes = Counter(
        min((place["sheet"] for place in part["units"].values()), key=sheet_order.__getitem__)
        for part in doc.components.values()
    )
    local_nets = defaultdict(set)
    for net in doc.nets:
        for item in (*net["design"]["wires"], *net["design"]["ports"]):
            local_nets[item["sheet"]].add(net["name"])
    mounts = Counter(mount_type(doc.cards[ref]["footprint"]) for ref in doc.components)
    return {
        "components": len(doc.components),
        "symbol_units": len(doc.units),
        "nets": len(doc.nets),
        "part_groups": len(part_groups(doc)),
        "by_mount": {mount: mounts[mount] for mount in MOUNT_TYPES},
        "nets_by_class": dict(sorted(Counter(net["class"] for net in doc.nets).items())),
        "sheets": [
            {"id": sheet, "title": info["title"], "components": homes[sheet],
             "symbol_units": units[sheet], "nets": len(local_nets[sheet])}
            for sheet, info in doc.sheets.items()
        ],
    }


def reference_lines(references, width=39):
    line = []
    length = 0
    for ref in references:
        if line and length + len(ref) + 2 > width:
            yield line
            line, length = [], 0
        length += len(ref) + (2 if line else 0)
        line.append(ref)
    if line:
        yield line


def soldering_workbook(groups):
    book = Workbook("Пайка", (
        ("Пакет", 8), ("Позиции", 42), ("Номинал", 23), ("Артикул", 24), ("Корпус", 28),
        ("Монтаж", 12), ("Кол-во", 9), ("Запаяно", 10),
    ))
    for bag, group in enumerate(groups, 1):
        lines = list(reference_lines(group.references))
        for offset in range(0, len(lines), 8):
            batch = lines[offset:offset+8]
            book.add_row(
                (bag, "\n".join(", ".join(line) for line in batch),
                 group.value, group.mpn, group.package, MOUNT_TYPES[group.mount], sum(map(len, batch)), ""),
            )
    return book


def order_workbook(groups):
    book = Workbook("Заказ", (
        ("Пакет", 8), ("Артикул", 26), ("Производитель", 23), ("Номинал", 23), ("Корпус", 27),
        ("Монтаж", 12), ("Кол-во", 9), ("Цена за шт.", 13), ("Сумма", 14),
    ))
    for bag, group in enumerate(groups, 1):
        row = bag + 3
        book.add_row(
            (bag, group.mpn, group.manufacturer, group.value, group.package,
             MOUNT_TYPES[group.mount], len(group.references), 0, 0),
            prices=(8, 9), inputs=(8,), formulas={9: f"G{row}*H{row}"},
        )
    last_row = len(groups) + 3
    totals = {7: f"SUM(G4:G{last_row})", 9: f"SUM(I4:I{last_row})"} if groups else {}
    book.add_row(("Итого", "", "", "", "", "", sum(len(group.references) for group in groups), "", 0),
                 prices=(9,), formulas=totals, total=True)
    return book


def build_report(summary, doc, kind):
    title, _, suffix = REPORTS[choice(kind, REPORTS, "Вид отчёта")]
    groups = part_groups(doc)
    book = soldering_workbook(groups) if kind == "soldering" else order_workbook(groups)
    caption = f"{summary['title']}  ·  ревизия {summary['revision']}"
    return book.to_bytes(title, caption), suffix, len(groups)
