"""Game data from the WFCD warframe-items database: frames, weapons, mods,
arcanes. Cached in data/cache/ next to the files extract.py already uses and
re-downloaded once a week (patches add items and change mod stats).
"""

import re
import time
from functools import lru_cache

import extract

MAX_AGE = 7 * 86400
ITEM_DBS = ("Warframes", "Primary", "Secondary", "Melee")
# Prefixes that make a mod a stronger copy of another one; two copies of the
# same family can't share a build (Serration + Amalgam Serration, Continuity +
# Primed/Archon Continuity...).
FAMILY_PREFIXES = ("Primed ", "Archon ", "Amalgam ", "Umbral ", "Flawed ", "Spectral ")
# Mod DB paths for the starter/limited copies that share a name with the real mod.
WEAK_COPY = re.compile(r"Beginner|Intermediate|/Flawed|Expert(?!.*Primed)")
STAT_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)%\s+(Ability (?:Strength|Duration|Range|Efficiency))")
STAT_KEYS = {"Ability Strength": "strength", "Ability Duration": "duration",
             "Ability Range": "range", "Ability Efficiency": "efficiency"}


def load(name):
    path = extract.CACHE / f"{name}.json"
    if path.exists() and time.time() - path.stat().st_mtime > MAX_AGE:
        path.unlink()
    return extract.load_db(name)


@lru_cache(maxsize=None)
def mods():
    return load("Mods")


@lru_cache(maxsize=None)
def arcanes():
    return load("Arcanes")


@lru_cache(maxsize=None)
def items():
    out = {}
    for db in ITEM_DBS:
        for k, v in load(db).items():
            out[k] = {**v, "db": db}
    return out


def _by_name(db):
    best = {}
    for m in db.values():
        key = m["name"].lower()
        rank = (bool(WEAK_COPY.search(m["uniqueName"])), len(m["uniqueName"]))
        if key not in best or rank < best[key][0]:
            best[key] = (rank, m)
    return {k: m for k, (_, m) in best.items()}


@lru_cache(maxsize=None)
def mods_by_name():
    return _by_name(mods())


@lru_cache(maxsize=None)
def arcanes_by_name():
    return _by_name(arcanes())


def find_mod(name):
    return mods_by_name().get(name.strip().lower())


def find_arcane(name):
    return arcanes_by_name().get(name.strip().lower())


def find_item(name):
    """Frame or weapon by name; exact match first, then the shortest containing one."""
    q = name.strip().lower()
    found = [i for i in items().values() if i.get("masterable") and i["name"].lower() == q]
    if not found:
        found = sorted((i for i in items().values()
                        if i.get("masterable") and q in i["name"].lower()),
                       key=lambda i: len(i["name"]))
    return found[0] if found else None


def family(mod_name):
    for p in FAMILY_PREFIXES:
        if mod_name.startswith(p):
            return mod_name[len(p):]
    return mod_name


def max_rank(mod):
    return mod.get("fusionLimit") or 0


def mod_stats(mod, rank):
    """Ability stat bonuses (percent) a mod gives at a rank, from its levelStats text."""
    levels = mod.get("levelStats") or []
    if not levels:
        return {}
    text = " ".join(levels[min(rank, len(levels) - 1)].get("stats", []))
    out = {}
    for value, stat in STAT_RE.findall(text):
        out[STAT_KEYS[stat]] = out.get(STAT_KEYS[stat], 0) + float(value)
    return out


def base_name(item):
    """'Saryn Prime' -> 'Saryn': augments use the base frame's name as compatName."""
    return re.sub(r"\s+(Prime|Umbra)$", "", item["name"])


def mod_fits(mod, item):
    """Can this mod go on this item at all? (category, weapon class, augments)"""
    kind, compat = mod.get("type", ""), mod.get("compatName") or ""
    db = item["db"]
    if db == "Warframes":
        if kind != "Warframe Mod":
            return False
        return compat in ("WARFRAME", "AURA", "ANY", "") or compat == base_name(item)
    if kind in ("Stance Mod",):
        return db == "Melee"  # WFCD has no melee class, the stance name is trusted
    allowed = {"Primary": ("Primary Mod", "Shotgun Mod"), "Secondary": ("Secondary Mod",),
               "Melee": ("Melee Mod",)}[db]
    if kind not in allowed:
        return False
    if kind == "Shotgun Mod" or compat == "Shotgun":
        return item.get("type") == "Shotgun"
    if db == "Primary" and item.get("type") == "Shotgun" and compat in ("Rifle", "Assault Rifle", "Sniper", "Bow"):
        return False
    if compat == "Sniper":
        return item.get("type") == "Sniper"
    if compat == "Bow":
        return item.get("type") == "Bow"
    return True
