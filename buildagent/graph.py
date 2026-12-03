"""The build agent as a LangGraph graph.

  intake -> context -> research x4 (parallel) -> synthesize <-> validate -> price -> report

intake/research run on Sonnet, synthesize on Opus; context, validate, price
and report are plain code. State is checkpointed per thread in
data/builds.sqlite, so a follow-up ("swap Blind Rage for ...") reuses the
research instead of searching again.
"""

import json
import operator
import time
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from . import gamedata, llm, loadout, report, research, rules

BRANCHES = ("meta", "community", "mechanics", "overframe")
MAX_FIXES = 2


RESET = "__reset__"


def merge(a, b):
    """Research per branch; {RESET: True} clears it (the item changed)."""
    if (b or {}).get(RESET):
        return {k: v for k, v in b.items() if k != RESET}
    return {**(a or {}), **(b or {})}


def add_usage(a, b):
    out = dict(a or {})
    for model, u in (b or {}).items():
        cur = out.setdefault(model, {})
        for k, v in u.items():
            cur[k] = cur.get(k, 0) + v
    return out


class State(TypedDict, total=False):
    query: str
    history: Annotated[list, operator.add]
    options: dict          # effort, no_research
    target: dict           # intake's reading of the request
    context: dict          # game data + your inventory for the item
    research: Annotated[dict, merge]   # branch -> findings
    builds: list
    checks: list
    feedback: str
    tries: int
    gaps: list
    report: str
    saved: str             # data/builds/<item>-<time>.json
    usage: Annotated[dict, add_usage]


def _progress(config, text):
    cb = (config or {}).get("configurable", {}).get("on_progress")
    if cb:
        cb(text)


# ---- intake ------------------------------------------------------------------
INTAKE_SYSTEM = """You read a Warframe player's build request and pull out what they want.
item: the exact in-game name of the warframe or weapon (e.g. "Saryn Prime", "Kuva Bramma").
If they name a base item but own its Prime, the caller fixes that up; just give what they named.
follow_up: true when the request only adjusts the previous build (swap a mod, cheaper version,
more range...) for the same item, so no new research is needed."""

INTAKE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["item", "content", "playstyle", "constraints", "follow_up"],
    "properties": {
        "item": {"type": "string"},
        "content": {"type": "string", "description": "steel path, endurance, ESO, netracells, archon hunts, general..."},
        "playstyle": {"type": "string"},
        "constraints": {"type": "array", "items": {"type": "string"}},
        "follow_up": {"type": "boolean"},
    },
}


def intake(state, config):
    _progress(config, "reading your request")
    prev = state.get("target")
    content = f"Request: {state['query']}"
    if prev:
        content += f"\nPrevious request in this conversation: {json.dumps(prev)}"
    t = llm.structured(llm.FAST, INTAKE_SYSTEM, content, INTAKE_SCHEMA)
    item = gamedata.find_item(t["item"])
    if not item:
        raise llm.AgentError(f"couldn't find an item called {t['item']!r}")
    # "Saryn" but you own Saryn Prime: build the one you have
    owned = loadout.find_owned(item["name"])
    if owned and owned["name"] != item["name"] and gamedata.base_name(item) == gamedata.base_name(
            gamedata.find_item(owned["name"])):
        item = gamedata.find_item(owned["name"])
    t.update(item=item["name"], uniqueName=item["uniqueName"], kind=item["db"])
    out = {"target": t, "history": [state["query"]], "tries": 0, "feedback": ""}
    if prev and prev.get("uniqueName") != t["uniqueName"]:
        # another item: nothing found or built for the old one applies
        t["follow_up"] = False
        out.update(research={RESET: True}, builds=None)
    return out


# ---- context -----------------------------------------------------------------
def _mod_line(m, owned):
    top = gamedata.max_rank(m)
    stats = (m.get("levelStats") or [{}])[-1].get("stats", [])
    return {"name": m["name"], "polarity": m.get("polarity"), "drain": (m.get("baseDrain") or 0) + top,
            "maxRank": top, "owned": owned["rank"] if owned else None,
            "exilus": bool(m.get("isUtility")), "effect": " ".join(stats)[:200]}


