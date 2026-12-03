"""Check a proposed build against the game's rules and your inventory.

A build is plain data (that's what the model writes):
  {"item": "Saryn Prime",
   "mods": [{"slot": 0-7 | "aura" | "exilus" | "stance", "name": "Intensify", "rank": 5}, ...],
   "arcanes": ["Arcane Energize"],
   "forma": {"3": "madurai", "aura": "naramon"},   # slots to (re)polarize
   "reactor": true}                                  # build assumes a Reactor/Catalyst

validate() returns hard rule violations (the build can't exist in game) apart
from gaps (it can, once you buy/farm/rank something). The agent must fix
violations; gaps are shown to you with prices.
"""

import math

from . import gamedata, loadout

SPECIAL = {"aura": "aura", "stance": "aura", "exilus": "exilus"}
EFFICIENCY_CAP, DURATION_FLOOR, RANGE_FLOOR = 175, 12.5, 34


def slot_index(slot):
    if isinstance(slot, str) and slot.lower() in SPECIAL:
        return SPECIAL[slot.lower()]
    i = int(slot)
    if not 0 <= i <= 7:
        raise ValueError(slot)
    return i


def matches(mod_pol, slot_pol):
    # "aura" is Dreamer's Bond's polarity: it counts as matching any aura slot
    return slot_pol == "any" or mod_pol == slot_pol or mod_pol == "aura"


def drain(mod, rank, slot_pol):
    d = (mod.get("baseDrain") or 0) + rank
    pol = mod.get("polarity")
    if not slot_pol or pol in (None, "universal"):
        return d
    if matches(pol, slot_pol):
        return math.ceil(d / 2)
    return math.floor(d * 1.25 + 0.5)


def bonus(mod, rank, slot_pol):
    """Capacity an aura or stance adds."""
    b = abs(mod.get("baseDrain") or 0) + rank
    pol = mod.get("polarity")
    if not slot_pol or pol in (None, "universal"):
        return b
    if matches(pol, slot_pol):
        return b * 2
    return math.floor(b * 0.75 + 0.5)


def place(normal, pols, current=None):
    """Cheapest placement of the normal-slot mods into the 8 slots (you can
    move mods between them freely, so only the polarity multiset matters).
    Ties go to the slot a mod already sits in (current: name -> slot index), so
    copying the build in game moves as few mods as possible.
    normal: [(mod, rank)]. Returns (total drain, [slot polarity per mod], [slot index per mod])."""
    slots = [pols.get(i) for i in range(8)]
    current = current or {}
    best = {0: (0, 0, [])}  # bitmask of used slots -> (cost, moves, slot indices chosen)
    for mod, rank in normal:
        nxt = {}
        for mask, (cost, moves, chosen) in best.items():
            for i, pol in enumerate(slots):
                if mask & (1 << i):
                    continue
                c = cost + drain(mod, rank, pol)
                mv = moves + (current.get(mod["name"]) != i)
                m = mask | (1 << i)
                if m not in nxt or (c, mv) < nxt[m][:2]:
                    nxt[m] = (c, mv, chosen + [i])
        best = nxt
    if not normal:
        return 0, [], []
    cost, _, idx = min(best.values(), key=lambda v: v[:2])
    return cost, [slots[i] for i in idx], idx


def frame_stats(mod_ranks, shard_names=()):
    s = {"strength": 100.0, "duration": 100.0, "range": 100.0, "efficiency": 100.0}
    for mod, rank in mod_ranks:
        for k, v in gamedata.mod_stats(mod, rank).items():
            s[k] += v
    for k, v in loadout.shard_stats(shard_names).items():
        s[k] += v
    s["efficiency"] = min(s["efficiency"], EFFICIENCY_CAP)
    s["duration"] = max(s["duration"], DURATION_FLOOR)
    s["range"] = max(s["range"], RANGE_FLOOR)
    return {k: round(v, 1) for k, v in s.items()}


