"""Build validator: capacity, polarity, slots, conflicts. Uses the cached WFCD
game data (data/cache/), no inventory needed.

  python3 tests/build_rules.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from buildagent import rules  # noqa: E402

# rank 30 Saryn Prime with a reactor, no forma
SARYN = {"name": "Saryn Prime", "rank": 30, "reactor": True, "exilus": True, "arcaneSlot": True,
         "forma": 0, "shards": [], "polarities": {0: "madurai", 1: "madurai", "aura": "madurai"}}


def check(build, owned=SARYN, mods=None):
    return rules.validate({"item": "Saryn Prime", **build}, owned, mods or {})


# polarity math
assert rules.drain({"baseDrain": 6, "polarity": "madurai"}, 5, "madurai") == 6     # 11 -> ceil(5.5)
assert rules.drain({"baseDrain": 6, "polarity": "madurai"}, 5, "naramon") == 14    # 11 * 1.25 = 13.75
assert rules.drain({"baseDrain": 6, "polarity": "madurai"}, 5, None) == 11
assert rules.drain({"baseDrain": 6, "polarity": "madurai"}, 5, "any") == 6
assert rules.bonus({"baseDrain": -4, "polarity": "madurai"}, 5, "madurai") == 18   # Steel Charge
assert rules.bonus({"baseDrain": -4, "polarity": "madurai"}, 5, "naramon") == 7    # 9 * 0.75
assert rules.bonus({"baseDrain": -2, "polarity": "aura"}, 5, "vazarin") == 14      # Dreamer's Bond fits all

# a sane build passes, and the two costliest madurai mods take the madurai slots
ok = check({"mods": [{"slot": 0, "name": "Intensify", "rank": 5},
                     {"slot": 1, "name": "Transient Fortitude", "rank": 10},
                     {"slot": 2, "name": "Primed Continuity", "rank": 10},
                     {"slot": "aura", "name": "Growing Power", "rank": 5}],
            "arcanes": ["Arcane Energize"]})
assert ok["ok"], ok
assert ok["placement"] == {"Intensify": "none", "Transient Fortitude": "madurai",
                          "Primed Continuity": "madurai"}, ok["placement"]
assert ok["stats"]["strength"] > 100 and ok["stats"]["duration"] > 100, ok["stats"]
assert {g["name"] for g in ok["gaps"]} >= {"Intensify", "Arcane Energize"}  # nothing owned

# same family twice
bad = check({"mods": [{"slot": 0, "name": "Continuity", "rank": 5},
                      {"slot": 1, "name": "Primed Continuity", "rank": 10}]})
assert any("can't be equipped together" in v for v in bad["violations"]), bad

# weapon mod on a frame, aura in a normal slot, too many arcanes, rank too high
bad = check({"mods": [{"slot": 0, "name": "Serration", "rank": 10},
                      {"slot": 1, "name": "Steel Charge", "rank": 5},
                      {"slot": 2, "name": "Intensify", "rank": 9}],
             "arcanes": ["Arcane Energize", "Arcane Grace", "Molt Augmented"]})
v = " | ".join(bad["violations"])
for needle in ("doesn't fit", "must go in the aura slot", "takes 2 arcane", "max rank is 5"):
    assert needle in v, (needle, v)

# over capacity: no reactor, eight maxed mods
small = {**SARYN, "reactor": False}
heavy = ["Intensify", "Transient Fortitude", "Primed Continuity", "Stretch", "Streamline",
         "Primed Flow", "Umbral Vitality", "Adaptation"]
bad = check({"mods": [{"slot": i, "name": n, "rank": 10} for i, n in enumerate(heavy)]}, small)
assert any(v.startswith("capacity") for v in bad["violations"]), bad

# reactor + forma as gaps, not violations
r = check({"mods": [{"slot": 0, "name": "Intensify", "rank": 5}], "reactor": True,
           "forma": {"3": "naramon"}}, small, {"intensify": {"rank": 3}})
kinds = {g["kind"] for g in r["gaps"]}
assert r["ok"] and {"reactor", "forma", "rank_up"} <= kinds, r

# exilus slot only takes utility mods
bad = check({"mods": [{"slot": "exilus", "name": "Intensify", "rank": 5}]})
assert any("exilus" in v for v in bad["violations"]), bad

# exilus adapter: the frame kind for frames, the weapon kind for weapons
r = rules.validate({"item": "Saryn Prime", "mods": [{"slot": "exilus", "name": "Power Drift", "rank": 5}]})
assert {"kind": "exilus", "name": "Exilus Warframe Adapter"} in r["gaps"], r["gaps"]
r = rules.validate({"item": "Kuva Bramma", "mods": [{"slot": "exilus", "name": "Vigilante Supplies", "rank": 5}]})
assert {"kind": "exilus", "name": "Exilus Weapon Adapter"} in r["gaps"], r["gaps"]

# guns have no aura slot to forma; unowned Kuva weapons go to rank 40
r = rules.validate({"item": "Kuva Bramma", "mods": [], "forma": {"aura": "madurai"}})
assert any("aura" in v for v in r["violations"]), r
assert r["capacity"] == 40, r["capacity"]

print("build rules: ok")