def context(state, config):
    _progress(config, "loading game data and your inventory")
    t = state["target"]
    item = gamedata.items()[t["uniqueName"]]
    inv = loadout.load_inventory()
    owned = loadout.find_owned(item["name"], inv)
    owned_mods = loadout.owned_mods()
    keep = ("name", "type", "health", "shield", "armor", "power", "passiveDescription", "aura",
            "polarities", "exilusPolarity", "stancePolarity", "totalDamage", "damage",
            "criticalChance", "criticalMultiplier", "procChance", "fireRate", "multishot",
            "magazineSize", "reloadTime", "disposition", "masteryReq", "attacks")
    info = {k: item[k] for k in keep if k in item}
    if item.get("abilities"):
        info["abilities"] = [{"name": a["name"], "description": a.get("description", "")}
                             for a in item["abilities"]]
    info["recentChanges"] = [{"date": p.get("date", "")[:10], "patch": p.get("name"),
                              "changes": (p.get("changes") or "")[:600]}
                             for p in (item.get("patchlogs") or [])[:6]]

    fitting = [m for m in gamedata.mods_by_name().values() if gamedata.mod_fits(m, item)]
    mods_owned = [_mod_line(m, owned_mods[m["name"].lower()]) for m in fitting
                  if m["name"].lower() in owned_mods]
    arcane_kind = {"Warframes": "Warframe Arcane", "Primary": "Primary Arcane",
                   "Secondary": "Secondary Arcane", "Melee": "Melee Arcane"}[item["db"]]
    arcanes = [{"name": a["name"], "rank": owned_mods[a["name"].lower()]["rank"],
                "effect": " ".join(((a.get("levelStats") or [{}])[-1]).get("stats", []))[:200]}
               for a in gamedata.arcanes_by_name().values()
               if a.get("type") == arcane_kind and a["name"].lower() in owned_mods]
    ctx = {"item": info, "masteryRank": inv.get("PlayerLevel"), "ownedMods": mods_owned,
           "ownedArcanes": arcanes}
    if owned:
        current = rules.validate({"item": owned["name"], **owned["build"]}, owned, owned_mods)
        ctx["owned"] = {k: owned[k] for k in ("rank", "reactor", "exilus", "arcaneSlot", "forma", "shards")}
        ctx["owned"]["polarities"] = {str(k): v for k, v in owned["polarities"].items()}
        ctx["currentBuild"] = {**owned["build"], "check": current}
    else:
        ctx["owned"] = None
    if item["db"] == "Warframes":
        ctx["helminthAbilitiesUnlocked"] = loadout.helminth(inv)
    return {"context": ctx}


def route_research(state):
    t, opts = state["target"], state.get("options") or {}
    if opts.get("no_research") or (t.get("follow_up") and state.get("research")):
        return "synthesize"
    return [Send("research", {"target": t, "branch": b, "options": opts}) for b in BRANCHES]


# ---- research ----------------------------------------------------------------
RESEARCH_SYSTEM = """You research Warframe builds for one item. Today is {today}.
Find what is true *now*: builds and advice from before the item's latest rework or a big
mod/arcane change are stale, so note the update number or date of every source and say when
something is outdated. Record disagreement instead of averaging it away. Report concrete mods,
arcanes, helminth picks, shards and why, with numbers when sources give them.
When done, call report_findings once."""

BRIEFS = {
    "meta": "Find the current meta builds and guides (guide sites, YouTube build videos, "
            "patch notes, build write-ups). What do experienced players run and why?",
    "community": "Find what the community is saying lately (Reddit, official forums): "
                 "which builds people praise or complain about, recent shifts, popular "
                 "alternatives, things that stopped working. Weigh by upvotes and recency.",
    "mechanics": "Use the official wiki to pin down mechanics: each ability's scaling "
                 "(which of strength/duration/range/efficiency matter and caps), synergies, "
                 "damage types/status, and interactions with key mods or arcanes. Ability "
                 "pages are named after the ability (e.g. 'Miasma').",
    "overframe": "Look at the top Overframe builds for this item: their votes, last update "
                 "date and what they use. Overframe is popular but often outdated or "
                 "meme-voted, so report vote counts and dates and flag anything that "
                 "conflicts with current mechanics.",
}

FINDINGS_SCHEMA = {
    "type": "object", "required": ["summary", "findings"],
    "properties": {
        "summary": {"type": "string"},
        "findings": {"type": "array", "items": {
            "type": "object", "required": ["claim", "url"],
            "properties": {
                "claim": {"type": "string"}, "url": {"type": "string"},
                "date": {"type": "string", "description": "YYYY-MM-DD or update number"},
                "signal": {"type": "string", "description": "upvotes, votes, views..."},
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]}}}},
        "disputed": {"type": "array", "items": {"type": "string"}},
    },
}


