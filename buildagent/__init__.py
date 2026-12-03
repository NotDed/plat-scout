"""Build expert: researches the meta, knows the mechanics, reads your inventory
and returns builds that are checked slot by slot.

Only gamedata/loadout/rules are standard library. The agent itself (graph,
llm, research) needs the optional extra: uv sync --extra agent
"""
