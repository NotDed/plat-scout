"""What you own and how it's built today, from data/inventory.json.

DE stores a build as Configs[n].Upgrades: a list indexed by slot where
0-7 are the normal mod slots, then (frames, melee) 8 aura/stance, 9 exilus,
10+ arcanes, or (guns) 8 exilus, 9 arcane. Each entry is an ItemId of a
ranked copy in inventory "Upgrades" or a /Lotus/ path for an unranked mod.
"Polarity" uses the same slot numbers.

Here slots are keyed 0-7, "aura" (also the melee stance slot), "exilus".
"""

import json
from pathlib import Path

import extract

from . import gamedata

DATA = Path(extract.DATA)
SECTIONS = {"Suits": "Warframes", "LongGuns": "Primary", "Pistols": "Secondary", "Melee": "Melee"}
POLARITY = {"AP_ATTACK": "madurai", "AP_DEFENSE": "vazarin", "AP_TACTIC": "naramon",
            "AP_POWER": "zenurik", "AP_WARD": "unairu", "AP_PRECEPT": "penjaga",
            "AP_UMBRA": "umbra", "AP_ANY": "any", "AP_UNIVERSAL": None}
FEATURE_REACTOR = 1   # Orokin Reactor / Catalyst: double capacity
FEATURE_EXILUS = 2    # Exilus Adapter installed
FEATURE_ARCANE = 32   # weapon arcane slot unlocked
# DE slot number -> our key, per item kind; anything past these is an arcane.
LAYOUT = {"Warframes": {8: "aura", 9: "exilus"}, "Melee": {8: "aura", 9: "exilus"},
          "Primary": {8: "exilus"}, "Secondary": {8: "exilus"}}
# Archon shards we can turn into numbers; the rest are passed through by name.
SHARD_STATS = {"ArchonCrystalUpgradeWarframeAbilityStrength": ("strength", 10),
               "ArchonCrystalUpgradeWarframeAbilityStrengthMythic": ("strength", 15),
               "ArchonCrystalUpgradeWarframeAbilityDuration": ("duration", 10),
               "ArchonCrystalUpgradeWarframeAbilityDurationMythic": ("duration", 15)}


def load_inventory():
    return json.load(open(DATA / "inventory.json"))


def item_rank(entry, db, info=None):
    per_rank = 1000 if db == "Warframes" else 500
    cap = (info or {}).get("maxLevelCap", 30)  # Kuva / Tenet / Coda / Paracesis: 40
    xp = entry.get("XP", 0)
    n = 0
    while n < cap and per_rank * (n + 1) ** 2 <= xp:
        n += 1
    return n


def slot_key(i, kind):
    if i < 8:
        return i
    return LAYOUT[kind].get(i, "arcane")


def slot_polarities(entry, info):
    """Polarity per slot (None = no polarity): the item's innate ones, then
    whatever "Polarity" lists (forma'd slots). Order of the normal slots
    doesn't matter: mods can be moved between them freely."""
    kind = info.get("db", "Warframes")
    out = {i: pol for i, pol in enumerate((info.get("polarities") or [])[:8])}
    aura = info.get("aura") or info.get("stancePolarity")
    if isinstance(aura, list):
        aura = next((a for a in aura if a != "aura"), aura[0])
    if aura and aura != "aura":
        out["aura"] = aura
    if info.get("exilusPolarity"):
        out["exilus"] = info["exilusPolarity"]
    for p in entry.get("Polarity") or []:  # forma'd slots override the innate ones
        out[slot_key(p["Slot"], kind)] = POLARITY.get(p["Value"])
    return out


def upgrade_names(inv):
    """ItemId -> (uniqueName, rank) for every ranked mod/arcane copy."""
    out = {}
    for u in inv.get("Upgrades", []):
        oid = (u.get("ItemId") or {}).get("$oid")
        if oid:
            out[oid] = (u["ItemType"], extract.fingerprint(u).get("lvl", 0))
    return out