def _research_tools(branch):
    wiki = llm.tool("wiki_page", "Read a page of the official Warframe wiki (wiki.warframe.com). "
                    "Long pages return a section list; pass section=<index> to read one.",
                    {"type": "object", "required": ["title"],
                     "properties": {"title": {"type": "string"}, "section": {"type": "integer"}}},
                    research.wiki_page)
    if branch == "mechanics":
        return [wiki], [{**llm.WEB_FETCH, "allowed_domains": ["wiki.warframe.com"]}]
    if branch == "overframe":
        return [], [{**llm.WEB_SEARCH, "allowed_domains": ["overframe.gg"]},
                    {**llm.WEB_FETCH, "allowed_domains": ["overframe.gg"]}]
    if branch == "community":
        if research.reddit_enabled():
            return [
                llm.tool("reddit_search", "Search r/Warframe, r/WarframeRunway and r/Warframebuilds.",
                         {"type": "object", "required": ["query"],
                          "properties": {"query": {"type": "string"},
                                         "sort": {"type": "string", "enum": ["top", "new", "relevance"]},
                                         "time_range": {"type": "string", "enum": ["month", "year", "all"]}}},
                         research.reddit_search),
                llm.tool("reddit_thread", "Read a Reddit thread and its top comments.",
                         {"type": "object", "required": ["url"], "properties": {"url": {"type": "string"}}},
                         research.reddit_thread),
            ], [{**llm.WEB_SEARCH, "allowed_domains": ["forums.warframe.com"]}, llm.WEB_FETCH]
        # web search can't reach reddit.com (Reddit blocks crawlers; listing it is a 400):
        # Reddit only through the API tools above, with data/reddit-app
        return [], [{**llm.WEB_SEARCH, "allowed_domains": ["forums.warframe.com"]}, llm.WEB_FETCH]
    return [], [{**llm.WEB_SEARCH, "blocked_domains": ["overframe.gg"]}, llm.WEB_FETCH]


def run_research(state, config):
    branch, t = state["branch"], state["target"]
    _progress(config, f"researching: {branch}")
    tools, server = _research_tools(branch)
    stop = ({"name": "report_findings", "description": "Hand in your findings (call once, at the end).",
             "input_schema": FINDINGS_SCHEMA}, None)
    content = (f"Item: {t['item']} ({t['kind']})\nContent: {t['content']}\n"
               f"Playstyle: {t['playstyle']}\nConstraints: {', '.join(t['constraints']) or 'none'}\n\n"
               + BRIEFS[branch])
    system = RESEARCH_SYSTEM.format(today=time.strftime("%Y-%m-%d"))
    try:
        out, usage = llm.run(llm.FAST, system, content, tools + [stop], server, effort="medium",
                             stop_tool="report_findings",
                             on_progress=lambda s: _progress(config, f"{branch}: {s}"))
    except Exception as e:  # one source failing (refusal, API error...) shouldn't sink the build
        usage = getattr(e, "usage", None)
        _progress(config, f"{branch}: failed, building without it ({type(e).__name__})")
        return {"research": {branch: {"summary": f"failed: {type(e).__name__}: {e}", "findings": []}},
                **({"usage": {llm.FAST: usage}} if usage else {})}
    if isinstance(out, str):
        out = {"summary": out, "findings": []}
    return {"research": {branch: out}, "usage": {llm.FAST: usage}}


def request_shapes():
    """(name, model, tool definitions) of every kind of request the graph sends."""
    stop = {"name": "report_findings", "description": "Hand in your findings.",
            "input_schema": FINDINGS_SCHEMA}
    shapes = []
    for b in BRANCHES:
        tools, server = _research_tools(b)
        shapes.append((f"research: {b}", llm.FAST, [d for d, _ in tools] + [stop] + server))
    synth = [{"name": "validate_build", "description": "Check a build.", "eager_input_streaming": True,
              "input_schema": {"type": "object", "required": ["build"], "properties": {"build": BUILD_SCHEMA}}},
             {"name": "submit_builds", "description": "Hand in the builds.", "input_schema": SUBMIT_SCHEMA}]
    shapes.append(("build", llm.SMART, synth))
    return shapes


