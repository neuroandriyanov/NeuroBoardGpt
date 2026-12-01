from collections import Counter, defaultdict

from LibGpt.pcb_library.geometry import drill_axis


def net_signature(net):
    return net["class"], frozenset(map(tuple, net["pads"]))


def schematic_diff(previous, target):
    old_parts, new_parts = previous.components, target.components
    old_nets = {name: net_signature(net) for name, net in previous.nets.items()}
    new_nets = {name: net_signature(net) for name, net in target.nets.items()}
    changed, refreshed = {}, []
    old_connections, new_connections = defaultdict(dict), defaultdict(dict)
    for board, connections in ((previous, old_connections), (target, new_connections)):
        for (ref, pin), name in board.pad_nets.items():
            connections[ref][pin] = name
    for ref in sorted(old_parts.keys() & new_parts.keys()):
        before, after = old_parts[ref], new_parts[ref]
        reasons = []
        if before["library_id"] != after["library_id"]:
            reasons.append("library_card")
        if previous.cards[ref]["footprint"] != target.cards[ref]["footprint"]:
            reasons.append("footprint")
        if before["value"] != after["value"]:
            reasons.append("value")
        if old_connections[ref] != new_connections[ref]:
            reasons.append("pin_nets")
        if reasons:
            changed[ref] = reasons
        elif before["library_revision"] != after["library_revision"]:
            refreshed.append(ref)
    changed_nets = {}
    for name in sorted(old_nets.keys() & new_nets.keys()):
        before_class, before_pads = old_nets[name]
        after_class, after_pads = new_nets[name]
        if (before_class, before_pads) != (after_class, after_pads):
            changed_nets[name] = {
                "class_changed": before_class != after_class,
                "added_pads": sorted(after_pads - before_pads),
                "removed_pads": sorted(before_pads - after_pads),
            }
    return {
        "added_components": sorted(new_parts.keys() - old_parts.keys()),
        "removed_components": sorted(old_parts.keys() - new_parts.keys()),
        "changed_components": changed,
        "refreshed_components": refreshed,
        "added_nets": sorted(new_nets.keys() - old_nets.keys()),
        "removed_nets": sorted(old_nets.keys() - new_nets.keys()),
        "changed_nets": changed_nets,
    }


def without_round_drill_sizes(footprint):
    pads = []
    for pad in footprint["pads"]:
        if pad["kind"] == "tht" and pad.get("drill_length",pad["drill"]) == pad["drill"]:
            pad = {key:value for key,value in pad.items() if key not in ("drill","drill_length")}
        pads.append(pad)
    return {**footprint, "pads":pads}


def compatible_mount_plating(previous, target, ref):
    before = previous.cards[ref]["footprint"]
    after = target.cards[ref]["footprint"]
    numbers = {pad["number"] for pad in before["pads"]}
    retained = [pad for pad in after["pads"] if pad["number"] in numbers]
    added = [pad for pad in after["pads"] if pad["number"] not in numbers]
    if not added or before != {**after, "holes":before["holes"], "pads":retained}:
        return False
    if any(pad["kind"] != "tht" or pad["shape"] != "circle" or
           (ref,pad["number"]) in target.pad_nets for pad in added):
        return False
    old_drills = Counter((drill_axis(hole),hole["drill"]) for hole in before["holes"])
    new_drills = Counter((drill_axis(hole),hole["drill"]) for hole in (*after["holes"],*added))
    return old_drills == new_drills


def rebuild_design(previous, target, reset_routes):
    diff = schematic_diff(previous, target)
    design = {**previous.design, **{key: target.design[key] for key in ("source", "components", "nets")}}
    changed = set(diff["changed_components"])
    plated_mounts = []
    for ref, reasons in diff["changed_components"].items():
        if reasons != ["footprint"]:
            continue
        if without_round_drill_sizes(previous.cards[ref]["footprint"]) == without_round_drill_sizes(
                target.cards[ref]["footprint"]):
            changed.remove(ref)
        elif compatible_mount_plating(previous, target, ref):
            changed.remove(ref)
            plated_mounts.append(ref)
    parked = changed | set(diff["added_components"])
    removed = set(diff["removed_components"])
    obsolete_refs = changed | removed
    design["placements"] = {ref: pos for ref, pos in design["placements"].items() if ref not in obsolete_refs}
    def text_position(ref, row):
        return {key:value for key,value in row.items() if key != "at"} if ref in changed else row

    obsolete_labels = removed | {ref for ref in changed
                                 if any(reason in diff["changed_components"][ref]
                                        for reason in ("footprint","library_card"))}
    design["silk_references"] = {ref: text_position(ref,row) for ref,row in design["silk_references"].items()
                                 if ref not in removed}
    design["silk_labels"] = {key: text_position(ref,row) for key,row in design["silk_labels"].items()
                              if (ref := key.partition(":")[0]) not in obsolete_labels}
    reroute = set(diff["removed_nets"])
    reroute.update(name for name, row in diff["changed_nets"].items() if row["class_changed"] or row["removed_pads"])
    reroute.update(name for (ref, _), name in previous.pad_nets.items() if ref in changed)
    removed_copper = {}
    for kind in ("tracks", "vias", "zones"):
        obsolete = [key for key, row in design[kind].items() if reset_routes or row["net"] in reroute]
        removed_copper[kind] = sorted(obsolete)
        obsolete = set(obsolete)
        design[kind] = {key: row for key, row in design[kind].items() if key not in obsolete}
    return design, {**diff, "staged_components": sorted(parked), "plated_mounts":plated_mounts,
                    "kept_placements": len(design["placements"]), "reroute_nets": sorted(reroute & target.nets.keys()),
                    "removed_copper": removed_copper}
