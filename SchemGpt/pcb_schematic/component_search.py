from .reports import reference_key


COMPONENT_QUERY_LIMIT = 150


def component_matches(design, cards, query):
    if not query:
        return []
    term = query.casefold()
    words = term.split()
    ranks = [[] for _ in range(4)]
    for part in design["components"]:
        ref = part["ref"]
        reference = ref.casefold()
        card = cards[ref]["design"]
        value, mpn = part["value"], card["mpn"]
        fields = " ".join((ref, value, mpn, card.get("display_name", ""))).casefold()
        sectional = len(card["symbol"].get("units", ())) > 1
        for unit, placement in part["units"].items():
            designation = f"{reference}.{unit.casefold()}"
            if term == designation:
                rank = 0
            elif term == reference:
                rank = 1
            elif designation.startswith(term):
                rank = 2
            elif all(word in fields for word in words):
                rank = 3
            else:
                continue
            ranks[rank].append({
                "ref": ref, "unit": unit, "sheet": placement["sheet"],
                "at": [placement["x"], placement["y"]], "value": value, "mpn": mpn,
                "designation": f"{ref}.{unit}" if sectional or term == designation else ref,
            })
    return sorted(next((hits for hits in ranks if hits), []),
                  key=lambda hit: (reference_key(hit["ref"]), hit["unit"]))