# ---- synthesize --------------------------------------------------------------
SYNTH_SYSTEM = """You are a Warframe build expert making builds for one player, from their
real inventory. You get: game data for the item, what they own (item state, mods with their
ranks, arcanes, archon shards, helminth abilities), their current build checked by the rule
validator, and research findings from the meta, the community, the wiki and Overframe.

What to trust, in order: game data and the validator; the wiki; recent consensus across
several sources; a single source. Overframe-only claims are "unverified" unless another
source backs them. Ignore advice that predates a rework or a change to the mods involved
(see recentChanges and the dates on findings).

Make up to two builds:
1. "Best with what you own": only mods and arcanes they own. Ranking up owned mods is fine
   (the validator lists it). Forma, a reactor or an exilus adapter are fine if worth it.
2. "Target": the build to work towards, if it is meaningfully better; skip it when build 1
   already is the target.
Helminth: suggest subsuming only abilities in helminthAbilitiesUnlocked, or call it out as a
farm goal.

Mod order matters on weapons. Slots 0-7 are the in-game reading order (top row 0-3, bottom
row 4-7), and elemental mods combine in that order, then with the weapon's own element: each
new primary element pairs with the first unpaired one (Cold+Toxin = Viral, Heat+Toxin = Gas,
Electricity+Toxin = Corrosive, Cold+Electricity = Magnetic, Heat+Electricity = Radiation,
Heat+Cold = Blast). Choose the slot numbers of elemental mods on purpose, and give every
weapon build its "elements" (the damage types the order makes, e.g. ["Viral", "Heat"]). The
validator keeps elemental mods in your order, moves only the other mods to save capacity,
reports the elements the order really makes, and rejects a build whose order doesn't make
what "elements" says. currentBuild.check.elements is what the player runs now. On warframes
the order of mods doesn't matter.

Run validate_build on every build and fix every violation before submitting. Use mod_info
when you need a mod's exact numbers. Then call submit_builds once. Explain each mod
in one line, cite the findings that support non-obvious picks (url + date), and say plainly
where the community disagrees or the evidence is thin."""

BUILD_SCHEMA = {
    "type": "object", "required": ["title", "item", "mods", "why"],
    "properties": {
        "title": {"type": "string"},
        "item": {"type": "string"},
        "mods": {"type": "array", "items": {
            "type": "object", "required": ["slot", "name", "rank"],
            "properties": {"slot": {"type": ["integer", "string"],
                                    "description": "0-7 in reading order (it sets elemental order on weapons), 'aura', 'stance' or 'exilus'"},
                           "name": {"type": "string"}, "rank": {"type": "integer"},
                           "why": {"type": "string"}}}},
        "arcanes": {"type": "array", "items": {"type": "string"}},
        "elements": {"type": "array", "items": {"type": "string"},
                     "description": "weapons: damage types the elemental mod order makes, e.g. [\"Viral\", \"Heat\"]"},
        "forma": {"type": "object", "additionalProperties": {"type": "string"},
                  "description": "slot -> polarity to forma it to"},
        "reactor": {"type": "boolean"},
        "helminth": {"type": "string", "description": "subsumed ability and which one it replaces"},
        "shards": {"type": "array", "items": {"type": "string"}},
        "why": {"type": "string", "description": "how the build works and how to play it"},
        "sources": {"type": "array", "items": {
            "type": "object", "properties": {"url": {"type": "string"}, "date": {"type": "string"},
                                             "claim": {"type": "string"}}}},
        "unverified": {"type": "array", "items": {"type": "string"}},
    },
}
SUBMIT_SCHEMA = {
    "type": "object", "required": ["builds", "meta_summary"],
    "properties": {
        "builds": {"type": "array", "items": BUILD_SCHEMA, "minItems": 1, "maxItems": 2},
        "meta_summary": {"type": "string", "description": "where the meta and community stand now"},
        "next_steps": {"type": "array", "items": {"type": "string"}},
    },
}


