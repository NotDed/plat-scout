"""Claude API calls: one tool-use loop shared by every node.

Key: ANTHROPIC_API_KEY, or data/anthropic-key (git-ignored, like data/wfm-token),
or an `ant auth login` profile.
"""

import json
import os

from .loadout import DATA

KEY_FILE = DATA / "anthropic-key"
SMART = "claude-opus-5-5"     # synthesis: the build itself
FAST = "claude-sonnet-5-5"    # intake and research
# Server-side retry on another model if a safety classifier declines (false
# positives happen); "default" lets Anthropic pick the model per category.
BETAS = ["server-side-fallback-2026-07-01"]
# Short notes the model writes between tool calls ("checking Miasma scaling"),
# returned as thinking blocks; reasoning itself stays hidden.
UPDATES_BETA = "thinking-display-updates-2026-08-18"
INTERRUPTED = "This part of the response was interrupted before it finished."
MAX_TOKENS = 64000
MAX_TURNS = 30
WEB_SEARCH = {"type": "web_search_20260209", "name": "web_search", "max_uses": 6}
WEB_FETCH = {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 6}


class AgentError(Exception):
    def __init__(self, message, usage=None):
        super().__init__(message)
        self.usage = usage  # what was spent before it failed


_client = None
_updates = True  # progress notes on, until the API says the beta isn't available


def key_status():
    """Where the API key comes from: "env", "file" or None. No network."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "env"
    try:
        return "file" if KEY_FILE.read_text().strip() else None
    except OSError:
        return None


def save_key(key):
    """Save the key to data/anthropic-key (git-ignored, readable only by you)."""
    global _client
    key = key.strip().strip('"')
    if not key:
        raise ValueError("empty key")
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(key)
    KEY_FILE.chmod(0o600)
    _client = None


def check_key():
    """Raise if the key doesn't work. Looks up a model: no tokens billed."""
    client().models.retrieve(SMART)


def check_request(model, tools):
    """Validate a request shape with token counting (no generation, nothing billed).
    Returns None, or the API's error message."""
    import anthropic
    try:
        client().beta.messages.count_tokens(
            model=model, messages=[{"role": "user", "content": "hi"}], tools=tools,
            thinking={"type": "adaptive", **({"display": "updates"} if _updates else {})},
            betas=BETAS + ([UPDATES_BETA] if _updates else []))
    except anthropic.BadRequestError as e:
        body = e.body if isinstance(e.body, dict) else {}
        return (body.get("error") or {}).get("message") or str(e)
    return None


def client():
    global _client
    if _client is None:
        import anthropic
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


def _stream(model, system, messages, defs, effort, on_progress):
    """One request. Progress notes go to on_progress as soon as each one ends."""
    global _updates
    import anthropic
    thinking, betas = {"type": "adaptive"}, list(BETAS)
    if _updates:
        thinking["display"] = "updates"
        betas.append(UPDATES_BETA)
    try:
        with client().beta.messages.stream(
            model=model, max_tokens=MAX_TOKENS, system=system, messages=messages,
            tools=defs or anthropic.NOT_GIVEN, thinking=thinking,
            output_config={"effort": effort}, cache_control={"type": "ephemeral"},
            betas=betas, fallbacks="default",
        ) as stream:
            for event in stream:
                if event.type != "content_block_stop" or not on_progress:
                    continue
                block = event.content_block
                note = (getattr(block, "thinking", "") or "").strip() if block.type == "thinking" else ""
                if note and note != INTERRUPTED:
                    on_progress(" ".join(note.split()))
            return stream.get_final_message()
    except anthropic.BadRequestError as e:
        if not _updates or "display" not in str(e):
            raise
        _updates = False  # beta not available here: carry on without progress notes
        return _stream(model, system, messages, defs, effort, on_progress)


def run(model, system, content, tools=(), server_tools=(), effort="medium", stop_tool=None,
        on_progress=None):
    """Loop until the model ends its turn or calls stop_tool (whose input is
    returned instead of text). tools: list of tool() pairs. Returns
    (text_or_stop_input, usage dict)."""
    defs = [d for d, _ in tools] + list(server_tools)
    fns = {d["name"]: (fn, d["input_schema"]) for d, fn in tools}
    messages = [{"role": "user", "content": content}]
    usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "web_searches": 0}
    for _ in range(MAX_TURNS):
        msg = _stream(model, system, messages, defs, effort, on_progress)
        u = msg.usage
        usage["input"] += u.input_tokens
        usage["cache_write"] += u.cache_creation_input_tokens or 0
        usage["output"] += u.output_tokens
        usage["cache_read"] += u.cache_read_input_tokens or 0
        stu = getattr(u, "server_tool_use", None)
        usage["web_searches"] += getattr(stu, "web_search_requests", 0) or 0

        if msg.stop_reason == "refusal":
            raise AgentError("the model declined this request"
                             + (f" ({msg.stop_details.category})" if msg.stop_details else ""), usage)
        if msg.stop_reason == "max_tokens":
            raise AgentError("response hit max_tokens", usage)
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
    raise AgentError(f"no answer after {MAX_TURNS} turns", usage)


def structured(model, system, content, schema, effort="low"):
    """Single call with a JSON-schema constrained answer."""
    msg = client().beta.messages.create(
        model=model, max_tokens=16000, system=system,
        messages=[{"role": "user", "content": content}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        betas=BETAS, fallbacks="default",
    )
    if msg.stop_reason == "refusal":
        raise AgentError("the model declined this request")
    if msg.stop_reason == "max_tokens":
        raise AgentError("the answer was cut off (max_tokens)")
    return json.loads("".join(b.text for b in msg.content if b.type == "text"))


def cost(usage, model):
    """Rough USD for a usage dict ($/MTok: Opus 4/20, Sonnet 2/10; cache writes 1.25x input,
    cache reads 0.20; web search $0.01 each)."""
    inp, out = (4, 20) if model == SMART else (2, 10)
    return (usage.get("input", 0) * inp + usage.get("cache_write", 0) * inp * 1.25
            + usage.get("output", 0) * out + usage.get("cache_read", 0) * 0.2) / 1e6 \
        + usage.get("web_searches", 0) * 0.01
