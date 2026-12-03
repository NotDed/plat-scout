"""Elemental damage on weapons: which mods add which element, and what a slot
order makes. Standard library only.

Warframe combines elements in mod slot order (slots 1-8, reading order), then
with the weapon's own (innate) elements: each new primary element pairs with
the first one still unpaired; an element already in the mix just adds to it.
Mods that add a combined element (Radiated Reload: Radiation) stay separate.
"""

import re

PRIMARY = {"FIRE": "Heat", "FREEZE": "Cold", "ELECTRICITY": "Electricity", "POISON": "Toxin"}
COMBINED = {"RADIATION": "Radiation", "MAGNETIC": "Magnetic", "EXPLOSION": "Blast",
            "VIRAL": "Viral", "CORROSIVE": "Corrosive", "GAS": "Gas"}
PAIRS = {frozenset({"Heat", "Cold"}): "Blast", frozenset({"Electricity", "Toxin"}): "Corrosive",
         frozenset({"Heat", "Toxin"}): "Gas", frozenset({"Cold", "Electricity"}): "Magnetic",
         frozenset({"Heat", "Electricity"}): "Radiation", frozenset({"Cold", "Toxin"}): "Viral"}
# a plain "+60% <DT_POISON_COLOR>Toxin" line; conditional effects ("On Kill: ...") don't count
STAT = re.compile(r"^\+\d+(?:\.\d+)?% <DT_([A-Z]+)_COLOR>\w+$")
INNATE = {"heat": "Heat", "cold": "Cold", "electricity": "Electricity", "toxin": "Toxin",
          "blast": "Blast", "radiation": "Radiation", "gas": "Gas", "magnetic": "Magnetic",
          "viral": "Viral", "corrosive": "Corrosive"}


def mod_elements(mod):
    """Elements a mod adds, in the order its stats list them (usually one)."""
    out = []
    for line in ((mod or {}).get("levelStats") or [{}])[-1].get("stats") or []:
        m = STAT.match(line.strip())
        if m and (m[1] in PRIMARY or m[1] in COMBINED):
            out.append(PRIMARY.get(m[1]) or COMBINED[m[1]])
    return out


def innate(item):
    """The weapon's own elements (Ignis Wraith: Heat; Kuva Bramma: Blast)."""
    dmg = (item or {}).get("damage") or {}
    if not isinstance(dmg, dict):
        return []
    return [name for key, name in INNATE.items() if (dmg.get(key) or 0) > 0]


def combine(sequence, innate_elements=()):
    """sequence: [(element, source)] in slot order. Returns [{"type", "from"}]:
    the damage types the weapon ends up with, in the game's order."""
    out = []  # {"type", "from", "parts"}; parts = primaries inside it
    def add(element, source):
        for e in out:  # already in the mix (alone or inside a combination): it adds to it
            if element == e["type"] or element in e["parts"]:
                e["from"].append(source)
                return
        if element in PRIMARY.values():
            for e in out:
                if len(e["parts"]) == 1 and e["type"] in PRIMARY.values():
                    combo = PAIRS[frozenset({e["type"], element})]
                    e.update(type=combo, parts={e["type"], element})
                    e["from"].append(source)
                    same = [x for x in out if x is not e and x["type"] == combo]
                    for x in same:  # e.g. a Radiation mod already there: one Radiation
                        x["from"] += e["from"]
                        x["parts"] |= e["parts"]
                        out.remove(e)
                        break
                    return
            out.append({"type": element, "from": [source], "parts": {element}})
        else:
            out.append({"type": element, "from": [source], "parts": set()})
    for element, source in sequence:
        add(element, source)
    for element in innate_elements:
        add(element, "innate")
    return [{"type": e["type"], "from": e["from"]} for e in out]


def label(result):
    return " + ".join(e["type"] for e in result) or "none"
