import json
from pathlib import Path


TAXONOMY = json.loads(Path(__file__).with_name("taxonomy.json").read_text(encoding="utf-8"))
CATEGORIES = {key: group["label"] for key, group in TAXONOMY.items()}
TYPE_LABELS = {key: {type_id: label for type_id, (label, _) in group["types"].items()}
               for key, group in TAXONOMY.items()}
TYPE_CATEGORIES = {type_id: key for key, types in TYPE_LABELS.items() for type_id in types}

TYPE_REFERENCE_PREFIXES = {
    "resistors": "R", "capacitors": "C", "inductors": "L", "transformers": "T",
    "diodes": "D", "bjts": "Q", "fets": "Q", "thyristors": "Q", "leds": "D",
    "fuses": "F", "relays": "K", "switches": "S", "crystals": "Y",
    "board_connectors": "X", "standard_connectors": "X", "terminal_blocks": "X",
    "test_points": "TP", "servo_control_connectors": "X",
}
CATEGORY_REFERENCE_PREFIXES = {"analog": "DA", "logic": "DD", "controllers": "DD"}


def reference_prefix(category, component_type):
    return TYPE_REFERENCE_PREFIXES.get(component_type, CATEGORY_REFERENCE_PREFIXES.get(category, "U"))


def component_title(entry):
    return entry.get("display_name") or entry["mpn"]


def normalize(text):
    return text.casefold().replace("ё", "е")


def matches(texts, tokens):
    searchable = normalize(" ".join(texts))
    return all(token in searchable for token in tokens)


def category_terms(category, component_type=None):
    group = TAXONOMY[category]
    terms = [category, group["label"], group.get("aliases", "")]
    if component_type is not None:
        terms.extend((component_type, *group["types"][component_type]))
    return terms


def matches_component(entry, tokens):
    texts = [entry["mpn"], component_title(entry), entry["manufacturer"], entry["description"], entry["footprint_name"],
             *entry["tags"], *category_terms(entry["category"], entry["component_type"])]
    return matches(texts, tokens)
