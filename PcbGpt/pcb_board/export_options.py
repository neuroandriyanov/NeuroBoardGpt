from LibGpt.pcb_library.geometry import LibraryError
from SchemGpt.pcb_schematic.model import choice, mapping


def defaults():
    return {"units":"mm", "origin":"board", "offset_x_mm":10, "offset_y_mm":10,
            "outline_width_mm":.14, "g54":False, "drill_map":"none", "layers":{}}


def object_defaults(layer):
    if layer in ("mask_top","mask_bottom"):
        return {"pad":True, "hole":True}
    if layer in ("paste_top","paste_bottom"):
        return {"pad":True}
    if layer in ("silk_top","silk_bottom"):
        return {"silk":True, "text":True}
    if layer in ("outline","drill_pth","drill_npth","drill_all"):
        return {}
    return {"track":True, "pad":True, "via":True, "zone":True, "holes":False}


def layer_options(settings, layer):
    default = {"mirror":False, "mirror_text":layer.endswith("_bottom"), "objects":object_defaults(layer)}
    values = settings["layers"].get(layer,{})
    return {**default, **values, "objects":default["objects"] | values.get("objects",{})}


def checked_options(value, layers):
    from .model import boolean, metric

    value = mapping(value,"Настройки экспорта")
    common = defaults()
    if value.keys() - common.keys():
        raise LibraryError("Неизвестный параметр экспорта.")
    common.update(value)
    common["units"] = choice(common["units"],("mm","inch"),"Единицы экспорта")
    common["origin"] = choice(common["origin"],("board","project"),"Начало координат")
    common["drill_map"] = choice(common["drill_map"],("none","all","pth","npth"),"Карта сверловки")
    common["g54"] = boolean(common["g54"],"G54")
    for key in ("offset_x_mm","offset_y_mm"):
        common[key] = metric(common[key],"Смещение начала координат",-2000,2000)
    common["outline_width_mm"] = metric(common["outline_width_mm"],"Толщина контура",.01,5)
    layer_data = {}
    for layer, raw in mapping(common["layers"],"Слои экспорта").items():
        if layer not in layers:
            raise LibraryError(f"Неизвестный слой экспорта {layer}.")
        options = mapping(raw,"Настройки слоя")
        if options.keys() - {"mirror","mirror_text","objects"}:
            raise LibraryError("Допустимые настройки слоя: mirror, mirror_text, objects.")
        clean = {key:boolean(options[key],key) for key in ("mirror","mirror_text") if key in options}
        accepted = object_defaults(layer)
        objects = mapping(options.get("objects",{}),"Объекты слоя")
        if objects.keys() - accepted.keys():
            raise LibraryError(f"Неподходящий тип объекта для слоя {layer}.")
        if objects:
            clean["objects"] = {name:boolean(enabled,name) for name,enabled in objects.items()}
        if clean:
            layer_data[layer] = clean
    common["layers"] = layer_data
    return common


def tenting(value):
    from .model import boolean

    if isinstance(value,dict):
        if set(value) != {"top","bottom"}:
            raise LibraryError("Для маски перехода укажите top и bottom.")
        return {side:boolean(value[side],"Маска перехода") for side in ("top","bottom")}
    return boolean(value,"Маска перехода")
