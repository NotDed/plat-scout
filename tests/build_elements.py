"""Elemental combinations follow slot order, then the weapon's own element.
Uses the cached WFCD data only.

  .venv/bin/python tests/build_elements.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from buildagent import elements, gamedata  # noqa: E402


def make(*mods, item=None):
    seq = [(e, n) for n in mods for e in elements.mod_elements(gamedata.find_mod(n))]
    return elements.label(elements.combine(seq, elements.innate(gamedata.find_item(item) if item else None)))


assert elements.mod_elements(gamedata.find_mod("Malignant Force")) == ["Toxin"]
assert elements.mod_elements(gamedata.find_mod("Radiated Reload")) == ["Radiation"]
assert elements.mod_elements(gamedata.find_mod("Serration")) == []
assert elements.mod_elements(gamedata.find_mod("Hunter Munitions")) == []  # slash procs aren't an element

assert make("Malignant Force", "Primed Cryo Rounds") == "Viral"
assert make("Hellfire", "Malignant Force", "Primed Cryo Rounds") == "Gas + Cold"
assert make("Malignant Force", "Primed Cryo Rounds", "Hellfire") == "Viral + Heat"
assert make("Malignant Force", "Infected Clip", "Primed Cryo Rounds") == "Viral"  # two Toxin: one element
assert make("Radiated Reload", "Malignant Force") == "Radiation + Toxin"
assert make("Hellfire", "High Voltage", "Radiated Reload") == "Radiation"  # Heat+Elec joins the Radiation mod
assert make("Infected Clip", item="Ignis Wraith") == "Gas"  # innate Heat combines last
assert make("Hellfire", item="Kuva Bramma") == "Heat + Blast"  # innate combined stays separate

# your Acceltra Prime config as of the 2026-10-15 inventory: High Voltage before Primed Cryo Rounds
oct15 = ["High Voltage", "Primed Cryo Rounds", "Radiated Reload", "Vile Acceleration", "Serration",
         "Vital Sense", "Critical Delay", "Galvanized Chamber"]
assert make(*oct15, item="Acceltra Prime") == "Magnetic + Radiation"

print("build elements: ok")