def synthesize(state, config):
    tries = state.get("tries", 0)
    _progress(config, "designing the build" if not tries else f"fixing the build (try {tries + 1})")
    t, ctx = state["target"], state["context"]
    owned = loadout.find_owned(t["item"])
    owned_mods = loadout.owned_mods()

    current = ctx.get("currentBuild")

    def validate_build(build):
        r = rules.validate({**build, "item": t["item"]}, owned, owned_mods, current)
        out = {k: r[k] for k in ("ok", "capacity", "used", "violations", "gaps", "stats") if k in r}
        out["slots"] = {k: f"{v['name']} ({v.get('pol') or 'no polarity'})" for k, v in r.get("layout", {}).items()}
        if "elements" in r:
            out["elements"] = " + ".join(f"{e['type']} ({', '.join(e['from'])})" for e in r["elements"]) or "none"
        return out

    def mod_info(names):
        out = []
        for n in names[:12]:
            m = gamedata.find_mod(n) or gamedata.find_arcane(n)
            if not m:
                out.append({"name": n, "error": "unknown"})
                continue
            have = owned_mods.get(m["name"].lower())
            out.append({"name": m["name"], "type": m.get("type"), "polarity": m.get("polarity"),
                        "baseDrain": m.get("baseDrain"), "maxRank": gamedata.max_rank(m),
                        "exilus": bool(m.get("isUtility")), "ownedRank": have and have["rank"],
                        "stats": [lv.get("stats") for lv in (m.get("levelStats") or [])][-1:],
                        "fits": gamedata.mod_fits(m, gamedata.items()[t["uniqueName"]])
                        if m.get("type", "").endswith("Mod") else None})
        return out

    tools = [
        llm.tool("validate_build", "Check a build against the game rules and the player's inventory.",
                 {"type": "object", "required": ["build"], "properties": {"build": BUILD_SCHEMA}},
                 validate_build),
        llm.tool("mod_info", "Exact stats, drain, polarity and owned rank of mods or arcanes.",
                 {"type": "object", "required": ["names"],
                  "properties": {"names": {"type": "array", "items": {"type": "string"}}}},
                 mod_info),
        llm.tool("wiki_page", "Read an official wiki page (section=<index> for one section).",
                 {"type": "object", "required": ["title"],
                  "properties": {"title": {"type": "string"}, "section": {"type": "integer"}}},
                 research.wiki_page),
        ({"name": "submit_builds", "description": "Hand in the final builds (call once, at the end).",
          "input_schema": SUBMIT_SCHEMA}, None),
    ]
    # stable, large blocks first so the cache covers them across retries
    content = [
        {"type": "text", "text": "<game_and_inventory>\n" + json.dumps(ctx, ensure_ascii=False)
         + "\n</game_and_inventory>"},
        {"type": "text", "text": "<research>\n" + json.dumps(state.get("research") or {}, ensure_ascii=False)
         + "\n</research>"},
    ]
    ask = (f"Today is {time.strftime('%Y-%m-%d')}.\nRequest: {state['query']}\n"
           f"Item: {t['item']}. Content: {t['content']}. Playstyle: {t['playstyle']}. "
           f"Constraints: {', '.join(t['constraints']) or 'none'}.")
    if len(state.get("history") or []) > 1:
        ask += "\nEarlier requests in this conversation: " + " | ".join(state["history"][:-1])
    if state.get("builds"):
        ask += "\nPrevious builds: " + json.dumps(state["builds"], ensure_ascii=False)
    if state.get("feedback"):
        ask += "\nThe validator rejected those builds:\n" + state["feedback"]
    content.append({"type": "text", "text": ask})
    effort = (state.get("options") or {}).get("effort", "high")
    out, usage = llm.run(llm.SMART, SYNTH_SYSTEM, content, tools, effort=effort,
                         stop_tool="submit_builds", on_progress=lambda s: _progress(config, s))
    if isinstance(out, str):
        raise llm.AgentError("the model answered without submitting builds: " + out[:300])
    return {"builds": out, "tries": tries + 1, "usage": {llm.SMART: usage}}


# ---- validate / price / report -----------------------------------------------
def validate(state, config):
    _progress(config, "checking slots, capacity and polarities")
    owned = loadout.find_owned(state["target"]["item"])
    owned_mods = loadout.owned_mods()
    checks, problems = [], []
    for b in state["builds"]["builds"]:
        r = rules.validate({**b, "item": state["target"]["item"]}, owned, owned_mods,
                           (state.get("context") or {}).get("currentBuild"))
        checks.append(r)
        if r["violations"]:
            problems.append(f"{b['title']}: " + "; ".join(r["violations"]))
    return {"checks": checks, "feedback": "\n".join(problems)}


def route_validate(state):
    if state.get("feedback") and state.get("tries", 0) <= MAX_FIXES:
        return "synthesize"
    return "price"


def price(state, config):
    _progress(config, "pricing what you're missing on warframe.market")
    return {"gaps": report.price_gaps(state["checks"])}


def finish(state, config):
    md = report.render(state)
    path = report.save(state, md, thread=(config or {}).get("configurable", {}).get("thread_id"))
    return {"report": md, "saved": str(path.with_suffix(".json"))}


def build_graph(checkpointer=None):
    g = StateGraph(State)
    g.add_node("intake", intake)
    g.add_node("context", context)
    g.add_node("research", run_research)
    g.add_node("synthesize", synthesize)
    g.add_node("validate", validate)
    g.add_node("price", price)
    g.add_node("report", finish)
    g.add_edge(START, "intake")
    g.add_edge("intake", "context")
    g.add_conditional_edges("context", route_research, ["research", "synthesize"])
    g.add_edge("research", "synthesize")
    g.add_edge("synthesize", "validate")
    g.add_conditional_edges("validate", route_validate, ["synthesize", "price"])
    g.add_edge("price", "report")
    g.add_edge("report", END)
    return g.compile(checkpointer=checkpointer)
