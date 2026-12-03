"""Claude API calls: one tool-use loop shared by every node.

Key: ANTHROPIC_API_KEY, or data/anthropic-key (git-ignored, like data/wfm-token),
or an `ant auth login` profile.
"""

import json
import os

import anthropic

from .loadout import DATA

KEY_FILE = DATA / "anthropic-key"
SMART = "claude-opus-5-5"     # synthesis: the build itself
FAST = "claude-sonnet-5-5"    # intake and research
# Server-side retry on another model if a safety classifier declines (false
# positives happen); "default" lets Anthropic pick the model per category.
BETAS = ["server-side-fallback-2026-07-01"]
MAX_TOKENS = 64000
MAX_TURNS = 30
WEB_SEARCH = {"type": "web_search_20260209", "name": "web_search", "max_uses": 6}
WEB_FETCH = {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 6}


class AgentError(Exception):
    pass


_client = None


def client():
    global _client
    if _client is None:
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key and KEY_FILE.exists():
            key = KEY_FILE.read_text().strip() or None
        _client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
    return _client


def tool(name, description, schema, fn):
    """A client tool: (definition sent to the API, python function)."""
    return ({"name": name, "description": description, "input_schema": schema,
             "eager_input_streaming": True}, fn)


def _run_tool(fn, schema, raw):
    if not isinstance(raw, dict) or any(k not in raw for k in schema.get("required", [])):
        return "invalid input: send every required field as JSON", True
    try:
        out = fn(**raw)
    except Exception as e:  # tool errors go back to the model, it can retry
        return f"{type(e).__name__}: {e}", True
    return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False), False


def run(model, system, content, tools=(), server_tools=(), effort="medium", stop_tool=None,
        on_progress=None):
    """Loop until the model ends its turn or calls stop_tool (whose input is
    returned instead of text). tools: list of tool() pairs. Returns
    (text_or_stop_input, usage dict)."""
    defs = [d for d, _ in tools] + list(server_tools)
    fns = {d["name"]: (fn, d["input_schema"]) for d, fn in tools}
    messages = [{"role": "user", "content": content}]
    usage = {"input": 0, "output": 0, "cache_read": 0, "web_searches": 0}
    for _ in range(MAX_TURNS):
        with client().beta.messages.stream(
            model=model, max_tokens=MAX_TOKENS, system=system, messages=messages,
            tools=defs or anthropic.NOT_GIVEN, thinking={"type": "adaptive"},
            output_config={"effort": effort}, cache_control={"type": "ephemeral"},
            betas=BETAS, fallbacks="default",
        ) as stream:
            msg = stream.get_final_message()
        u = msg.usage
        usage["input"] += u.input_tokens + (u.cache_creation_input_tokens or 0)
        usage["output"] += u.output_tokens
        usage["cache_read"] += u.cache_read_input_tokens or 0
        stu = getattr(u, "server_tool_use", None)
        usage["web_searches"] += getattr(stu, "web_search_requests", 0) or 0

        if msg.stop_reason == "refusal":
            raise AgentError("the model declined this request"
                             + (f" ({msg.stop_details.category})" if msg.stop_details else ""))
        if msg.stop_reason == "max_tokens":
            raise AgentError("response hit max_tokens")
        messages.append({"role": "assistant", "content": msg.content})
        if msg.stop_reason == "pause_turn":  # server tools hit their loop limit: resume
            continue

        calls = [b for b in msg.content if b.type == "tool_use"]
        if not calls:
            return "".join(b.text for b in msg.content if b.type == "text"), usage
        results = []
        for c in calls:
            if stop_tool and c.name == stop_tool:
                return c.input, usage
            if on_progress:
                on_progress(f"{c.name} {json.dumps(c.input, ensure_ascii=False)[:80]}")
            if c.name not in fns:
                out, err = f"unknown tool {c.name}", True
            else:
                out, err = _run_tool(fns[c.name][0], fns[c.name][1], c.input)
            results.append({"type": "tool_result", "tool_use_id": c.id, "content": out,
                            **({"is_error": True} if err else {})})
        messages.append({"role": "user", "content": results})
    raise AgentError(f"no answer after {MAX_TURNS} turns")


def structured(model, system, content, schema, effort="low"):
    """Single call with a JSON-schema constrained answer."""
    msg = client().beta.messages.create(
        model=model, max_tokens=4000, system=system,
        messages=[{"role": "user", "content": content}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        betas=BETAS, fallbacks="default",
    )
    if msg.stop_reason == "refusal":
        raise AgentError("the model declined this request")
    return json.loads("".join(b.text for b in msg.content if b.type == "text"))


def cost(usage, model):
    """Rough USD for a usage dict ($/MTok: Opus 4/20, Sonnet 2/10; cache reads 0.20; search $0.01)."""
    inp, out = (4, 20) if model == SMART else (2, 10)
    return (usage["input"] * inp + usage["output"] * out + usage["cache_read"] * 0.2) / 1e6 \
        + usage["web_searches"] * 0.01
