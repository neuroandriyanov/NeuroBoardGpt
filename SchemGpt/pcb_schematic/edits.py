from LibGpt.pcb_library.geometry import LibraryError

from .model import MAX_COMPONENTS, MAX_NETS, choice, items, mapping, text


def local_rows(rows, sheet, field, limit):
    result = []
    for row in items(rows, field, limit):
        row = mapping(row, field)
        if row.get("sheet", sheet) != sheet:
            raise LibraryError(f"{field}: укажите лист {sheet}.")
        result.append({**row, "sheet": sheet})
    return result


def edit_sheet(design, sheet, changes):
    if not any(row["id"] == sheet for row in design["sheets"]):
        raise LibraryError(f"Лист {sheet} не найден.")
    changes = mapping(changes, "Изменения")
    if not changes or changes.keys() - {"components", "nets", "notes"}:
        raise LibraryError("Изменения: укажите components, nets или notes.")

    components = {row["ref"]: row for row in design["components"]}
    touched = set()
    for delta in items(changes.get("components", []), "Компоненты", MAX_COMPONENTS):
        delta = mapping(delta, "Компонент")
        ref = text(delta.get("ref"), "Поз. обозначение", 24).upper()
        if ref in touched or delta.keys() - {"ref", "card_id", "card_revision", "value", "units"}:
            raise LibraryError(f"{ref}: повтор или неизвестное поле компонента.")
        touched.add(ref)
        previous = components.get(ref, {})
        updated = {**previous, **delta, "ref": ref}
        if updated.get("card_id") != previous.get("card_id") and "card_revision" not in delta:
            updated.pop("card_revision", None)
        units = previous.get("units", {}).copy()
        for unit, placement in mapping(delta.get("units", {}), "Секции").items():
            placement = mapping(placement, "Размещение")
            if placement.keys() - {"x", "y", "rotation", "mirror", "sheet"} or placement.get("sheet", sheet) != sheet:
                raise LibraryError(f"{ref}.{unit}: укажите размещение на листе {sheet}.")
            units[unit] = {**units.get(unit, {}), **placement, "sheet": sheet}
        if previous and not any(unit["sheet"] == sheet for unit in units.values()):
            raise LibraryError(f"{ref}: разместите секцию на листе {sheet}.")
        components[ref] = {**updated, "units": units}

    nets = {row["name"].casefold(): row for row in design["nets"]}
    edited_nets = set()
    for delta in items(changes.get("nets", []), "Цепи", MAX_NETS):
        delta = mapping(delta, "Цепь")
        name = text(delta.get("name"), "Имя цепи", 48)
        key = name.casefold()
        if key in edited_nets or delta.keys() - {"name", "class", "mode", "wires", "ports"}:
            raise LibraryError(f"{name}: повтор или неизвестное поле цепи.")
        edited_nets.add(key)
        mode = choice(delta.get("mode", "replace"), ("append", "replace"), "Изменение цепи")
        updated = nets.get(key, {"name": name, "class": "signal", "wires": [], "ports": []}).copy()
        if "class" in delta:
            updated["class"] = delta["class"]
        for field, limit in (("wires", 3000), ("ports", 2000)):
            if field in delta:
                retained = updated[field] if mode == "append" else [row for row in updated[field] if row["sheet"] != sheet]
                updated[field] = retained + local_rows(delta[field], sheet, field, limit)
        if updated["wires"] or updated["ports"]:
            nets[key] = updated
        else:
            nets.pop(key, None)

    notes = design["notes"]
    if "notes" in changes:
        notes = [row for row in notes if row["sheet"] != sheet] + local_rows(changes["notes"], sheet, "Пометки", 300)
    return {**design, "components": list(components.values()), "nets": list(nets.values()), "notes": notes}, touched


def sheet_view(doc, sheet):
    if sheet not in doc.sheets:
        raise LibraryError(f"Лист {sheet} не найден.")
    components = []
    next_ref = {}
    for ref, component in doc.components.items():
        prefix = ref.rstrip("0123456789")
        next_ref[prefix] = max(next_ref.get(prefix, 1), int(ref[len(prefix):]) + 1)
        if any(unit["sheet"] == sheet for unit in component["units"].values()):
            components.append(component)
    nets = []
    for net in doc.design["nets"]:
        wires = [row for row in net["wires"] if row["sheet"] == sheet]
        ports = [row for row in net["ports"] if row["sheet"] == sheet]
        if wires or ports:
            nets.append({**net, "wires": wires, "ports": ports})
    return {"sheet": doc.sheets[sheet], "components": components, "nets": nets,
            "notes": [row for row in doc.notes if row["sheet"] == sheet],
            "no_connect": [row for row in doc.no_connect.values()
                           if doc.pins[doc.pin_key(row)]["sheet"] == sheet],
            "pins": doc.pin_positions(sheet), "layout": doc.layout()[sheet], "next_ref": next_ref}
