from collections import Counter, defaultdict

from LibGpt.pcb_library.geometry import MOUNT_TYPES, mount_type_for_kinds
from SchemGpt.pcb_schematic.model import choice

from .checks import drill_data
from .model import boolean


DRILL_KINDS = {"pad": "tht", "via": "vias", "hole": "nonplated"}
DRILL_SORT_COLUMNS = ("diameter_mm", "total", *DRILL_KINDS.values(), "slots")
DRILL_SORT = {"sort_by": "diameter_mm", "descending": False}


def drill_sort_changes(sort_by, descending):
    changes = {}
    if sort_by is not None:
        changes["sort_by"] = choice(sort_by, DRILL_SORT_COLUMNS, "Столбец сверловки")
    if descending is not None:
        changes["descending"] = boolean(descending, "Сортировка по убыванию")
    return changes


def sort_drills(rows, sort_by, descending):
    direction = -1 if descending else 1
    return sorted(rows, key=lambda row: (direction * row[sort_by], row["diameter_mm"]))


def board_statistics(board):
    mount_counts = Counter()
    for ref in board.components:
        footprint = board.cards[ref]["footprint"]
        mount = footprint.get("mount_type")
        if mount is None:
            mount = mount_type_for_kinds(pad["kind"] for pad in footprint["pads"])
        mount_counts[mount] += 1
    placed = len(board.design["placements"])
    pad_counts = Counter(pad["kind"] for pad in board.pads.values())

    sizes = defaultdict(Counter)
    for key, _, _, axis, diameter, _ in drill_data(board):
        group = sizes[round(diameter,6)]
        group[DRILL_KINDS[key[0]]] += 1
        if axis[0] != axis[1]:
            group["slots"] += 1

    by_diameter = []
    totals = Counter()
    for diameter, group in sorted(sizes.items()):
        totals.update(group)
        row = {field:group[field] for field in DRILL_KINDS.values()}
        by_diameter.append({"diameter_mm":diameter,"total":sum(row.values()),**row,"slots":group["slots"]})

    drilled = sum(totals[field] for field in DRILL_KINDS.values())
    return {
        "units": "mm",
        "components": {"total":len(board.components),"placed":placed,"unplaced":len(board.components)-placed,
                       **{mount:mount_counts[mount] for mount in MOUNT_TYPES}},
        "solder_pads": {"total":len(board.pads),"smd":pad_counts["smd"],"tht":pad_counts["tht"]},
        "nets": len(board.nets),
        "vias": len(board.design["vias"]),
        "drills": {"total":drilled,"round":drilled-totals["slots"],"slots":totals["slots"],
                   "plated":totals["tht"]+totals["vias"],"nonplated":totals["nonplated"],
                   "diameter_count":len(by_diameter),"by_diameter":by_diameter},
    }
