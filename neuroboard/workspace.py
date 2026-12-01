import json
from math import isfinite


VIEWPORT = {"zoom": 1.0, "pan": [0, 0]}
PAIR = {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}}
VIEWPORT_FIELDS = {
    "zoom": {"type": "number", "minimum": 0.55, "maximum": 14},
    "pan": {**PAIR, "description": "Сдвиг [X, Y] от центра поля в пикселях окна."},
}
CATALOGUE = {"card_id": None, "query": ""}
CATALOGUE_FIELDS = {"card_id": {"type": ["string", "null"]}, "query": {"type": "string", "maxLength": 1000}}


def initialize(db):
    db.execute("CREATE TABLE IF NOT EXISTS workspace_state (scope TEXT PRIMARY KEY, value TEXT NOT NULL)")


def read_state(db, scope):
    row = db.execute("SELECT value FROM workspace_state WHERE scope=?", (scope,)).fetchone()
    return json.loads(row[0]) if row is not None else {}


def update_state(db, scope, changes):
    previous = read_state(db, scope)
    current = {**previous, **changes}
    if current != previous:
        db.execute("INSERT INTO workspace_state VALUES (?, ?) "
                   "ON CONFLICT(scope) DO UPDATE SET value=excluded.value",
                   (scope, json.dumps(current, ensure_ascii=False, allow_nan=False)))
    return current


def viewport_changes(changes, *, min_zoom=0.55, max_zoom=14):
    if "zoom" in changes:
        zoom = changes["zoom"]
        if type(zoom) not in (int, float) or not min_zoom <= zoom <= max_zoom:
            raise ValueError(f"Масштаб должен быть от {min_zoom} до {max_zoom}.")
    if "pan" in changes:
        check_pair(changes["pan"], "Сдвиг поля", limit=1_000_000)
    return changes


def check_pair(values, name, *, limit):
    if not isinstance(values, (list, tuple)) or len(values) != 2 or any(
        type(value) not in (int, float) or not -limit <= value <= limit or not isfinite(value) for value in values
    ):
        raise ValueError(f"{name} задаётся парой конечных чисел.")


def catalogue_changes(library, changes):
    if "query" in changes and (not isinstance(changes["query"], str) or len(changes["query"]) > 1000):
        raise ValueError("Поисковый запрос должен быть строкой до 1000 символов.")
    card_id = changes.get("card_id")
    if card_id is not None:
        if not isinstance(card_id, str) or library.get_component(card_id)["archived"]:
            raise ValueError("Укажите активную карточку библиотеки.")


def view_scope(project_id, sheet):
    return f"view/{project_id}/{sheet}"