def current_build(entry, copies, kind):
    """The first config, in the same shape rules.validate() takes."""
    configs = entry.get("Configs") or [{}]
    mods, arcanes = [], []
    for i, ref in enumerate(configs[0].get("Upgrades") or []):
        if not ref:
            continue
        unique, rank = copies.get(ref, (ref, 0))
        key = slot_key(i, kind)
        if unique in gamedata.arcanes():
            arcanes.append(gamedata.arcanes()[unique]["name"])
        elif unique in gamedata.mods() and key != "arcane":
            mods.append({"slot": key, "name": gamedata.mods()[unique]["name"], "rank": rank})
    return {"mods": mods, "arcanes": arcanes}


def shards(entry):
    out = []
    for s in entry.get("ArchonCrystalUpgrades") or []:
        if s and s.get("UpgradeType"):
            out.append(s["UpgradeType"].rsplit("/", 1)[-1])
    return out


def shard_stats(shard_names):
    out = {}
    for s in shard_names:
        if s in SHARD_STATS:
            k, v = SHARD_STATS[s]
            out[k] = out.get(k, 0) + v
    return out


_owned_cache = {}


def owned_items(inv=None):
    if inv is None:  # parsed once per inventory file version, not per tool call
        try:
            stamp = (DATA / "inventory.json").stat().st_mtime
        except OSError:
            stamp = None
        key = (stamp, load_inventory)  # a stubbed loader (tests) is another version
        if stamp is not None and _owned_cache.get("key") == key:
            return _owned_cache["items"]
        items = _owned_items(load_inventory())
        if stamp is not None:
            _owned_cache.update(key=key, items=items)
        return items
    return _owned_items(inv)


def _owned_items(inv):
    copies = upgrade_names(inv)
    db = gamedata.items()
    out = []
    for section, kind in SECTIONS.items():
        for e in inv.get(section, []):
            info = db.get(e["ItemType"])
            if not info:
                continue
            features = e.get("Features") or 0
            out.append({
                "name": info["name"], "uniqueName": e["ItemType"], "kind": kind,
                "type": info.get("type"), "rank": item_rank(e, kind, info),
                "reactor": bool(features & FEATURE_REACTOR),
                "exilus": bool(features & FEATURE_EXILUS) or kind == "Warframes",
                "arcaneSlot": kind == "Warframes" or bool(features & FEATURE_ARCANE),
                "forma": e.get("Polarized", 0),
                "polarities": slot_polarities(e, info),
                "shards": shards(e),
                "build": current_build(e, copies, kind),
            })
    return out


def find_owned(name, inv=None):
    q = name.strip().lower()
    items = owned_items(inv)
    exact = [i for i in items if i["name"].lower() == q]
    return (exact or sorted((i for i in items if q in i["name"].lower()),
                            key=lambda i: len(i["name"])) or [None])[0]


def owned_mods():
    """name (lowercase) -> best owned rank and copy count, from data/mods.json + arcanes.json.
    A copy can sit in any number of builds at once, so equipped copies still count."""
    out = {}
    for fname in ("mods.json", "arcanes.json"):
        path = DATA / fname
        if not path.exists():
            continue
        for m in json.load(open(path)):
            if m.get("riven"):
                continue
            k = m["name"].lower()
            cur = out.setdefault(k, {"name": m["name"], "rank": 0, "count": 0, "maxRank": m.get("maxRank")})
            cur["rank"] = max(cur["rank"], m.get("rank", 0))
            cur["count"] += m.get("count", 1)
    return out


def helminth(inv=None):
    """Frames fed to the Helminth: their subsumable ability is available to infuse."""
    inv = inv or load_inventory()
    db = gamedata.items()
    fed = (inv.get("InfestedFoundry") or {}).get("ConsumedSuits") or []
    return sorted({db[s["s"]]["name"] for s in fed if s.get("s") in db})