def validate(build, owned_item=None, owned_mods=None, current=None):
    """current: the build you have equipped now ({"mods": [...]}), to keep mods
    in the slots they already sit in."""
    owned_mods = owned_mods or {}
    at = {m["name"]: m["slot"] for m in (current or {}).get("mods") or [] if isinstance(m.get("slot"), int)}
    violations, gaps = [], []
    item = gamedata.find_item(build.get("item", ""))
    if not item:
        return {"ok": False, "violations": [f"unknown item {build.get('item')!r}"], "gaps": []}
    is_frame, is_melee = item["db"] == "Warframes", item["db"] == "Melee"
    if owned_item is None:
        gaps.append({"kind": "item", "name": item["name"], "note": "you don't own it"})
        rank, reactor, exilus, pols, shards = item.get("maxLevelCap", 30), False, False, loadout.slot_polarities({}, item), []
    else:
        rank, reactor, exilus = owned_item["rank"], owned_item["reactor"], owned_item["exilus"]
        pols, shards = dict(owned_item["polarities"]), owned_item["shards"]
        top = item.get("maxLevelCap", 30)
        if rank < top:
            gaps.append({"kind": "rank", "name": item["name"],
                         "note": f"rank {rank}/{top}, capacity grows as it levels"})

    forma, formaed = 0, {}
    for slot, pol in (build.get("forma") or {}).items():
        try:
            i = slot_index(slot)
        except ValueError:
            violations.append(f"forma on unknown slot {slot!r}")
            continue
        if i == "aura" and not (is_frame or is_melee):
            violations.append(f"forma on the aura slot: {item['name']} has no aura/stance slot")
            continue
        if pols.get(i) != pol:
            pols[i] = pol
            formaed[str(i)] = pol
            forma += 1
    if forma:
        gaps.append({"kind": "forma", "name": "Forma", "count": forma,
                     "note": f"{forma} forma (aura/stance/exilus slots need Aura/Stance Forma)"})
    if build.get("reactor") and not reactor:
        reactor = True
        gaps.append({"kind": "reactor", "name": "Orokin Reactor" if is_frame else "Orokin Catalyst"})
    capacity = rank * (2 if reactor else 1)

    used, seen_slots, families, frame_mods, normal, layout = 0, set(), {}, [], [], {}
    for entry in build.get("mods") or []:
        name, want = entry.get("name", ""), int(entry.get("rank", 0))
        mod = gamedata.find_mod(name)
        if not mod:
            violations.append(f"unknown mod {name!r}")
            continue
        name = mod["name"]
        try:
            i = slot_index(entry.get("slot"))
        except (TypeError, ValueError):
            violations.append(f"{name}: bad slot {entry.get('slot')!r} (use 0-7, aura, stance, exilus)")
            continue
        if i in seen_slots:
            violations.append(f"{name}: slot {entry.get('slot')} used twice")
        seen_slots.add(i)
        if not gamedata.mod_fits(mod, item):
            violations.append(f"{name} ({mod.get('type')}, {mod.get('compatName')}) doesn't fit {item['name']}")
        fam = gamedata.family(name)
        if fam in families:
            violations.append(f"{name} and {families[fam]} can't be equipped together")
        families[fam] = name
        if want > gamedata.max_rank(mod):
            violations.append(f"{name}: max rank is {gamedata.max_rank(mod)}, not {want}")
            want = gamedata.max_rank(mod)
        is_aura = mod.get("compatName") == "AURA"
        is_stance = mod.get("type") == "Stance Mod"
        if i == "aura":
            if is_frame and not is_aura:
                violations.append(f"{name} is not an aura")
            if is_melee and not is_stance:
                violations.append(f"{name} is not a stance")
            if not (is_frame or is_melee):
                violations.append(f"{item['name']} has no aura/stance slot")
            used -= bonus(mod, want, pols.get(i))
            layout["aura"] = {"name": name, "rank": want, "pol": pols.get(i),
                              "drain": -bonus(mod, want, pols.get(i)), "modPol": mod.get("polarity")}
        else:
            if is_aura or is_stance:
                violations.append(f"{name} must go in the {'aura' if is_aura else 'stance'} slot")
            if i == "exilus":
                if not mod.get("isUtility"):
                    violations.append(f"{name} can't go in the exilus slot")
                if not exilus:
                    exilus = True
                    gaps.append({"kind": "exilus", "name": "Exilus Warframe Adapter" if is_frame
                                 else "Exilus Weapon Adapter"})
                used += drain(mod, want, pols.get(i))
                layout["exilus"] = {"name": name, "rank": want, "pol": pols.get(i),
                                    "drain": drain(mod, want, pols.get(i)), "modPol": mod.get("polarity")}
            else:
                normal.append((mod, want))
        frame_mods.append((mod, want))

        have = owned_mods.get(name.lower())
        if not have:
            gaps.append({"kind": "mod", "name": name, "rank": want})
        elif have["rank"] < want:
            gaps.append({"kind": "rank_up", "name": name, "rank": want, "have": have["rank"]})

    arcanes = build.get("arcanes") or []
    limit = 2 if is_frame else 1
    if len(arcanes) > limit:
        violations.append(f"{item['name']} takes {limit} arcane(s), build has {len(arcanes)}")
    for a in arcanes:
        arc = gamedata.find_arcane(a)
        if not arc:
            violations.append(f"unknown arcane {a!r}")
        elif not owned_mods.get(arc["name"].lower()):
            gaps.append({"kind": "arcane", "name": arc["name"]})
    if arcanes and not is_frame and owned_item and not owned_item["arcaneSlot"]:
        gaps.append({"kind": "adapter", "name": "Arcane adapter for " + item["db"].lower()})

    if len(normal) > 8:
        violations.append(f"{len(normal)} mods in the 8 normal slots")
    normal_drain, placed, where = place(normal[:8], pols, at)
    used += normal_drain
    for (mod, want), pol, i in zip(normal, placed, where):
        layout[str(i)] = {"name": mod["name"], "rank": want, "pol": pol,
                          "drain": drain(mod, want, pol), "modPol": mod.get("polarity")}
    if used > capacity:
        violations.append(f"capacity {used}/{capacity}: over by {used - capacity}"
                          " (forma a slot, use a lower rank, or swap a mod)")
    out = {"ok": not violations, "item": item["name"], "capacity": capacity, "used": used,
           "placement": {m["name"]: pol or "none" for (m, _), pol in zip(normal, placed)},
           "violations": violations, "gaps": gaps, "layout": layout, "forma": formaed,
           "slots": {str(k): v for k, v in pols.items()},
           "kind": item["db"], "arcanes": [a for a in arcanes]}
    if is_frame:
        out["stats"] = frame_stats(frame_mods, shards)
    return out
