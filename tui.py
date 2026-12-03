"""plat-scout TUI: browse the sell rankings, live-reloading while a scan runs."""

import asyncio
import functools
import json
import re
import shutil
import subprocess
import sys
import time
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.screen import ModalScreen
from textual.suggester import Suggester
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual import work
from textual.widgets import Button, Checkbox, DataTable, Footer, Input, ProgressBar, Static

import alerts
import buying
import gamelog
import listing

REPO = Path(__file__).resolve().parent
DATA = REPO / "data"
# matches the progress line prices.py redraws: "[###---] 120/433  27%  ~9m12s left  Serration"
PROGRESS = re.compile(r"(\d+)/(\d+)\s+\d+%\s+~(\S+) left\s+(.*)")
KINDS = {"mods": "", "arcanes": "arcane-", "items": "item-", "relics": "relic-"}  # tab -> file prefix
RANKINGS = {  # key -> (file, score field, label)
    "owned": ("sell-candidates-owned.json", "potentialPlat", "plat from your copies (7 days)"),
    "market": ("sell-candidates.json", "score", "price × trades per day"),
    "volume": ("sell-candidates-volume.json", "volumeScore", "your copies × trades per day"),
    "ducats": ("ducat-candidates.json", "score", "ducats at Baro (worth ≥10 ducats per plat)"),
    "crack": ("candidates.json", "score", "best of sell / crack / refine, × copies"),
}
# tabs with a single ranking of their own, made by extras.py
SPECIAL = {"sets": ("set-candidates.json", "gain from completing the set")}
TABS = [("1", "mods"), ("2", "arcanes"), ("3", "items"), ("4", "sets"), ("5", "relics"),
        ("6", "buy")]
RANK_ORDER = [("owned", "your plat"), ("market", "market"), ("volume", "volume"), ("ducats", "ducats")]
RELIC_RANK_ORDER = [("crack", "sell or crack"), ("owned", "your plat"), ("market", "market"),
                    ("volume", "volume")]
TEXT_FIELDS = ("name", "action")  # sort A→Z first; numbers sort high→low first
COLUMNS = {  # per tab layout: (header, field); "score" = the ranking's own score field
    "default": [("#", "#"), ("Name", "name"), ("Score", "score"), ("Potential", "potential"),
                ("Price", "lowestPrice"), ("Buy", "bestBuy"), ("Avg", "averagePrice"),
                ("/day", "tradesPerDay"), ("Trend", "trend"), ("Own", "yourCopies"),
                ("Action", "action")],
    "sets": [("#", "#"), ("Set", "name"), ("Gain", "score"), ("Set", "lowestPrice"),
             ("Buy", "bestBuy"), ("Missing", "missingCost"), ("/day", "tradesPerDay"),
             ("Trend", "trend"), ("Parts", "yourCopies"), ("Action", "action")],
    "buy": [("#", "#"), ("Item", "name"), ("Total", "score"), ("Qty", "qty"), ("Price", "lowestPrice"),
            ("Seller", "seller"), ("Rep", "rep"), ("Status", "status"), ("Seller #", "sellerPos"),
            ("Next step", "action")],
    "relics": [("#", "#"), ("Relic", "name"), ("Potential", "score"), ("Sell", "lowestPrice"),
               ("Buy", "bestBuy"), ("Crack", "averagePrice"), ("/day", "tradesPerDay"),
               ("Trend", "trend"), ("Own", "yourCopies"), ("Best action", "action")],
}
PLAT_FIELDS = {"potential", "lowestPrice", "bestBuy", "averagePrice", "missingCost", "expectedPrice"}
FIELD_STYLE = {"potential": "bold #8fe3b0", "lowestPrice": "#9fd8ff", "bestBuy": "#c39bff",
               "averagePrice": "#6f87a8", "missingCost": "#6f87a8", "expectedPrice": "#9fd8ff"}
WEEK = 7
NEEDS_WORK = ("rank to", "fuse", "refine", "buy ", "missing", "keep:")

ASSETS = Path(__file__).resolve().parent / "assets"
SHADES = {"░": "#2b4a6b", "▒": "#5f8fbf", "▓": "#a8d8ff", "█": "#ffffff"}
ARROW = ["     ▄     ",
         "    ▄█▄    ",
         "   ▄███▄   ",
         "  ▄█████▄  ",
         " ▀▀▀███▀▀▀ ",
         "    ███    ",
         "    ███    "]
ARROW_SHADES = ["#b8ffd6", "#7cf0ac", "#5ae896", "#3ddc84", "#2fb36b", "#26935a", "#1f7a4b"]
ARROW_OVERLAP = 6  # columns of the arrow that sit on top of the plat


def plat_cells():
    """The plat as rows of (char, style) cells.

    Preferred: assets/plat-pixels.json (made from assets/plat.png), drawn with
    half blocks so each cell holds two square pixels. Fallback: the shaded
    ASCII art in assets/plat.txt.
    """
    try:
        pixels = json.loads((ASSETS / "plat-pixels.json").read_text())
    except (OSError, ValueError):
        pixels = None
    if pixels:
        rows = []
        for y in range(0, len(pixels) - 1, 2):
            row = []
            for top, bottom in zip(pixels[y], pixels[y + 1]):
                if top and bottom:
                    row.append(("▀", f"{top} on {bottom}"))
                elif top:
                    row.append(("▀", top))
                elif bottom:
                    row.append(("▄", bottom))
                else:
                    row.append((" ", ""))
            rows.append(row)
        return rows
    try:
        plat = (ASSETS / "plat.txt").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [[(ch, SHADES.get(ch, "")) for ch in line] for line in plat]


def build_logo():
    """The plat with the green arrow overlapping its bottom-right edge."""
    plat = plat_cells()
    plat_w = max((len(row) for row in plat), default=0)
    ox = max(plat_w - ARROW_OVERLAP, 0)  # arrow column offset
    oy = max(len(plat) - len(ARROW), 0)  # arrow sits at the bottom
    width = max(plat_w, ox + len(ARROW[0]))
    height = max(len(plat), oy + len(ARROW))

    # canvas of (char, style): plat first, then the arrow painted over it
    cells = [[(" ", "")] * width for _ in range(height)]
    for y, row in enumerate(plat):
        for x, cell in enumerate(row):
            cells[y][x] = cell
    for y, line in enumerate(ARROW):
        for x, ch in enumerate(line):
            if ch != " ":
                cells[oy + y][ox + x] = (ch, f"bold {ARROW_SHADES[y]}")

    art = Text(no_wrap=True, overflow="crop")
    for y, row in enumerate(cells):
        for ch, style in row:
            art.append(ch, style=style)
        if y < height - 1:
            art.append("\n")
    return art


TITLE = """[b #9fd8ff]█▀█ █   ▄▀█ ▀█▀[/]   [b #3ddc84]█▀ █▀▀ █▀█ █ █ ▀█▀[/]
[b #9fd8ff]█▀▀ █▄▄ █▀█  █ [/]   [b #3ddc84]▄█ █▄▄ █▄█ █▄█  █ [/]"""


def markup(s):
    """Rich markup -> Text, so Textual keeps the spacing exactly."""
    return Text.from_markup(s, overflow="crop")


SPARK = "▁▂▃▄▅▆▇█"


def worth_history():
    """kind -> [(time, worth), ...] from data/history.jsonl, oldest first."""
    out = {}
    try:
        for line in (DATA / "history.jsonl").read_text().splitlines():
            try:
                h = json.loads(line)
            except ValueError:
                continue
            out.setdefault(h["kind"], []).append((datetime.fromisoformat(h["time"]), h["worth"]))
    except OSError:
        pass
    return out


def worth_line(kind):
    """'worth ▂▃▅▇ 6,429p (+6% / 7d) · all tabs 14,820p', or '' with no history."""
    hist = worth_history()
    points = hist.get(kind, [])
    total = sum(p[-1][1] for p in hist.values() if p)
    if not points:
        return f"[#5b6680]worth: no scans recorded yet · all tabs {total:,}p[/]" if total else ""
    values = [w for _, w in points[-12:]]
    lo, hi = min(values), max(values)
    spark = "".join(SPARK[0 if hi == lo else round((v - lo) / (hi - lo) * 7)] for v in values)
    latest_time, latest = points[-1]
    week_ago = [w for t, w in points if t <= latest_time - timedelta(days=7)]
    base = week_ago[-1] if week_ago else points[0][1]
    change = ""
    if base and len(points) > 1:
        pct = (latest / base - 1) * 100
        color = "#3ddc84" if pct >= 0 else "#ff6b6b"
        change = f" [{color}]({pct:+.0f}% / {'7d' if week_ago else 'since first scan'})[/]"
    return (f"[#8a93a6]sellable now[/] [#9fd8ff]{spark}[/] [b]{latest:,}p[/]{change}"
            f" [#5b6680]· all tabs {total:,}p[/]")


TREND_STYLE = {"rising": ("↑", "#3ddc84"), "falling": ("↓", "#ff6b6b"), "stable": ("→", "#8a93a6")}


def trend_text(t):
    """↑12% / ↓20% / →3% for a trend dict; '-' when there isn't enough data."""
    if not t or not t.get("signal"):
        return Text("-", style="#5b6680", justify="right")
    arrow, color = TREND_STYLE[t["signal"]]
    return Text(f"{arrow}{abs(t['pricePct'])}%", style=color, justify="right")


# what "List best N" can draw from: key -> (label, ranking file)
LIST_SOURCES = {
    "mods": ("Mods", "sell-candidates-owned.json"),
    "arcanes": ("Arcanes", "arcane-sell-candidates-owned.json"),
    "items": ("Items & blueprints", "item-sell-candidates-owned.json"),
    "relics": ("Relics", "relic-sell-candidates-owned.json"),
    "sets": ("Complete prime sets", "set-candidates.json"),
}
LIST_DEFAULT = ["mods", "arcanes", "items"]


def sellable_pool(kinds):
    """Rows you can list as they are, from the chosen categories, best plat first."""
    pool = []
    for kind in kinds:
        try:
            rows = json.loads((DATA / LIST_SOURCES[kind][1]).read_text())["candidates"]
        except (OSError, ValueError, KeyError):
            continue
        for c in rows:
            if kind == "sets" and not c.get("complete"):
                continue
            if listing.SELLABLE.match(c["action"]):
                plat = c.get("potentialPlat") if kind != "sets" else c.get("lowestPrice")
                pool.append({**c, "category": kind, "listValue": plat or 0})
    pool.sort(key=lambda c: -c["listValue"])
    return pool


class CountScreen(ModalScreen):
    """List best N: how many, and from which categories."""
    CSS = """
    CountScreen { align: center middle; background: #0b0f17 70%; }
    #count { width: 72; height: auto; border: round #3ddc84; background: #0f1522; padding: 1 2; }
    #count Input { border: tall #e3c75b; }
    #count Checkbox { border: none; padding: 0; background: #0f1522; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Cancel")]

    def __init__(self, default, kinds):
        super().__init__()
        self.default, self.kinds = default, kinds

    def compose(self) -> ComposeResult:
        with Vertical(id="count"):
            yield Static(markup("[b #e8eefc]List the best items[/]  [#8a93a6]ranked by plat from your"
                                " copies, only what can be sold as it is[/]"))
            for key, (label, _) in LIST_SOURCES.items():
                yield Checkbox(label, key in self.kinds, id=f"src-{key}")
            yield Static(id="count-info")
            yield Input(value=str(self.default), placeholder="how many", id="count-n")
            yield Static(markup("[#8a93a6]Tab / click to tick categories (space toggles) ·"
                                " Enter → review before anything is posted · Esc cancels[/]"))

    def on_mount(self):
        self.update_info()
        box = self.query_one("#count-n", Input)
        box.focus()
        box.cursor_position = len(box.value)

    def chosen(self):
        return [k for k in LIST_SOURCES if self.query_one(f"#src-{k}", Checkbox).value]

    def update_info(self):
        pool = sellable_pool(self.chosen())
        by = {k: sum(1 for c in pool if c["category"] == k) for k in self.chosen()}
        detail = " · ".join(f"{LIST_SOURCES[k][0].lower()} {n}" for k, n in by.items())
        self.query_one("#count-info", Static).update(markup(
            f"[#8a93a6]{len(pool)} ready to list[/]" + (f" [#5b6680]({detail})[/]" if detail else "")))

    def on_checkbox_changed(self, event: Checkbox.Changed):
        event.stop()
        self.update_info()

    def on_input_changed(self, event: Input.Changed):
        event.stop()

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        try:
            n = int(event.value)
            assert n >= 1
        except (ValueError, AssertionError):
            self.notify("type a whole number, at least 1", severity="error")
            return
        if not self.chosen():
            self.notify("tick at least one category", severity="error")
            return
        self.dismiss((n, self.chosen()))


class ReviewScreen(ModalScreen):
    """Shows exactly what would be listed on warframe.market; posts only on y."""
    CSS = """
    ReviewScreen { align: center middle; background: #0b0f17 70%; }
    #review { width: 110; height: auto; max-height: 90%; border: round #3ddc84;
              background: #0f1522; padding: 1 2; }
    #review-body { height: auto; }
    #token { margin: 1 0 0 0; border: tall #e3c75b; }
    """
    BINDINGS = [Binding("y", "post", "Post"), Binding("p", "pricing", "Pricing"),
                Binding("escape", "dismiss", "Cancel")]

    def __init__(self, rows, title="Post to warframe.market"):
        super().__init__()
        self.rows, self.pricing, self.plans, self.user, self.busy = rows, "match", [], None, False
        self.title = title

    def compose(self) -> ComposeResult:
        with Vertical(id="review"):
            yield Static(id="review-body")
            yield Input(placeholder="paste your warframe.market JWT cookie here, then Enter",
                        password=True, id="token")

    def on_mount(self):
        self.query_one("#token").display = False
        self.refresh_plan()

    @work(exclusive=True, thread=True)
    def refresh_plan(self):
        body = self.query_one("#review-body", Static)
        self.app.call_from_thread(body.update, markup("[#8a93a6]checking your account…[/]"))
        try:
            self.user = listing.me() if listing.load_token() else None
        except listing.WfmError as e:
            self.user = None
            self.app.call_from_thread(self.notify, str(e), severity="error")
        self.plans = listing.plan(self.rows, self.pricing)
        self.app.call_from_thread(self.draw)

    def draw(self):
        token_box = self.query_one("#token")
        token_box.display = not self.user
        if not self.user:
            token_box.focus()
        else:
            self.set_focus(None)  # so y / p / esc reach this screen, not a text box
        who = (f"[b #3ddc84]{self.user.get('ingameName', '?')}[/]" if self.user
               else "[#ff6b6b]not logged in[/] [#8a93a6]- paste your token below[/]")
        lines = [f"[b #e8eefc]{self.title}[/]   as {who}",
                 f"[#8a93a6]pricing:[/] [b #e3c75b]{listing.PRICING[self.pricing]}[/]"
                 f" [#5b6680](p to change)[/]",
                 "", f"[b #9fd8ff]{'item':<34} {'rank':>4} {'qty':>4} {'price':>7}  what happens[/]"]
        ready = 0
        for p in self.plans:
            if "skip" in p:
                lines.append(f"[#5b6680]{p['name'][:34]:<34} {'':>4} {'':>4} {'':>7}"
                             f"  skipped: {p['skip']}[/]")
                continue
            o, old = p["order"], p.get("existing")
            what = (f"[#e3c75b]update {old['platinum']}p -> {o['platinum']}p[/]" if old
                    else "[#3ddc84]new listing[/]")
            if "already maxed" in p["action"] and "spare copy" not in p["action"]:
                what += " [#ff9f5a](not equipped; still yours to keep?)[/]"
            sub = o.get("subtype")
            name = p["name"] + (f" ({sub})" if sub and sub not in ("intact", "regular")
                                and sub not in p["name"] else "")
            lines.append(f"{name[:34]:<34} {o.get('rank', '')!s:>4} {o['quantity']:>4}"
                         f" {o['platinum']:>6}p  {what}")
            ready += 1
        lines += ["", f"[b #3ddc84]y[/] post {ready} listing(s)   [b]p[/] pricing   [b]esc[/] cancel"
                  if self.user and ready else "[b]esc[/] close"]
        self.query_one("#review-body", Static).update(markup("\n".join(lines)))

    def on_input_changed(self, event: Input.Changed):
        event.stop()  # the token must never reach the main screen's search

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        listing.save_token(event.value)
        event.input.value = ""
        self.refresh_plan()

    def action_pricing(self):
        keys = list(listing.PRICING)
        self.pricing = keys[(keys.index(self.pricing) + 1) % len(keys)]
        self.refresh_plan()

    def action_post(self):
        if self.busy:
            return
        if not self.user:
            self.notify("not logged in: paste your JWT token first", severity="error")
        elif not any("order" in p for p in self.plans):
            self.notify("nothing to post: every row here is skipped (see the reason on each row)",
                        severity="warning", timeout=8)
        else:
            self.busy = True
            self.post_all()

    @work(exclusive=True, thread=True)
    def post_all(self):
        results = []
        todo = [p for p in self.plans if "order" in p]
        body = self.query_one("#review-body", Static)
        for n, p in enumerate(todo, 1):
            self.app.call_from_thread(body.update,
                                      markup(f"[#3ddc84]posting {n}/{len(todo)}[/]  {p['name']}"))
            try:
                listing.post(p)
                results.append((p["name"], None))
            except Exception as e:  # show anything that goes wrong, never fail silently
                results.append((p["name"], str(e) or type(e).__name__))
            listing.log(p, results[-1][1])
            time.sleep(0.4)  # stay under the market's rate limit
        ok = sum(1 for _, err in results if err is None)
        lines = [f"[b #e8eefc]Posted {ok} of {len(results)}[/]", ""]
        if ok:
            lines.insert(1, f"[#8a93a6]{go_ingame()}[/]")
        for name, err in results:
            lines.append(f"[#3ddc84]✓[/] {name}" if err is None else f"[#ff6b6b]✗ {name}: {err}[/]")
        lines += ["", "[#8a93a6]check them at warframe.market → your profile · details in data/listing.log[/]",
                  "[b]esc[/] close"]
        self.app.call_from_thread(body.update, markup("\n".join(lines)))
        self.app.call_from_thread(self.app.notify, f"posted {ok} of {len(results)} listing(s)",
                                  severity="information" if ok == len(results) else "error",
                                  timeout=12)


class ItemSuggester(Suggester):
    """Grey inline completion with the closest item name, like warframe.market."""

    def __init__(self):
        super().__init__(use_cache=True, case_sensitive=False)

    async def get_suggestion(self, value):
        return buying.complete(value)


class AddScreen(ModalScreen):
    """Search any tradable item and add it to the buying cart."""
    CSS = """
    AddScreen { align: center middle; background: #0b0f17 70%; }
    #add { width: 84; height: auto; max-height: 90%; border: round #3ddc84; background: #0f1522; padding: 1 2; }
    #add Input { border: tall #2a3550; }
    #add Input:focus { border: tall #3ddc84; }
    #add-results { height: auto; margin: 0 0 1 0; }
    #add-form { height: auto; display: none; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Cancel"),
                Binding("tab", "complete", "Complete", show=False, priority=True),
                Binding("up", "move(-1)", "Up", show=False, priority=True),
                Binding("down", "move(1)", "Down", show=False, priority=True)]

    def __init__(self):
        super().__init__()
        self.hits, self.pick, self.item = [], 0, None

    def compose(self) -> ComposeResult:
        with Vertical(id="add"):
            yield Static(markup("[b #e8eefc]Add to cart[/]  [#8a93a6]type a name · Tab/→ completes ·"
                                " ↑↓ to pick · Enter[/]"))
            yield Input(placeholder="item name, e.g. serration, axi a22, nekros prime set", id="add-q",
                        suggester=ItemSuggester())
            yield Static(id="add-results")
            with Vertical(id="add-form"):
                yield Static(id="add-item")
                yield Input(placeholder="rank", id="add-rank")
                yield Input(placeholder="refinement", id="add-sub")
                yield Input(value="1", placeholder="how many", id="add-qty")
                yield Input(placeholder="max price per copy (optional)", id="add-max")
                yield Static(markup("[#8a93a6]Enter adds it · ↑↓ move between fields · esc cancels[/]"))

    def on_mount(self):
        self.query_one("#add-q").focus()

    def draw_results(self):
        lines = []
        for n, i in enumerate(self.hits):
            extra = (f" [#5b6680]rank 0-{i['maxRank']}[/]" if i.get("maxRank") else "") + \
                    (f" [#5b6680]{'/'.join(i['subtypes'])}[/]" if i.get("subtypes") else "")
            lines.append(f"[reverse b #9fd8ff] {i['name']} [/]{extra}" if n == self.pick
                         else f" {i['name']}{extra}")
        q = self.query_one("#add-q", Input).value
        self.query_one("#add-results", Static).update(markup(
            "\n".join(lines) if lines else ("[#5b6680]no match[/]" if q.strip() else "")))

    def on_input_changed(self, event: Input.Changed):
        event.stop()  # keep the main screen's search out of this
        if event.input.id == "add-q":
            self.hits, self.pick = buying.search(event.value), 0
            self.draw_results()

    def action_complete(self):
        """Tab: take the grey completion in the search box (elsewhere: next field)."""
        box = self.query_one("#add-q", Input)
        if self.focused is box:
            best = buying.complete(box.value)
            if best and best.lower() != box.value.lower():
                box.value = best
                box.cursor_position = len(best)
            return
        self.focus_next()

    def action_move(self, step):
        if self.focused and self.focused.id == "add-q":
            if self.hits:
                self.pick = (self.pick + step) % len(self.hits)
                self.draw_results()
        elif step > 0:
            self.focus_next()
        else:
            self.focus_previous()

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        if event.input.id == "add-q":
            if not self.hits:
                return
            self.item = self.hits[self.pick]
            self.show_form()
        else:
            self.submit()

    def show_form(self):
        i = self.item
        self.query_one("#add-item", Static).update(markup(f"[b #3ddc84]{i['name']}[/]"))
        rank, sub = self.query_one("#add-rank", Input), self.query_one("#add-sub", Input)
        rank.display = bool(i.get("maxRank"))
        rank.placeholder, rank.value = f"rank 0-{i.get('maxRank')}", "0"
        sub.display = bool(i.get("subtypes"))
        sub.placeholder = " / ".join(i.get("subtypes", []))
        sub.value = (i.get("subtypes") or [""])[0]
        self.query_one("#add-form").display = True
        self.query_one("#add-qty", Input).focus()

    def submit(self):
        i = self.item
        val = lambda w: self.query_one(f"#add-{w}", Input).value.strip()
        try:
            rank = int(val("rank")) if i.get("maxRank") else None
            qty = int(val("qty") or 1)
            max_price = int(val("max")) if val("max") else None
        except ValueError:
            self.notify("rank, quantity and max price must be numbers", severity="error")
            return
        sub = val("sub") if i.get("subtypes") else None
        if rank is not None and not 0 <= rank <= i["maxRank"]:
            self.notify(f"rank must be 0-{i['maxRank']}", severity="error")
            return
        if sub is not None and sub not in i["subtypes"]:
            self.notify(f"refinement must be one of: {', '.join(i['subtypes'])}", severity="error")
            return
        if qty < 1:
            self.notify("quantity must be at least 1", severity="error")
            return
        self.dismiss({"item": i, "rank": rank, "subtype": sub, "qty": qty, "max": max_price})


class SoundScreen(ModalScreen):
    """Pick the sound and how many times it plays for each alert: system sounds,
    files you drop in data/sounds/, or any file path."""
    CSS = ReviewScreen.CSS.replace("ReviewScreen", "SoundScreen") + """
    #sound-path { display: none; margin: 1 0 0 0; border: tall #e3c75b; }
    """
    BINDINGS = [Binding("up", "move(-1)", show=False, priority=True),
                Binding("down", "move(1)", show=False, priority=True),
                Binding("left", "sound(-1)", show=False, priority=True),
                Binding("right", "sound(1)", show=False, priority=True),
                Binding("plus,equals_sign", "times(1)", show=False),
                Binding("minus", "times(-1)", show=False),
                Binding("enter", "preview", show=False, priority=True),
                Binding("f", "file", show=False),
                Binding("d", "default", show=False),
                Binding("o", "folder", show=False),
                Binding("m", "mute", show=False),
                Binding("left_square_bracket", "cooldown(-15)", show=False),
                Binding("right_square_bracket", "cooldown(15)", show=False),
                Binding("escape", "close", "Close", priority=True)]
    KINDS = ["message", "done"]
    TYPING_OFF = {"move", "sound", "times", "preview", "file", "default", "folder", "mute", "cooldown"}
    AUTO_FOCUS = None  # the hidden path box must not take the keys

    def __init__(self):
        super().__init__()
        self.pick = 0

    def compose(self) -> ComposeResult:
        with Vertical(id="review"):
            yield Static(id="review-body")
            yield Input(placeholder="path to a sound file (.ogg .wav .flac .mp3), Enter to use it",
                        id="sound-path", disabled=True)  # enabled only while typing a path

    def on_mount(self):
        self.set_focus(None)
        self.draw()

    def action_cooldown(self, step):
        alerts.set_cooldown(alerts.cooldown() + step)
        self.draw()

    def check_action(self, action, parameters):
        # while typing a path, keys go to the text box
        typing = isinstance(self.focused, Input)
        return not (typing and action in self.TYPING_OFF)

    def draw(self, note=""):
        lines = ["[b #e8eefc]Alert sounds[/]   " + ("[#ff6b6b]🔕 muted[/]" if alerts.muted()
                                                     else "[#3ddc84]🔔 on[/]"), ""]
        for n, kind in enumerate(self.KINDS):
            path, times = alerts.sound_for(kind)
            star = "★ " if alerts.is_custom(path) else ""
            missing = " [#ff6b6b](file missing)[/]" if not path.exists() else ""
            mark, end = ("[reverse b #9fd8ff]", "[/]") if n == self.pick else ("", "")
            lines.append(f"{mark} {alerts.LABELS[kind]:<40} {star}{path.stem[:28]:<28} ×{times} {end}{missing}")
        mine = sum(1 for p in alerts.available_sounds() if alerts.is_custom(p))
        lines += ["",
                  "[#8a93a6]↑↓ choose · ←→ change sound (plays it) · + / − times · Enter play[/]",
                  "[#8a93a6][b]f[/b] use any file · [b]o[/b] open your sounds folder"
                  f" ({mine} file{'s' if mine != 1 else ''}, ★ listed first) · [b]d[/b] default"
                  " · [b]m[/b] mute · Esc close[/]",
                  f"[#8a93a6]same person rings at most once every[/] [b]{alerts.cooldown()}s[/]"
                  " [#8a93a6]([b]\\[[/b] / [b]][/b] to change; different people always ring)[/]"]
        if note:
            lines += ["", note]
        self.query_one("#review-body", Static).update(markup("\n".join(lines)))

    def kind(self):
        return self.KINDS[self.pick]

    def action_move(self, step):
        self.pick = (self.pick + step) % len(self.KINDS)
        self.draw()

    def action_sound(self, step):
        sounds = alerts.available_sounds()  # re-read: picks up files dropped in meanwhile
        if not sounds:
            self.draw("[#ff6b6b]no sounds found: add files to data/sounds/ or press f[/]")
            return
        path, times = alerts.sound_for(self.kind())
        i = sounds.index(str(path)) if str(path) in sounds else -1
        alerts.set_sound(self.kind(), sounds[(i + step) % len(sounds)], times)
        self.draw()
        self.action_preview()

    def action_times(self, step):
        path, times = alerts.sound_for(self.kind())
        alerts.set_sound(self.kind(), path, times + step)
        self.draw()

    def action_preview(self):
        if not alerts.play(self.kind()):
            self.app.bell()
            self.draw("[#ff6b6b]couldn't play it (missing file, or install mpv / ffplay for this format)[/]")

    def action_default(self):
        alerts.reset_sound(self.kind())
        self.draw()
        self.action_preview()

    def action_folder(self):
        alerts.USER_SOUNDS.mkdir(parents=True, exist_ok=True)
        opener = shutil.which("xdg-open")
        if opener:
            subprocess.Popen([opener, str(alerts.USER_SOUNDS)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        self.draw(f"[#8a93a6]put your sound files in[/] {alerts.USER_SOUNDS}"
                  " [#8a93a6]then press ←→ to find them (★)[/]")

    def action_file(self):
        box = self.query_one("#sound-path", Input)
        box.display, box.disabled, box.value = True, False, ""
        box.focus()

    def on_input_changed(self, event: Input.Changed):
        event.stop()

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        path, error = alerts.check_file(event.value)
        if error:
            self.draw(f"[#ff6b6b]{error}[/]")
            return
        alerts.set_sound(self.kind(), path, alerts.sound_for(self.kind())[1])
        event.input.display, event.input.disabled = False, True
        self.set_focus(None)
        self.draw(f"[#3ddc84]now using {path.name}[/]")
        self.action_preview()

    def action_close(self):
        box = self.query_one("#sound-path", Input)
        if box.display:  # Esc while typing a path: just cancel the path
            box.display, box.disabled = False, True
            self.set_focus(None)
            self.draw()
        else:
            self.dismiss()

    def action_mute(self):
        alerts.set_muted(not alerts.muted())
        self.draw()


class CloseSoldScreen(ModalScreen):
    """After a sale in game: close those copies on warframe.market? Only on y."""
    CSS = ReviewScreen.CSS.replace("ReviewScreen", "CloseSoldScreen")
    BINDINGS = [Binding("y", "close_orders", "Close them"), Binding("n", "dismiss", "Keep"),
                Binding("escape", "dismiss", "Keep")]

    def __init__(self, buyer, gave, plat):
        super().__init__()
        self.buyer, self.gave, self.plat, self.plans, self.busy = buyer, gave, plat, [], False

    def compose(self) -> ComposeResult:
        with Vertical(id="review"):
            yield Static(id="review-body")

    def on_mount(self):
        self.load()

    @work(exclusive=True, thread=True)
    def load(self):
        try:
            self.plans = listing.sold_plan(self.gave)
            error = None
        except Exception as e:
            self.plans, error = [], str(e) or type(e).__name__
        self.app.call_from_thread(self.draw, error)

    def draw(self, error=None):
        items = ", ".join(f"{name} ×{qty}" for name, qty in self.gave)
        lines = [f"[b #3ddc84]Sold {items} to {self.buyer} for {self.plat}p[/]", ""]
        if error:
            lines.append(f"[#ff6b6b]{error}[/]")
        for p in self.plans:
            o = p["order"]
            if o:
                lines.append(f"close [b]{p['qty']}[/] of your listing [b]{p['item']}[/]"
                             f" ({o.get('quantity')} listed at {o['platinum']}p)")
            elif p.get("ambiguous"):
                ranks = ", ".join(str(x.get("rank", 0)) for x in p["ambiguous"])
                lines.append(f"[#e3c75b]{p['item']}: listed at ranks {ranks}, close the sold one"
                             f" from w (my listings)[/]")
            else:
                lines.append(f"[#5b6680]{p['item']}: not listed on warframe.market[/]")
        closable = [p for p in self.plans if p["order"]]
        lines += ["", "[b #3ddc84]y[/] close them on warframe.market · [b]n[/] keep listed"
                  if closable else "[b]esc[/] close"]
        self.query_one("#review-body", Static).update(markup("\n".join(lines)))

    def action_close_orders(self):
        todo = [p for p in self.plans if p["order"]]
        if todo and not self.busy:
            self.busy = True
            self.close_all(todo)

    @work(exclusive=True, thread=True)
    def close_all(self, todo):
        lines = ["[b #e8eefc]warframe.market[/]", ""]
        for p in todo:
            try:
                listing.close_order(p["order"]["id"], p["qty"])
                lines.append(f"[#3ddc84]✓[/] closed {p['qty']} × {p['item']}")
                err = None
            except Exception as e:
                err = str(e) or type(e).__name__
                lines.append(f"[#ff6b6b]✗ {p['item']}: {err}[/]")
            listing.log({"name": p["item"], "order": {"close": p["order"]["id"], "quantity": p["qty"]}}, err)
            time.sleep(0.4)
        lines += ["", "[b]esc[/] close"]
        self.app.call_from_thread(self.query_one("#review-body", Static).update, markup("\n".join(lines)))


def go_ingame():
    """After posting / editing: set warframe.market status to in game (thread-safe)."""
    import status
    try:
        return f"status: {status.set_ingame()}"
    except Exception as e:
        return f"status not changed: {e}"


class WatchScreen(ModalScreen):
    """Your warframe.market listings: undercut check, reprice, edit, hide/show."""
    CSS = ReviewScreen.CSS.replace("ReviewScreen", "WatchScreen") + """
    #edit-form { height: auto; display: none; margin: 1 0 0 0; }
    #edit-form Horizontal { height: auto; }
    #edit-form Input { width: 1fr; border: tall #e3c75b; }
    #edit-presets Button { width: 1fr; min-width: 12; }
    """
    BINDINGS = [Binding("up", "move(-1)", show=False, priority=True),
                Binding("down", "move(1)", show=False, priority=True),
                Binding("e", "edit", "Edit"), Binding("h", "hide", "Hide/show"),
                Binding("y", "reprice", "Reprice undercut"), Binding("p", "mode", "Match/undercut"),
                Binding("r", "refresh", "Refresh"), Binding("escape", "close", "Close", priority=True)]
    STATUS = {"cheapest": "#3ddc84", "undercut": "#ff6b6b", "only seller online": "#3ddc84",
              "hidden": "#5b6680"}
    AUTO_FOCUS = None
    TYPING_OFF = {"edit", "hide", "reprice", "mode", "refresh"}  # ↑↓ work while editing

    def __init__(self):
        super().__init__()
        self.rows, self.mode, self.busy, self.error, self.pick, self.note = [], "match", False, None, 0, ""
        self.presets, self.preset_i = [], -1

    def compose(self) -> ComposeResult:
        with Vertical(id="review"):
            yield Static(id="review-body")
            with Vertical(id="edit-form"):
                with Horizontal():
                    yield Input(placeholder="price (p)", id="edit-price", disabled=True)
                    yield Input(placeholder="quantity", id="edit-qty", disabled=True)
                with Horizontal(id="edit-presets"):
                    for n in range(4):
                        yield Button("", id=f"preset-{n}")

    def on_mount(self):
        self.load()

    def check_action(self, action, parameters):
        return not (isinstance(self.focused, Input) and action in self.TYPING_OFF)

    @work(exclusive=True, thread=True)
    def load(self):
        body = self.query_one("#review-body", Static)
        self.app.call_from_thread(body.update, markup("[#8a93a6]checking your listings…[/]"))
        try:
            self.rows, self.error = listing.watch(), None
        except Exception as e:  # no token, expired token, network…
            self.rows, self.error = [], str(e) or type(e).__name__
        self.pick = min(self.pick, max(len(self.rows) - 1, 0))
        self.app.call_from_thread(self.draw)

    def draw(self):
        if self.error:
            lines = [f"[#ff6b6b]{self.error}[/]",
                     "[#8a93a6]log in first: select any row, press l and paste your JWT[/]"]
        else:
            undercut = [r for r in self.rows if r["status"] == "undercut"]
            mode = "match the cheapest" if self.mode == "match" else "undercut by 1p"
            lines = [f"[b #e8eefc]My listings[/]  [#8a93a6]{len(self.rows)} sell orders ·"
                     f" {len(undercut)} undercut · reprice mode:[/] [b #e3c75b]{mode}[/]", "",
                     f"[b #9fd8ff]  {'item':<30} {'rank':>4} {'qty':>4} {'mine':>6} {'lowest':>7}  status[/]"]
            for n, r in enumerate(self.rows):
                color = self.STATUS.get(r["status"], "")
                low = f"{r['lowestOther']}p" if r["lowestOther"] is not None else "-"
                what = r["status"]
                if r["status"] == "undercut":
                    what += f" by {r['undercutBy']}p → {listing.reprice(r, self.mode)}p"
                line = (f"{r['name'][:30]:<30} {r['rank'] if r['rank'] is not None else '':>4}"
                        f" {r['quantity'] or '':>4} {r['myPrice']:>5}p {low:>7}  [{color}]{what}[/]")
                lines.append(f"[reverse b #9fd8ff]▶[/] {line}" if n == self.pick else f"  {line}")
            if not self.rows:
                lines.append("[#5b6680]no sell orders on your account[/]")
            lines += ["", "[#8a93a6]↑↓ choose · [b]e[/b] edit price/qty · [b]h[/b] hide/show ·"
                          + (f" [b]y[/b] reprice {len(undercut)} undercut ·" if undercut else "")
                          + " [b]p[/b] match/undercut · [b]r[/b] refresh · Esc close[/]"]
        if self.note:
            lines += ["", self.note]
        self.query_one("#review-body", Static).update(markup("\n".join(lines)))

    def current(self):
        return self.rows[self.pick] if self.rows and 0 <= self.pick < len(self.rows) else None

    def action_move(self, step):
        focused = self.focused
        if isinstance(focused, Input):  # editing: ↑↓ cycle price presets / change quantity
            if focused.id == "edit-price" and self.presets:
                self.preset_i = (self.preset_i - step) % len(self.presets)  # ↑ next preset, ↓ previous
                self.use_preset(self.preset_i)
            elif focused.id == "edit-qty":
                try:
                    focused.value = str(max(1, int(focused.value or 1) - step))
                except ValueError:
                    focused.value = "1"
            return
        if self.rows:
            self.pick = (self.pick + step) % len(self.rows)
            self.draw()

    def show_presets(self):
        for n in range(4):
            b = self.query_one(f"#preset-{n}", Button)
            if n < len(self.presets):
                label, price = self.presets[n]
                b.label, b.display = f"{label} {price}p", True
            else:
                b.display = False

    def use_preset(self, n):
        if 0 <= n < len(self.presets):
            box = self.query_one("#edit-price", Input)
            box.value = str(self.presets[n][1])
            box.cursor_position = len(box.value)
            self.preset_i = n

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id and event.button.id.startswith("preset-"):
            self.use_preset(int(event.button.id.split("-")[1]))
            self.query_one("#edit-price", Input).focus()

    @work(exclusive=True, thread=True, group="sold")
    def fetch_sold(self, row):
        try:
            sold = listing.sold_for(row)
        except Exception:
            return
        if sold is not None and self.current() is row:
            self.presets = listing.presets(row, sold)
            self.app.call_from_thread(self.show_presets)

    def action_mode(self):
        self.mode = "undercut" if self.mode == "match" else "match"
        self.draw()

    def action_refresh(self):
        if not self.busy:
            self.note = ""
            self.load()

    # ---- edit / hide ----------------------------------------------------
    def action_edit(self):
        r = self.current()
        if not r or self.busy:
            return
        price, qty = self.query_one("#edit-price", Input), self.query_one("#edit-qty", Input)
        price.value, qty.value = str(r["myPrice"]), str(r["quantity"] or 1)
        for box in (price, qty):
            box.disabled = False
        self.presets, self.preset_i = listing.presets(r), -1
        self.show_presets()
        self.fetch_sold(r)  # adds "Sold 90d" when it arrives
        self.query_one("#edit-form").display = True
        self.note = (f"[#e3c75b]editing {r['name']}: presets below or ↑↓ in the price box ·"
                     " Tab to quantity (↑↓ ±1) · Enter saves · Esc cancels[/]")
        self.draw()
        price.focus()

    def close_form(self):
        self.query_one("#edit-form").display = False
        for box in self.query("#edit-form Input"):
            box.disabled = True
        self.set_focus(None)

    def on_input_changed(self, event: Input.Changed):
        event.stop()

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        r = self.current()
        try:
            price = int(self.query_one("#edit-price", Input).value)
            qty = int(self.query_one("#edit-qty", Input).value)
            assert price >= 1 and qty >= 1
        except (ValueError, AssertionError):
            self.note = "[#ff6b6b]price and quantity must be whole numbers, at least 1[/]"
            self.draw()
            return
        self.close_form()
        self.change(r, f"{r['name']}: {r['myPrice']}p ×{r['quantity']} → {price}p ×{qty}",
                    platinum=price, quantity=qty)

    def action_hide(self):
        r = self.current()
        if r and not self.busy:
            show = not r.get("visible", True)
            self.change(r, f"{r['name']}: {'shown' if show else 'hidden'}", visible=show)

    @work(exclusive=True, thread=True)
    def change(self, r, what, **fields):
        self.busy = True
        try:
            listing.edit_order(r["id"], **fields)
            note = f"[#3ddc84]✓ {what}[/]"
            err = None
            if fields.get("visible") is not False:  # posting / showing: be in game for buyers
                note += f"  [#8a93a6]{go_ingame()}[/]"
        except Exception as e:
            err = str(e) or type(e).__name__
            note = f"[#ff6b6b]✗ {what}: {err}[/]"
        listing.log({"name": r["name"], "order": {"edit": r["id"], **fields}}, err)
        self.busy, self.note = False, note
        self.load()

    def action_close(self):
        if self.query_one("#edit-form").display:
            self.close_form()
            self.note = ""
            self.draw()
        else:
            self.dismiss()

    # ---- reprice undercut -------------------------------------------------
    def action_reprice(self):
        todo = [r for r in self.rows if r["status"] == "undercut"]
        if self.busy or not todo:
            if not todo:
                self.notify("nothing undercut right now")
            return
        self.busy = True
        self.reprice_all(todo)

    @work(exclusive=True, thread=True)
    def reprice_all(self, todo):
        results = []
        for r in todo:
            price = listing.reprice(r, self.mode)
            try:
                listing.apply_reprice(r, price)
                results.append(f"[#3ddc84]✓[/] {r['name']}: {r['myPrice']}p → {price}p")
                err = None
            except Exception as e:
                err = str(e) or type(e).__name__
                results.append(f"[#ff6b6b]✗ {r['name']}: {err}[/]")
            listing.log({"name": r["name"], "order": {"reprice": r["id"], "platinum": price}}, err)
            time.sleep(0.4)
        if any("✓" in x for x in results):
            results.append(f"[#8a93a6]{go_ingame()}[/]")
        self.busy, self.note = False, "\n".join(results)
        self.load()


class ApiKeyScreen(ModalScreen):
    """Paste the Claude API key for the build expert. Saved to data/anthropic-key, then checked."""
    CSS = ReviewScreen.CSS.replace("ReviewScreen", "ApiKeyScreen") + """
    #key { margin: 1 0 0 0; border: tall #e3c75b; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Close", priority=True)]
    AUTO_FOCUS = "#key"

    def compose(self) -> ComposeResult:
        with Vertical(id="review"):
            yield Static(id="review-body")
            yield Input(placeholder="sk-ant-...  (enter to save · esc close)", password=True, id="key")

    def on_mount(self):
        from buildagent import llm
        where = llm.key_status()
        lines = ["[b #e8eefc]Claude API key[/] [#8a93a6]for the build expert[/]", ""]
        if where == "env":
            lines.append("[#e3c75b]ANTHROPIC_API_KEY is set in your shell: it wins over a saved key.[/]")
        elif where == "file":
            lines.append("[#3ddc84]a key is saved[/] [#8a93a6](paste a new one to replace it)[/]")
        else:
            lines.append("[#ff6b6b]no key yet[/]")
        lines += ["", "[#8a93a6]Get one at console.anthropic.com → API keys. It's saved in "
                      "data/anthropic-key (git-ignored, readable only by you) and never shown.[/]"]
        self.draw(lines)

    def draw(self, lines):
        if self.is_attached:  # also called from the check thread, after esc maybe
            self.query_one("#review-body", Static).update(markup("\n".join(lines)))

    def on_input_submitted(self, event):
        event.stop()  # the key must never reach another screen
        key = event.value.strip()
        event.input.value = ""
        if key:
            self.save(key)

    @work(exclusive=True, thread=True)
    def save(self, key):
        from buildagent import llm
        self.app.call_from_thread(self.draw, ["[#8a93a6]saving and checking the key…[/]"])
        try:
            llm.save_key(key)
            llm.check_key()
            from buildagent import agent
            self.app.call_from_thread(self.draw, ["[#3ddc84]✓ key works[/]",
                                                  "[#8a93a6]checking every request the agent sends…[/]"])
            bad = agent.preflight()
            lines = ["[#3ddc84]✓ key saved and working[/]"]
            lines += [f"[#ff6b6b]✗ {name}: {err[:200]}[/]" for name, err in bad] or \
                     ["[#3ddc84]✓ every request the agent sends is accepted[/]"]
            lines += ["", "[b]esc[/] back to the build expert"]
        except Exception as e:
            lines = [f"[#ff6b6b]✗ {type(e).__name__}: {str(e)[:160]}[/]", "",
                     "[#8a93a6]The key is saved anyway; paste another to replace it.[/]"]
        self.app.call_from_thread(self.draw, lines)


class BuildListScreen(ModalScreen):
    """Past builds, newest first. Enter opens one (and its conversation, to keep tweaking it)."""
    CSS = """
    BuildListScreen { align: center middle; background: #0b0f17 70%; }
    #builds { width: 110; height: 70%; border: round #3ddc84; background: #0f1522; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Close", priority=True)]

    def __init__(self, builds):
        super().__init__()
        self.builds = builds

    def compose(self) -> ComposeResult:
        from textual.widgets import OptionList
        rows = [f"{b['time'] or '?':16}  {b['item'][:24]:24}  {('$%.2f' % b['usd']) if b['usd'] is not None else '':>6}"
                f"  {b['query'][:50]}" for b in self.builds] or ["no saved builds yet"]
        yield OptionList(*rows, id="builds")

    def on_option_list_option_selected(self, event):
        self.dismiss(self.builds[event.option_index] if self.builds else None)


POLARITY_MARK = {"madurai": "V", "vazarin": "D", "naramon": "—", "zenurik": "=", "unairu": "Ʊ",
                 "penjaga": "Ψ", "umbra": "Ω", "any": "✱", "aura": "✱"}


ELEMENT_COLOR = {"Heat": "#ff8c42", "Cold": "#7fd8ff", "Electricity": "#c792ea", "Toxin": "#8be04e",
                 "Viral": "#e06c9f", "Corrosive": "#c3e88d", "Gas": "#9ccc65", "Magnetic": "#82aaff",
                 "Radiation": "#ffcb6b", "Blast": "#f78c6c"}


def element_tag(name):
    return f"[{ELEMENT_COLOR.get(name, '#e8eefc')}]{name}[/]"


def elements_line(result):
    return " + ".join(element_tag(e["type"]) for e in result or []) or "[#5b6680]none[/]"


def pol_mark(pol):
    return POLARITY_MARK.get(pol or "", "·")


class SlotGrid(Vertical):
    """One build drawn like the in-game mod screen: aura / exilus, 8 slots, arcanes.
    View only: you copy it into the game yourself. Slots that differ from what
    you have equipped now are yellow and say what was there."""
    DEFAULT_CSS = """
    SlotGrid { height: auto; margin: 0 0 1 0; }
    SlotGrid .grid-head { height: auto; }
    SlotGrid .grid-top { height: 5; }
    SlotGrid .grid-top .spacer { width: 1fr; }
    SlotGrid .grid-top .slot { width: 30; }
    SlotGrid Grid { grid-size: 4; grid-gutter: 0 1; height: 10; }
    SlotGrid .slot { height: 5; border: round #3a4255; padding: 0 1; }
    SlotGrid .slot.same { border: round #3ddc84; }
    SlotGrid .slot.change { border: round #e3c75b; }
    SlotGrid .slot.empty { color: #5b6680; }
    SlotGrid .grid-foot { height: auto; color: #8a93a6; }
    """

    def __init__(self, build, check, current=None, gaps=None):
        super().__init__()
        self.build, self.check = build, check or {}
        self.current = {str(m["slot"]): m for m in (current or {}).get("mods") or []}
        self.current_arcanes = (current or {}).get("arcanes") or []
        self.current_check = (current or {}).get("check")
        self.has_current = current is not None
        self.gaps = {}
        for g in (gaps or []) + (self.check.get("gaps") or []):
            self.gaps.setdefault(g["name"], {}).update(g)

    def cell(self, key, title):
        m = (self.check.get("layout") or {}).get(key)
        slot_pol = (self.check.get("slots") or {}).get(key)
        head = f"{title} {pol_mark(slot_pol)}" if slot_pol else title
        was = self.current.get(key)
        if not m:
            body = "[#5b6680]empty[/]"
            if was:
                body += f"\n[#e3c75b]▲ take off {was['name'][:22]}[/]"
            w = Static(markup(body), classes="slot empty" + (" change" if was else ""))
            w.border_title = head
            return w
        g = self.gaps.get(m["name"], {})
        missing = g.get("kind") in ("mod", "arcane")
        name = f"[b{' #ff6b6b' if missing else ''}]{m['name'][:28]}[/]"
        rank = f"[#ff9f43]r{m['rank']}[/]" if g.get("kind") == "rank_up" else f"r{m['rank']}"
        cost = f"[#8a93a6]adds[/] {-m['drain']}" if m["drain"] < 0 else f"[#8a93a6]cost[/] {m['drain']}"
        notes = []  # third line: what to do, most important first
        changed = self.has_current and (not was or was["name"] != m["name"])
        if changed:
            notes.append(f"[#e3c75b]▲ was {was['name'][:16]}[/]" if was else "[#e3c75b]▲ was empty[/]")
        elif self.has_current and was and was.get("rank", m["rank"]) != m["rank"]:
            notes.append(f"[#e3c75b]▲ r{was.get('rank')}→r{m['rank']}[/]")
            changed = True
        if missing:
            notes.append(f"[#ff6b6b]✗{g['price']}p[/]" if g.get("price") else "[#ff6b6b]✗farm[/]")
        elif g.get("kind") == "rank_up":
            notes.append(f"[#ff9f43]↑r{g['have']}[/]")
        if key in (self.check.get("forma") or {}):
            notes.append(f"[#9fd8ff]forma→{pol_mark(self.check['forma'][key])}[/]")
        elem = " ".join(element_tag(e) for e in m.get("elements") or [])
        lines = [name, f"{rank}  {pol_mark(m.get('modPol'))}  {cost}" + (f"  {elem}" if elem else ""),
                 " ".join(notes)]
        w = Static(markup("\n".join(lines)),
                   classes="slot " + ("change" if changed else "same" if self.has_current else ""))
        w.border_title = head
        return w

    def compose(self) -> ComposeResult:
        from textual.containers import Grid
        c, kind = self.check, self.check.get("kind")
        stats = c.get("stats")
        head = f"[b #e8eefc]{self.build.get('title', 'Build')}[/]   [#8a93a6]capacity[/] {c.get('used', '?')}/{c.get('capacity', '?')}"
        if stats:
            head += "   " + "  ".join(f"[#8a93a6]{k}[/] {round(stats[v])}%" for k, v in (
                ("STR", "strength"), ("DUR", "duration"), ("RNG", "range"), ("EFF", "efficiency")))
        if c.get("violations"):
            head += f"\n[#ff6b6b]still has problems: {'; '.join(c['violations'])[:160]}[/]"
        yield Static(markup(head), classes="grid-head")
        with Horizontal(classes="grid-top"):
            if kind in ("Warframes", "Melee"):
                yield self.cell("aura", "AURA" if kind == "Warframes" else "STANCE")
            yield Static(classes="spacer")
            yield self.cell("exilus", "EXILUS")
        with Grid():
            for i in range(8):
                yield self.cell(str(i), str(i + 1))
        arcanes = self.build.get("arcanes") or []
        had = set((self.current_arcanes or []))
        def chip(a):
            if self.gaps.get(a, {}).get("kind") == "arcane":
                return f"[reverse #ff6b6b] {a} ✗ [/]"
            if self.has_current and a not in had:
                return f"[reverse #e3c75b] {a} ▲ [/]"
            return f"[reverse #3ddc84] {a} [/]"
        foot = "[#8a93a6]ARCANES[/]  " + ("  ".join(chip(a) for a in arcanes) or "[#5b6680]none[/]")
        if "elements" in c:  # weapons: what the slot order makes, vs what you run now
            foot += "\n[#8a93a6]ELEMENTS[/]  " + elements_line(c["elements"]) + "  [#5b6680](in slot order)[/]"
            was = (self.current_check or {}).get("elements")
            if self.has_current and was is not None and [e["type"] for e in was] != [e["type"] for e in c["elements"]]:
                foot += f"   [#e3c75b]▲ was[/] {elements_line(was)}"
        extras = []
        if self.build.get("helminth"):
            extras.append(f"helminth: {self.build['helminth']}")
        if self.build.get("shards"):
            extras.append(f"shards: {', '.join(self.build['shards'])}")
        if self.build.get("reactor"):
            extras.append("needs a reactor/catalyst")
        yield Static(markup(foot + ("\n[#8a93a6]" + " · ".join(extras) + "[/]" if extras else "")),
                     classes="grid-foot")


class BuildScreen(ModalScreen):
    """Build expert. Each question runs as a background job (buildagent/jobs.py), so
    closing this screen or quitting the TUI never loses a build; this screen follows it."""
    CSS = """
    BuildScreen { align: center middle; background: #0b0f17 70%; }
    #build { width: 120; height: 92%; border: round #3ddc84; background: #0f1522; padding: 0 1; }
    #build-view, #build-out, #build-slots { height: 1fr; }
    #build-status { height: 1; color: #8a93a6; }
    #build-opts { height: 1; color: #5b6680; }
    #build-ask { border: tall #e3c75b; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Close", priority=True),
                Binding("ctrl+n", "new", "New build", priority=True),
                Binding("ctrl+e", "effort", "Effort", priority=True),
                Binding("ctrl+r", "research", "Research", priority=True),
                Binding("ctrl+x", "cancel", "Cancel build", priority=True),
                Binding("ctrl+u", "resume", "Finish stopped build", priority=True),
                Binding("ctrl+b", "cart", "Missing to cart", priority=True),
                Binding("ctrl+g", "view", "Slots / text", priority=True),
                Binding("ctrl+o", "past", "Past builds", priority=True),
                Binding("ctrl+k", "key", "API key", priority=True)]
    AUTO_FOCUS = "#build-ask"
    HELP = ("Ask for a build, e.g. **saryn prime steel path** or **kuva bramma for netracells**.\n\n"
            "It reads your inventory, researches the current meta (guides, forums, wiki, "
            "Overframe), and checks every build against capacity, polarities and slot rules. "
            "Follow up to tweak it (*swap Blind Rage for something cheaper*).\n\n"
            "Builds run in the background: close this window or quit plat-scout and it keeps "
            "going; you get a notification when it's ready.\n\n"
            "- **ctrl+e** effort (how hard the build step thinks) · **ctrl+r** web research on/off\n"
            "- **ctrl+x** cancel the running build · **ctrl+u** finish a stopped one where it left off\n"
            "- **ctrl+b** add what the build is missing to the BUY tab cart · **ctrl+g** slot diagram / text\n"
            "- **ctrl+o** past builds · **ctrl+n** new conversation · **ctrl+k** API key")

    def __init__(self):
        super().__init__()
        self.thread, self.state, self.job = None, None, None
        opts = alerts.settings().get("build") or {}
        self.effort = opts.get("effort") if opts.get("effort") in ("low", "medium", "high", "xhigh") else "high"
        self.research = opts.get("research", True) is not False
        self.view = "text" if opts.get("view") == "text" else "slots"
        self.has_slots = False

    def card(self, md, state=None):
        """Show a build: the slot diagrams (default) or the text card (ctrl+g)."""
        self.query_one("#build-md").update(md)
        slots = self.query_one("#build-slots")
        slots.remove_children()
        checks = (state or {}).get("checks") or []
        builds = ((state or {}).get("builds") or {}).get("builds") or []
        self.has_slots = bool(checks and all(c.get("layout") is not None for c in checks))
        if self.has_slots:
            if state.get("inventoryDate") and state.get("current") is not None:
                slots.mount(Static(markup(f"[#e3c75b]yellow[/] [#5b6680]change ·[/] [#3ddc84]green[/] "
                                          f"[#5b6680]keep ·[/] [#ff6b6b]red[/] [#5b6680]don't own · ↑ rank up ·"
                                          f" vs your build of {state['inventoryDate']} (u updates) · ctrl+g text[/]")))
            else:
                slots.mount(Static(markup("[#5b6680]you don't own this yet: nothing to compare · "
                                          "red = you don't own it · ctrl+g text[/]")))
            for b, c in zip(builds, checks):
                slots.mount(SlotGrid(b, c, state.get("current"), state.get("gaps")))
        show = "build-slots" if self.has_slots and self.view == "slots" else "build-out"
        self.query_one("#build-view").current = show

    def action_view(self):
        if not getattr(self, "has_slots", False):
            self.status("[#8a93a6]no slot diagram for this one (builds made before it existed)[/]")
            return
        self.view = "text" if self.view == "slots" else "slots"
        self.query_one("#build-view").current = "build-slots" if self.view == "slots" else "build-out"
        self.save_opts()

    @property
    def busy(self):
        return bool(self.job and self.job["status"] == "running")

    def compose(self) -> ComposeResult:
        from textual.containers import VerticalScroll
        from textual.widgets import ContentSwitcher, Markdown
        with Vertical(id="build"):
            with ContentSwitcher(initial="build-out", id="build-view"):
                with VerticalScroll(id="build-out"):
                    yield Markdown(self.HELP, id="build-md")
                yield VerticalScroll(id="build-slots")
            yield Static(id="build-status")
            yield Input(placeholder="what should I build?  (enter to ask · esc close, it keeps running)",
                        id="build-ask")
            yield Static(id="build-opts")

    def on_mount(self):
        from buildagent import jobs
        self.job = jobs.latest()
        if self.job:
            self.thread = self.job["thread"]
            self.follow(first=True)
        self.show_opts()
        if not self.has_key():
            self.status("[#ff6b6b]no Claude API key yet:[/] press [b]ctrl+k[/] to set it")
        self.set_interval(1, self.follow)

    # ---- following the background job ------------------------------------
    def follow(self, first=False):
        """Called every second: progress while it runs, the card when it's done."""
        from buildagent import jobs
        if not self.job:
            return
        before = self.job["status"]
        job = jobs.get(self.job["id"]) or self.job
        self.job = job
        st = job["status"]
        if st == "running":
            note = (jobs.tail(job["id"]) or ["starting"])[-1]
            self.status(f"[#3ddc84]⋯[/] [#8a93a6]{note[:110]}[/]   [#5b6680]ctrl+x cancel[/]")
            if first:
                self.card(f"Building **{job['query']}**…\n\n"
                                                   "You can close this window or quit plat-scout: "
                                                   "it keeps going and you get a notification.")
            return
        if not first and st == before:
            return
        self.show_opts()
        if st == "done":
            self.show_saved(job)
            jobs.mark_seen(job["id"])
        elif st == "failed":
            self.status(f"[#ff6b6b]failed[/] [#8a93a6]· ctrl+u tries again from where it stopped[/]")
            self.card(f"## That didn't work\n\n**{job['query']}**\n\n```\n{job['error']}\n```")
            jobs.mark_seen(job["id"])
        elif st in ("stopped", "cancelled"):
            why = "cancelled" if st == "cancelled" else "stopped (plat-scout or the computer quit under it)"
            self.status(f"[#e3c75b]{why}:[/] [#8a93a6]{job['query'][:50]} · ctrl+u finishes it, keeping "
                        f"what was already researched[/]")
            jobs.mark_seen(job["id"])

    def show_saved(self, job):
        try:
            saved = Path(job["saved"])
            self.state = json.loads(saved.read_text())
            self.card(saved.with_suffix(".md").read_text(), self.state)
        except (OSError, TypeError, ValueError):
            self.state = None
        missing = sum(1 for g in (self.state or {}).get("gaps") or [] if g.get("slug"))
        usd = f"~${job['usd']:.2f} · " if job.get("usd") is not None else ""
        self.status(f"[#3ddc84]done[/] [#8a93a6]{usd}saved in data/builds/ · "
                    + (f"ctrl+b adds the {missing} missing to the cart · " if missing else "")
                    + "type to follow up[/]")

    # ---- options ------------------------------------------------------------
    @staticmethod
    def has_key():
        from buildagent import llm
        return llm.key_status() is not None

    def show_opts(self):
        from buildagent import agent
        follow = self.thread is not None
        lo, hi = agent.estimate(self.effort, self.research, follow)
        research = "follow-up: reuses research" if follow and self.research else \
            f"research {'on' if self.research else 'off'}"
        self.query_one("#build-opts", Static).update(markup(
            f"effort [b]{self.effort}[/] (ctrl+e) · {research} (ctrl+r) · next ask ~${lo:.2f}–{hi:.2f}"
            f" · ctrl+o past · ctrl+b missing → cart · ctrl+k key"))

    def save_opts(self):
        s = alerts.settings()
        s["build"] = {"effort": self.effort, "research": self.research, "view": self.view}
        alerts.save_settings(s)
        self.show_opts()

    def status(self, text):
        self.query_one("#build-status", Static).update(markup(text))

    def action_new(self):
        if not self.busy:
            self.thread, self.state, self.job = None, None, None
            self.card(self.HELP)
            self.status("[#8a93a6]new conversation[/]")
            self.show_opts()

    def action_effort(self):
        levels = ("low", "medium", "high", "xhigh")
        self.effort = levels[(levels.index(self.effort) + 1) % len(levels)]
        self.save_opts()

    def action_research(self):
        self.research = not self.research
        self.save_opts()

    def action_key(self):
        self.app.push_screen(ApiKeyScreen(), lambda _: self.on_key_closed())

    def on_key_closed(self):
        if self.has_key() and not self.busy:
            self.status("[#3ddc84]key set[/] [#8a93a6]· ask away[/]")

    # ---- jobs -----------------------------------------------------------------
    def action_cancel(self):
        from buildagent import jobs
        if not self.busy:
            self.status("[#8a93a6]no build is running[/]")
            return
        jobs.cancel(self.job["id"])
        self.job = jobs.get(self.job["id"])
        self.status("[#e3c75b]cancelled[/] [#8a93a6]· ctrl+u finishes it later, keeping what was "
                    "already researched[/]")

    def action_resume(self):
        from buildagent import jobs
        if self.busy or not self.job or self.job["status"] not in ("stopped", "cancelled", "failed"):
            self.status("[#8a93a6]nothing to finish: ctrl+u picks up a cancelled or stopped build[/]")
            return
        if not self.has_key():
            self.status("[#ff6b6b]no Claude API key yet:[/] press [b]ctrl+k[/] to set it")
            return
        self.job = jobs.start(self.job["query"], thread=self.job["thread"], resume=True)
        self.follow(first=True)

    def on_input_submitted(self, event):
        from buildagent import jobs
        query = event.value.strip()
        if not query:
            return
        if self.busy:
            self.status("[#e3c75b]one build at a time:[/] [#8a93a6]ctrl+x cancels the running one[/]")
            return
        if not self.has_key():
            self.status("[#ff6b6b]no Claude API key yet:[/] press [b]ctrl+k[/] to set it")
            return
        event.input.value = ""
        self.job = jobs.start(query, thread=self.thread, effort=self.effort, no_research=not self.research)
        self.thread = self.job["thread"]
        self.follow(first=True)

    # ---- cart / history ---------------------------------------------------------
    def action_cart(self):
        if self.busy or not self.state:
            self.status("[#8a93a6]ask for a build first, then ctrl+b adds what it's missing[/]")
            return
        from buildagent import agent
        added = agent.add_gaps_to_cart(self.state)
        if not added:
            self.status("[#3ddc84]nothing to buy:[/] [#8a93a6]you own every tradable mod and arcane it uses[/]")
            return
        self.status(f"[#3ddc84]added {len(added)} to the BUY tab:[/] [#8a93a6]{', '.join(added)[:100]}[/]")
        load = getattr(self.app, "load_if_buy", None)
        if load:
            load()

    def action_past(self):
        if self.busy:
            return
        from buildagent import agent
        self.app.push_screen(BuildListScreen(agent.past_builds()), self.open_build)

    def open_build(self, b):
        if not b:
            return
        try:
            self.state = json.loads(b["md"].with_suffix(".json").read_text())
            self.card(b["md"].read_text(), self.state)
        except (OSError, ValueError) as e:
            self.status(f"[#ff6b6b]{e}[/]")
            return
        self.thread, self.job = b["thread"], None
        self.status(f"[#3ddc84]{b['item']}[/] [#8a93a6]from {b['time']} · "
                    + ("type to keep tweaking it[/]" if b["thread"] else "saved without its conversation: "
                       "a question starts a new one[/]"))
        self.show_opts()


class PlatScout(App):
    TITLE = "plat-scout"
    CSS = """
    Screen { background: #0b0f17; }
    #top { height: 17; padding: 1 2 0 2; }
    #art { width: 36; }
    #headline { width: 1fr; padding: 4 0 0 2; }
    #search { display: none; margin: 0 2; border: tall #3ddc84; }
    #search.shown { display: block; }
    #body { height: 1fr; padding: 0 1; }
    DataTable { width: 3fr; border: round #2a3550; background: #0b0f17; }
    DataTable:focus { border: round #9fd8ff; }
    DataTable > .datatable--header { background: #141b2b; color: #9fd8ff; text-style: bold; }
    DataTable > .datatable--cursor { background: #1f6f4a; color: #ffffff; }
    #side { width: 44; }
    #buy-buttons { height: auto; display: none; }
    #buy-buttons Horizontal { height: auto; }
    #buy-buttons Button { min-width: 9; width: 1fr; margin: 0 0 0 0; }
    #buy-copy { width: 100%; }
    #detail { height: 1fr; border: round #2a3550; padding: 1 2; }
    #scan { display: none; height: 3; margin: 0 2; padding: 0 1; border: round #3ddc84; }
    #scan.running { display: block; }
    #scan Horizontal { height: 1; }
    #scan ProgressBar { width: 52; }
    #scan Bar > .bar--bar { color: #3ddc84; }
    #scan Bar > .bar--indeterminate { color: #3ddc84; }
    #scan-label { width: 1fr; padding: 0 0 0 2; }
    """
    BINDINGS = [
        *[Binding(key, f"kind('{kind}')", kind.title(), show=False) for key, kind in TABS],
        # priority: the table would otherwise use left/right to scroll sideways
        Binding("left", "step_tab(-1)", "Prev tab", show=False, priority=True),
        Binding("right", "step_tab(1)", "Next tab", show=False, priority=True),
        Binding("v", "next_ranking", "Ranking"),
        Binding("c", "next_sort", "Sort"),
        Binding("C", "flip_sort", "Reverse sort", show=False),
        Binding("n", "add_sort", "Add sort level", show=False),
        Binding("r", "reset_sort", "Reset sort"),
        Binding("backspace", "pop_sort", "Remove sort level", show=False),
        Binding("f", "toggle_quick", "Sell-now only"),
        Binding("slash", "search", "Search"),
        Binding("o", "open", "Open market"),
        Binding("space", "toggle_select", "Select", show=False),
        Binding("l", "list_selected", "List on market"),
        Binding("L", "list_best", "List best N"),
        Binding("w", "watch", "My listings"),
        Binding("7", "builds", "Builds"),
        Binding("a", "buy_add", "Add to cart"),
        Binding("greater_than_sign", "buy_next", "Next seller"),
        Binding("less_than_sign", "buy_prev", "Prev seller", show=False),
        Binding("b", "buy_bought", "Bought"),
        Binding("delete", "buy_remove", "Remove from cart"),
        Binding("m", "toggle_mute", "Mute alerts", show=False),
        Binding("comma", "sounds", "Sounds"),
        Binding("s", "scan", "Scan tab"),
        Binding("S", "scan_all", "Scan all", show=False),
        Binding("u", "update_inventory", "Update inventory"),
        Binding("x", "stop_scan", "Stop scan", show=False),
        Binding("escape", "clear_search", "Clear", show=False),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self):
        super().__init__()
        self.kind, self.ranking, self.quick, self.search_text = "mods", "owned", False, ""
        self.rows, self.meta, self.mtime = [], {}, None
        self.proc = None  # running scan / fetch subprocess
        self.selected = set()  # (name, action) of rows marked with space
        self.sort_keys = []  # [(column index, descending)], first = primary
        self.rank_desc = True  # direction of the ranking order when no sort keys
        self.buy_sellers = {}  # (slug, rank, subtype) -> sellers, best first
        self.buy_loading = False
        self.game = None        # gamelog.LogWatcher while the game's log exists
        self.whispers = []      # [(name, time)] of people who whispered you first, newest first
        self.no_answer_alerted = set()

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            yield Static(build_logo(), id="art")
            yield Static(id="headline")
        with Vertical(id="scan"):
            with Horizontal():
                yield ProgressBar(id="scan-bar", show_eta=False)
                yield Static(id="scan-label")
        yield Input(placeholder="filter by name…  (esc to clear)", id="search")
        with Horizontal(id="body"):
            yield DataTable(id="table", cursor_type="row", zebra_stripes=True)
            with Vertical(id="side"):
                yield Static(id="detail")
                with Vertical(id="buy-buttons"):
                    yield Button("Copy whisper  (Enter)", id="buy-copy", variant="success")
                    with Horizontal():
                        yield Button("< Prev", id="buy-prev")
                        yield Button("Next >", id="buy-next", variant="primary")
                        yield Button("Bought", id="buy-bought")
                        yield Button("Remove", id="buy-remove", variant="error")
        yield Footer()

    def on_mount(self):
        self.columns_for = None
        self.load()
        self.query_one(DataTable).focus()  # otherwise the hidden search box grabs keys
        self.set_interval(3, self.reload_if_changed)  # follows a running scan
        self.set_interval(3, self.watch_build)  # background builds: headline + "ready" alert
        self.game = gamelog.LogWatcher()
        self.set_interval(1.5, self.poll_game_log)  # whispers, invites, trades

    # ---- data -------------------------------------------------------------
    def path(self):
        if self.kind == "buy":
            return buying.CART
        if self.kind in SPECIAL:
            return DATA / SPECIAL[self.kind][0]
        return DATA / (KINDS[self.kind] + RANKINGS[self.ranking][0])

    def field(self):
        return "score" if self.kind in SPECIAL or self.kind == "buy" else RANKINGS[self.ranking][1]

    def load(self):
        self.query_one("#buy-buttons").display = self.kind == "buy"
        if self.kind == "buy":
            self.meta = self.buy_meta()
            try:
                self.mtime = buying.CART.stat().st_mtime
            except OSError:
                self.mtime = None
            self.refresh_view()
            self.fetch_missing_sellers()
            return
        p = self.path()
        try:
            self.meta = json.loads(p.read_text())
            self.mtime = p.stat().st_mtime
        except (OSError, ValueError):
            self.meta, self.mtime = {}, None
        self.refresh_view()

    build_running = False

    def watch_build(self):
        """A background build finished while its screen wasn't open: say so once."""
        try:
            from buildagent import jobs
            job = jobs.latest()
        except Exception:
            return
        running = bool(job and job["status"] == "running")
        if running != self.build_running:
            self.build_running = running
            self.draw_headline()
        if not job or running or job.get("seen") or isinstance(self.screen, BuildScreen):
            return
        jobs.mark_seen(job["id"])
        if job["status"] == "done":
            self.game_alert("done", f"build ready: {job.get('item') or job['query']}", "press 7")
        elif job["status"] in ("failed", "stopped"):
            self.notify(f"build {job['status']}: {job['query'][:40]} · press 7, ctrl+u finishes it",
                        severity="warning", timeout=12)

    def action_quit(self):
        try:
            from buildagent import jobs
            job = jobs.running()
        except Exception:
            job = None
        self.exit(message=f"build still running in the background: {job['query']} "
                          "(plat-scout tui → 7 to see it)" if job else None)

    def reload_if_changed(self):
        try:
            if self.path().stat().st_mtime != self.mtime:
                self.load()
        except OSError:
            pass

    # ---- buying -----------------------------------------------------------
    @staticmethod
    def buy_key(e):
        return (e["slug"], e.get("rank"), e.get("subtype"))

    def buy_meta(self):
        """Cart entries as table rows, each with its current seller."""
        rows = []
        cart = buying.load_cart()
        for n, e in enumerate(cart):
            found = self.buy_sellers.get(self.buy_key(e))
            row = {"id": "|".join(map(str, self.buy_key(e))), "buyRow": True, "entry": n,
                   "name": buying.item_label(e), "qty": e["qty"], "maxPrice": e.get("maxPrice"),
                   "score": 0, "lowestPrice": None, "seller": "", "rep": "", "status": "",
                   "sellerPos": "", "sellers": [], "url": f"https://warframe.market/items/{e['slug']}"}
            if found is None:
                row["action"] = "looking for sellers…"
            else:
                ok = [x for x in found if not e.get("maxPrice") or x["price"] <= e["maxPrice"]]
                if not ok:
                    row["action"] = "no seller online" + (f" at ≤{e['maxPrice']}p" if e.get("maxPrice") else "")
                else:
                    i = min(e.get("sellerIndex", 0), len(ok) - 1)
                    cur = ok[i]
                    row.update({"sellers": ok, "index": i, "current": cur, "lowestPrice": cur["price"],
                                "score": cur["price"] * e["qty"], "seller": cur["name"],
                                "rep": cur["reputation"], "status": cur["status"],
                                "sellerPos": f"{i + 1}/{len(ok)}", "whisper": buying.whisper(cur, e),
                                "action": "Enter: copy whisper", "state": "ready"})
            who = e.get("whisperedTo")
            if who:  # the game log says you whispered someone about this
                mins = int((time.time() - e.get("whisperedAt", time.time())) // 60)
                if e.get("answered"):
                    row.update(action=f"{who} answered: accept the invite / trade", state="answered")
                elif mins >= buying.NO_ANSWER_MIN:
                    row.update(action=f"no answer from {who} in {mins} min: press > for the next",
                               state="no-answer")
                else:
                    row.update(action=f"whispered {who} {mins}m ago, waiting…", state="waiting")
            rows.append(row)
        return {"candidates": rows, "progress": f"{len(cart)} item(s) in cart",
                "updated": time.strftime("%H:%M:%S")}

    def fetch_missing_sellers(self, force=False):
        if self.buy_loading:
            return
        keys = [self.buy_key(e) for e in buying.load_cart()]
        todo = [k for k in dict.fromkeys(keys) if force or k not in self.buy_sellers]
        if todo:
            self.buy_loading = True
            self.sellers_worker(todo)

    @work(thread=True, group="buy")
    def sellers_worker(self, keys):
        import prices
        try:
            for k in keys:
                try:
                    self.buy_sellers[k] = buying.sellers(*k)
                except Exception as e:  # keep going; show the problem on that row
                    self.buy_sellers[k] = []
                    self.call_from_thread(self.notify, f"{k[0]}: {e}", severity="error")
                if self.kind == "buy":
                    self.call_from_thread(self.load_if_buy)
                time.sleep(prices.DELAY)
        finally:
            self.buy_loading = False

    def load_if_buy(self):
        if self.kind == "buy":
            self.meta = self.buy_meta()
            self.refresh_view()

    # ---- game log -----------------------------------------------------------
    def poll_game_log(self):
        try:
            events = self.game.poll()
        except Exception:
            return
        for e in events:
            try:
                self.on_game_event(e)
            except Exception as err:  # a weird log line must never crash the TUI
                self.notify(f"game log: {err}", severity="warning")
        self.check_no_answer()

    def game_alert(self, kind, title, body="", who=None):
        if alerts.alert(kind, title, body, who=who) == "failed":
            self.bell()  # no sound player: at least the terminal bell
        self.notify(title + (f" — {body}" if body else ""), timeout=12)

    def on_game_event(self, e):
        kind, name, changed = e["kind"], e["name"], False
        cart = buying.load_cart()
        if kind == "whisper_sent":
            m = re.search(r'I want to buy: (?:\d+ x )?"(.+?)"', e.get("text", ""))
            for entry in cart:
                if m and buying.item_label(entry).lower() == m[1].lower():
                    entry.update(whisperedTo=name, whisperedAt=e["time"], answered=False)
                    changed = True
        elif kind in ("invite", "trade_request", "whisper_received"):
            waiting = [x for x in cart if (x.get("whisperedTo") or "").lower() == (name or "").lower()
                       and not x.get("answered")]
            how = {"invite": "invited you", "trade_request": "wants to trade",
                   "whisper_received": "whispered you"}[kind]
            if waiting:
                for x in waiting:
                    x["answered"] = True
                changed = True
                self.game_alert("message", f"{name} answered", f"{how} — {waiting[0]['name']}", who=name)
            elif kind == "whisper_received":
                self.whispers = [(name, e["time"])] + [w for w in self.whispers if w[0] != name][:2]
                self.game_alert("message", f"{name} whispered you", "probably about one of your listings",
                                who=name)
            elif kind == "trade_request":
                self.game_alert("message", f"{name} wants to trade with you", who=name)
        elif kind == "trade_done" and e.get("offer"):
            offer = e["offer"]
            paid, got = gamelog.platinum(offer["offered"]), gamelog.goods(offer["received"])
            earned, gave = gamelog.platinum(offer["received"]), gamelog.goods(offer["offered"])
            if got:  # bought something: tick it off the cart
                bought = []
                for item, qty in got:
                    # same name at several ranks: the one whispered to this seller first
                    same = [x for x in cart if x["qty"] > 0 and x["name"].lower() == item.lower()]
                    same.sort(key=lambda x: x.get("whisperedTo") != name)
                    if same:
                        x = same[0]
                        take = min(qty, x["qty"])
                        x["qty"] -= take
                        for k in ("whisperedTo", "whisperedAt", "answered"):
                            x.pop(k, None)
                        x["sellerIndex"] = 0
                        bought.append(f"{item} ×{take}")
                        changed = True
                cart = [x for x in cart if x["qty"] > 0]
                buying.record("purchases", {"time": e["time"], "from": name, "paid": paid, "items": got})
                self.game_alert("done", f"bought {', '.join(bought) or ', '.join(i for i, _ in got)}"
                                        f" from {name}", f"{paid}p")
            if gave and earned:  # sold something: offer to close the listing
                buying.record("sales", {"time": e["time"], "to": name, "earned": earned, "items": gave})
                self.game_alert("done", f"sold {', '.join(f'{i} ×{q}' for i, q in gave)} to {name}",
                                f"{earned}p")
                if listing.load_token():
                    self.push_screen(CloseSoldScreen(name, gave, earned))
        if changed:
            buying.save_cart(cart)
            self.load_if_buy()
        if kind in ("whisper_received",):
            self.draw_headline()

    def check_no_answer(self):
        now = time.time()
        for x in buying.load_cart():
            who, since = x.get("whisperedTo"), x.get("whisperedAt")
            if not who or x.get("answered") or not since:
                continue
            key = (x["slug"], who, since)
            if now - since >= buying.NO_ANSWER_MIN * 60 and key not in self.no_answer_alerted:
                self.no_answer_alerted.add(key)
                self.load_if_buy()  # the row turns orange; no sound on purpose

    def action_sounds(self):
        self.push_screen(SoundScreen(), lambda _: self.draw_headline())

    def action_toggle_mute(self):
        alerts.set_muted(not alerts.muted())
        self.notify("alerts muted" if alerts.muted() else "alerts on")
        self.draw_headline()

    def game_line(self):
        """'🔔 m · game log: watching · 💬 Gomhera 2m ago'"""
        bell = "🔕 muted" if alerts.muted() else "🔔"
        log = "game log: watching" if self.game and self.game.exists() else "game log not found"
        now = time.time()
        chats = " · ".join(f"💬 {n} {int((now - t) // 60)}m ago" for n, t in self.whispers)
        return (f"[#8a93a6]{bell} [#e3c75b]m[/] mute · [#e3c75b],[/] sounds · {log}[/]"
                + (f"  [b #c39bff]{chats}[/]" if chats else ""))

    def current_buy_row(self):
        table = self.query_one(DataTable)
        if self.kind == "buy" and self.rows and 0 <= table.cursor_row < len(self.rows):
            return self.rows[table.cursor_row]
        return None

    def edit_cart(self, row, change):
        cart = buying.load_cart()
        if row and 0 <= row["entry"] < len(cart):
            change(cart, cart[row["entry"]])
            buying.save_cart(cart)
            self.load_if_buy()

    def action_buy_add(self):
        def added(result):
            if result:
                buying.add(buying.load_cart(), result["item"], result["rank"], result["subtype"],
                           result["qty"], result["max"])
                self.notify(f"added {result['item']['name']} to the cart")
                self.load()
        self.push_screen(AddScreen(), added)

    def action_buy_copy(self):
        row = self.current_buy_row()
        if not row or not row.get("whisper"):
            self.notify("no seller to whisper yet", severity="warning")
            return
        if not buying.copy(row["whisper"]):
            self.copy_to_clipboard(row["whisper"])  # terminal clipboard (OSC 52)
        self.notify(f"copied — paste it in Warframe chat:\n{row['whisper']}", timeout=8)

    def step_seller(self, step):
        row = self.current_buy_row()
        if not row or not row.get("sellers"):
            return

        def move(cart, e):
            e["sellerIndex"] = (row["index"] + step) % len(row["sellers"])
            for k in ("whisperedTo", "whisperedAt", "answered"):
                e.pop(k, None)
        self.edit_cart(row, move)

    def action_buy_next(self):
        self.step_seller(1)

    def action_buy_prev(self):
        self.step_seller(-1)

    def action_buy_bought(self):
        row = self.current_buy_row()

        def bought(cart, e):
            e["qty"] -= 1
            e["sellerIndex"] = 0
            for k in ("whisperedTo", "whisperedAt", "answered"):
                e.pop(k, None)
            if e["qty"] <= 0:
                cart.remove(e)
        self.edit_cart(row, bought)

    def action_buy_remove(self):
        self.edit_cart(self.current_buy_row(), lambda cart, e: cart.remove(e))

    def on_button_pressed(self, event: Button.Pressed):
        action = {"buy-copy": self.action_buy_copy, "buy-next": self.action_buy_next,
                  "buy-prev": self.action_buy_prev, "buy-bought": self.action_buy_bought,
                  "buy-remove": self.action_buy_remove}.get(event.button.id)
        if action:
            action()

    def on_data_table_row_selected(self, event: DataTable.RowSelected):
        if self.kind == "buy":  # Enter on a cart row copies the whisper
            self.action_buy_copy()

    def visible(self):
        rows = self.meta.get("candidates", [])
        if self.quick:
            rows = [c for c in rows if not c["action"].startswith(NEEDS_WORK)]
        if self.search_text:
            rows = [c for c in rows if self.search_text.lower() in c["name"].lower()]
        return rows

    # ---- drawing ----------------------------------------------------------
    def refresh_view(self):
        field = self.field()
        table = self.query_one(DataTable)
        # remember which row the cursor is on and the scroll, to restore after redrawing
        old_rows = getattr(self, "rows", [])
        keep = None
        if old_rows and 0 <= table.cursor_row < len(old_rows):
            old = old_rows[table.cursor_row]
            keep = old.get("id") or (old["name"], old["action"])
        scroll_y = table.scroll_y

        ranked = self.visible()
        self.rank_of = {id(c): n for n, c in enumerate(ranked, 1)}
        self.rows = self.sorted_rows(ranked)
        layout = self.layout()
        headers = self.headers(layout)
        if self.columns_for != layout:  # different tab layout: rebuild the columns
            table.clear(columns=True)
            for i, label in enumerate(headers):
                table.add_column(label, key=f"c{i}")
            self.columns_for = layout
        else:  # same columns: only relabel (sort markers) so widths and scroll stay put
            table.clear()
            for col, label in zip(table.columns.values(), headers):
                col.label = Text(label)
        # % and colors are relative to the best row of the whole ranking, not just
        # what's visible, so filtering or searching doesn't change the numbers
        top = max((c.get(field) or 0 for c in self.meta.get("candidates", [])), default=1) or 1
        for i, c in enumerate(self.rows, 1):
            table.add_row(*(self.cell(c, f, field, top) for _, f in COLUMNS[layout]), key=str(i))
        self.draw_headline()
        index = next((i for i, c in enumerate(self.rows)
                      if (c.get("id") or (c["name"], c["action"])) == keep), None)
        if self.rows:
            # same row still here (re-sort, reload): stay put; otherwise start at the top
            table.scroll_to(y=scroll_y if index is not None else 0, animate=False)
            table.move_cursor(row=index or 0, animate=False, scroll=True)
        index = index or 0
        self.draw_detail(self.rows[index] if self.rows else None)

    @staticmethod
    def potential(c):
        """Plat from selling your copies: the owned ranking's number when there is
        one, otherwise lowest price x copies the market takes in a week."""
        if "potentialPlat" in c:
            return c["potentialPlat"]
        price, copies = c.get("expectedPrice", c.get("lowestPrice")), c.get("yourCopies")
        if price is None or not isinstance(copies, (int, float)):
            return None
        sellable = c.get("tradesPerDay", 0) * WEEK
        if c.get("bulk"):
            sellable = max(sellable, c.get("buyDemand", 0))
        return round(price * min(copies, sellable))

    def value(self, c, f):
        if f == "dayLabel":  # "1-2" sorts by its first day
            return c.get("dayFirst")
        if f == "trend":  # sorts by the price change
            return (c.get("trend") or {}).get("pricePct") if (c.get("trend") or {}).get("signal") else None
        if f == "score":
            return c.get(self.field())
        if f == "potential":
            return self.potential(c)
        return c.get(f)

    def cell(self, c, f, score_field, top):
        """One table cell for row c and field f."""
        if f == "#":
            sel = (c["name"], c["action"]) in self.selected
            return Text("●" if sel else str(self.rank_of[id(c)]),
                        style="bold #3ddc84" if sel else "#5b6680")
        if f == "name":
            return Text(c["name"], style="bold #e8eefc")
        if f == "action":
            if c.get("buyRow"):
                style = {"answered": "bold #3ddc84", "waiting": "#e3c75b", "no-answer": "bold #ff9f5a",
                         "ready": "#3ddc84"}.get(c.get("state"), "#8a93a6")
                return Text(c["action"], style=style)
            return Text(c["action"], style="#ff9f5a" if c["action"].startswith(NEEDS_WORK)
                        else "#3ddc84")
        if f == "trend":
            return trend_text(c.get("trend"))
        if f == "dayLabel":
            return Text(c.get("dayLabel", ""), style="bold #e3c75b" if c.get("dayFirst") == 1 else "",
                        justify="right")
        if f == "tax":
            return Text(f"{c.get('tax', 0):,}", style="#8a93a6", justify="right")
        v = self.value(c, f)
        if f == "score":
            heat = (v or 0) / top
            color = "#3ddc84" if heat > 0.5 else "#e3c75b" if heat > 0.15 else "#8a93a6"
            if self.layout() == "default":  # abstract score: show it relative to the best row
                pct = heat * 100
                label = f"{pct:.0f}%" if pct >= 1 or not v else "<1%"
                return Text(label, style=f"bold {color}", justify="right")
            return Text(f"{v or 0:,}", style=f"bold {color}", justify="right")
        if f in PLAT_FIELDS:
            return Text(f"{v:,}p" if v is not None else "-", style=FIELD_STYLE.get(f, ""),
                        justify="right")
        return Text("" if v is None else f"{v}", justify="right")

    def columns(self):
        return COLUMNS[self.layout()]

    def is_text(self, col):
        return self.columns()[col][1] in TEXT_FIELDS

    def sort_value(self, c, col):
        """Value of row c in table column col, for sorting."""
        field = self.columns()[col][1]
        v = self.value(c, field)
        if isinstance(v, str) and "/" in v and field == "yourCopies":  # sets: "2/4"
            have, need = v.split("/")
            v = int(have) / int(need)
        return v

    def sorted_rows(self, rows):
        if not self.sort_keys:
            return rows if self.rank_desc else rows[::-1]

        def compare(a, b):
            for col, desc in self.sort_keys:
                va, vb = self.sort_value(a, col), self.sort_value(b, col)
                if va is None or vb is None:  # rows without a value always go last
                    if va is None and vb is None:
                        continue
                    return 1 if va is None else -1
                if isinstance(va, str):
                    va, vb = va.lower(), str(vb).lower()
                if va != vb:
                    return (-1 if va > vb else 1) if desc else (-1 if va < vb else 1)
            return 0

        return sorted(rows, key=functools.cmp_to_key(compare))

    def headers(self, layout):
        """Column titles with sort markers, e.g. 'Price ↓1'. Every title keeps 3
        spare characters so adding a marker never changes column widths."""
        marks = {col: f" {'↓' if desc else '↑'}{n if len(self.sort_keys) > 1 else ''}"
                 for n, (col, desc) in enumerate(self.sort_keys, 1)}
        return tuple(name + marks.get(i, "").ljust(3) if i else name
                     for i, (name, _) in enumerate(COLUMNS[layout]))

    def sort_label(self):
        if not self.sort_keys:
            return "ranking order" + ("" if self.rank_desc else " (reversed)")
        names = [name for name, _ in self.columns()]
        return " › ".join(f"{names[col]} {'↓' if desc else '↑'}" for col, desc in self.sort_keys)

    def draw_headline(self):
        special = self.kind in SPECIAL
        label = SPECIAL[self.kind][1] if special else RANKINGS[self.ranking][2]
        tabs = "  ".join(f"[reverse b #9fd8ff] {key} {kind.upper()} [/]" if kind == self.kind
                         else f"[#e3c75b]{key}[/] [#5b6680]{kind.upper()}[/]" for key, kind in TABS) \
            + ("  [#e3c75b]7[/] [b #3ddc84]⚒ BUILDING[/]" if self.build_running else "  [#e3c75b]7[/] [#5b6680]BUILDS[/]")
        ranks = "[#e3c75b]v[/] " + "  ".join(
            f"[b #e3c75b]{name}[/]" if key == self.ranking else f"[#5b6680]{name}[/]"
            for key, name in self.rank_order())
        if self.kind == "buy":
            total = sum(c["score"] for c in self.rows)
            lines = [TITLE, "", tabs,
                     "[#5b6680]cart · cheapest in-game sellers first[/]"
                     f"   [#e3c75b]c[/] [#5b6680]sort:[/] [b #9fd8ff]{self.sort_label()}[/]",
                     ("[#8a93a6]cart is empty — press[/] [b #e3c75b]a[/] [#8a93a6]to add an item[/]"
                      if not self.rows else
                      f"[b #3ddc84]▲ ~{total:,}p[/] [#8a93a6]for {len(self.rows)} item(s) at the current sellers[/]"),
                     "[#e3c75b]a[/] add · [#e3c75b]Enter[/] copy whisper · [#e3c75b]>[/] next seller"
                     " · [#e3c75b]<[/] previous · [#e3c75b]b[/] bought · [#e3c75b]Del[/] remove"
                     " · [#e3c75b]s[/] refresh sellers",
                     self.game_line()]
            self.query_one("#headline", Static).update(markup("\n".join(lines)))
            return
        if not self.meta:
            status = f"[#ff6b6b]no data yet[/] — press [b]s[/] to scan {self.kind}"
        else:
            status = f"[#5b6680]{self.meta.get('progress', '')} · updated {self.meta.get('updated', '')}[/]"
        lines = [TITLE, "", tabs,
                 (f"[#5b6680]ranked by[/] [b #e3c75b]{label}[/]" if special else ranks)
                 + f"   [#e3c75b]c[/] [#5b6680]sort:[/] [b #9fd8ff]{self.sort_label()}[/]"
                 + ("  [#e3c75b]r[/] [#5b6680]reset[/]" if self.sort_keys or not self.rank_desc else "")
                 + ("   [b #3ddc84]● sell-now only[/]" if self.quick else ""),
                 status]
        worth = worth_line(self.kind) if self.kind not in SPECIAL else ""
        if worth:
            lines.append(worth)
        lines.append(self.game_line())
        if self.kind == "relics" and self.ranking == "crack":
            total = sum(c["score"] for c in self.rows)
            lines.append(f"[b #3ddc84]▲ ~{total:,}p[/] [#8a93a6]following the best action for every relic[/]")
        elif self.kind == "sets":
            done = sum(1 for c in self.rows if c.get("complete"))
            lines.append(f"[b #3ddc84]▲ {done}[/] [#8a93a6]complete set(s) ready to sell[/]")
        elif self.ranking == "ducats":
            total = sum(c["score"] for c in self.rows)
            safe = sum(1 for c in self.rows if c["score"])
            kept = len(self.rows) - safe
            lines.append(f"[b #e3c75b]◆ {total:,} ducats[/] [#8a93a6]from {safe} parts safe to give up"
                         + (f" · {kept} kept for sets[/]" if kept else "[/]"))
        elif self.ranking == "owned":
            total = sum(c.get("potentialPlat", 0) for c in self.rows)
            lines.append(f"[b #3ddc84]▲ ~{total:,}p[/] [#8a93a6]you could make from the {len(self.rows)} listed[/]")
        self.query_one("#headline", Static).update(markup("\n".join(lines)))

    def draw_detail(self, c):
        box = self.query_one("#detail", Static)
        if not c:
            box.update(markup("[#5b6680]nothing to show[/]"))
            return
        if c.get("buyRow"):
            lines = [f"[b #e8eefc]{c['name']}[/]",
                     f"[#8a93a6]want[/] {c['qty']}" + (f" [#8a93a6]· max[/] {c['maxPrice']}p" if c.get("maxPrice") else ""), ""]
            cur = c.get("current")
            if not cur:
                lines.append(f"[#ff9f5a]{c['action']}[/]")
            else:
                status = "[#3ddc84]in game[/]" if cur["status"] == "ingame" else "[#8a93a6]online[/]"
                lines += [f"[b #9fd8ff]seller {c['sellerPos']}[/]",
                          f"[b]{cur['name']}[/]  {status}",
                          f"[#8a93a6]price[/] [b #9fd8ff]{cur['price']}p[/] [#8a93a6]· has[/] {cur['quantity']}"
                          f" [#8a93a6]· reputation[/] {cur['reputation']}", "",
                          "[#8a93a6]whisper[/]", f"[#e8eefc]{c['whisper']}[/]", "",
                          "[#8a93a6]next sellers[/]"]
                rest = c["sellers"][c["index"] + 1:c["index"] + 4]
                for x in rest:
                    tag = "[#3ddc84]●[/]" if x["status"] == "ingame" else "[#8a93a6]○[/]"
                    lines.append(f"{tag} {x['name'][:20]:<20} {x['price']:>5}p")
                if not rest:
                    lines.append("[#5b6680]none after this one[/]")
            box.update(markup("\n".join(lines)))
            return
        plat = lambda v: f"{v}p" if v is not None else "-"
        extra = ""
        if "potentialPlat" in c:
            extra = (f"\n[#8a93a6]sellable in 7 days[/]  {c['sellableIn7Days']}"
                     f"\n[#8a93a6]potential[/]           [b #3ddc84]{c['potentialPlat']:,}p[/]")
        refs = c.get("refinements")
        if refs:
            extra += "\n\n[b #9fd8ff]refinement   price    avg   /day[/]"
            for sub, p in refs.items():
                low = f"{p['lowest']}p" if p["lowest"] else "-"
                if p.get("fromHistory"):
                    low = "~" + low  # no one online: price from past sales
                avg = f"{p['average']}p" if p["average"] else "-"
                extra += f"\n[#8a93a6]{sub:<12}[/] {low:>6} {avg:>6} {p['tradesPerDay']:>6}"
        t = c.get("trend") or {}
        if t.get("price90"):
            arrow = {"rising": "↑", "falling": "↓", "stable": "→"}.get(t.get("signal"), "")
            pct = f" ({arrow}{abs(t['pricePct'])}%)" if t.get("signal") else " (few trades this week)"
            vol = (f" · volume {'↑' if t['volumePct'] > 0 else '↓'}{abs(t['volumePct'])}%"
                   if t.get("volumePct") is not None and t.get("signal") else "")
            extra += (f"\n[#8a93a6]last 7 vs 90 days[/]   {plat(t.get('price7'))} vs"
                      f" {plat(t['price90'])}{pct}{vol}")
        if c.get("endoCost"):
            extra += (f"\n[#8a93a6]ranking it costs[/]    {c['endoCost']:,} endo · {c['creditCost']:,} credits"
                      f"\n[#8a93a6]plat per 1,000 endo[/] [b #e3c75b]{c['platPerKEndo']}[/]")
        if c.get("vaulted"):
            extra += "\n[#e3c75b]vaulted[/] [#8a93a6]· prices tend to rise while vaulted, consider holding[/]"
        if c.get("buyDemand"):
            extra += f"\n[#8a93a6]buyers want now[/]     [#c39bff]{c['buyDemand']}[/]"
        if "sellableIn7Days" in c and "potentialPlat" not in c:
            extra += f"\n[#8a93a6]sellable in 7 days[/]  {c['sellableIn7Days']}"
        if c.get("ducats"):
            extra += f"\n[#8a93a6]ducats (Baro)[/]       [#e3c75b]{c['ducats']}[/]"
        if c.get("parts"):  # sets
            extra += "\n\n[b #9fd8ff]part                 have  price[/]"
            for p in c["parts"]:
                mark = "[#3ddc84]✓[/]" if p["have"] >= p["need"] else "[#ff6b6b]✗[/]"
                short = p["name"].replace(c["name"].replace(" Set", "") + " ", "")[:18]
                low = f"{p['lowest']}p" if p["lowest"] is not None else "-"
                extra += f"\n{mark} {short:<18} {p['have']}/{p['need']:<3} {low:>5}"
        if c.get("crackValue"):  # relics
            extra += "\n\n[b #9fd8ff]crack value per relic[/]"
            for sub, v in c["crackValue"].items():
                here = " [#3ddc84]← yours[/]" if sub == c.get("refinement") else ""
                extra += f"\n[#8a93a6]{sub:<12}[/] {v:>6}p{here}"
            extra += "\n\n[b #9fd8ff]best drops[/]"
            for d in c.get("topDrops", []):
                low = f"{d['price']}p" if d["price"] is not None else "-"
                extra += f"\n{d['name'][:22]:<22} {d['chance']:>5}% {low:>5}"
        is_relic = "crackValue" in c
        lines = [
            f"[b #e8eefc]{c['name']}[/]",
            f"[#ff9f5a]{c['action']}[/]",
            "",
            f"[#8a93a6]lowest online[/]       [b #9fd8ff]{plat(c.get('lowestPrice'))}[/]",
            *([f"[#8a93a6]expected to sell at[/] [b #3ddc84]{plat(c['expectedPrice'])}[/]"
               f" [#5b6680](it actually trades lower)[/]"]
              if c.get("expectedPrice") is not None and c.get("lowestPrice") is not None
              and c["expectedPrice"] < c["lowestPrice"] else []),
            f"[#8a93a6]best buy order[/]      [b #c39bff]{plat(c.get('bestBuy'))}[/]",
        ]
        if is_relic:
            lines.append(f"[#8a93a6]crack value[/]         {plat(c.get('averagePrice'))}")
        else:
            lines.append(f"[#8a93a6]typical (5 cheapest)[/] {plat(c.get('averagePrice'))}")
            lines.append(f"[#8a93a6]sold for (90 days)[/]  {plat(c.get('soldAvg'))}")
        lines += [
            f"[#8a93a6]online sellers[/]      {c.get('onlineSellers', 0)}",
            f"[#8a93a6]trades per day[/]      {c.get('tradesPerDay', 0)}",
            f"[#8a93a6]your copies[/]         {c.get('yourCopies', '')}{extra}",
        ]
        if refs and any(p.get("fromHistory") for p in refs.values()):
            lines.append("[#5b6680]~ = no one online, price from past 90 days of sales[/]")
        lines += ["", "[#5b6680][b]o[/b] open on warframe.market · [b]space[/b] select ·"
                      " [b]l[/b] list it[/]"]
        box.update(markup("\n".join(lines)))

    # ---- events -----------------------------------------------------------
    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted):
        if event.row_key is not None and event.row_key.value:
            i = int(event.row_key.value) - 1
            if 0 <= i < len(self.rows):
                self.draw_detail(self.rows[i])

    def on_input_changed(self, event: Input.Changed):
        if event.input.id != "search":
            return
        self.search_text = event.value
        self.refresh_view()

    def on_input_submitted(self, event: Input.Submitted):
        if event.input.id == "search":
            self.query_one(DataTable).focus()

    # ---- actions ----------------------------------------------------------
    def action_step_tab(self, step):
        kinds = [k for _, k in TABS]
        self.action_kind(kinds[(kinds.index(self.kind) + step) % len(kinds)])

    def check_action(self, action, parameters):
        # while typing in a text box, left/right move the text cursor instead
        if action == "step_tab" and (isinstance(self.focused, Input) or self.screen is not self.screen_stack[0]):
            return False
        if action.startswith("buy_"):
            return self.kind == "buy"
        if self.kind == "buy" and action in ("next_ranking", "toggle_quick", "toggle_select",
                                             "list_selected", "list_best", "scan_all"):
            return False
        return True

    def rank_order(self):
        return RELIC_RANK_ORDER if self.kind == "relics" else RANK_ORDER

    def layout(self):
        """Which header row the table uses."""
        if self.kind in ("sets", "buy"):
            return self.kind
        return "relics" if self.kind == "relics" and self.ranking == "crack" else "default"

    def action_kind(self, kind):
        self.kind = kind
        keys = [k for k, _ in self.rank_order()]
        if self.ranking not in keys:  # e.g. ducats doesn't exist for relics
            self.ranking = keys[0]
        self.load()

    def action_next_ranking(self):
        if self.kind in SPECIAL:
            self.notify("this tab has a single ranking")
            return
        keys = [k for k, _ in self.rank_order()]
        self.action_rank(keys[(keys.index(self.ranking) + 1) % len(keys)])

    def next_free_column(self, after=0):
        used = {col for col, _ in self.sort_keys}
        n = len(self.columns()) - 1  # "#" isn't sortable
        for step in range(1, n + 1):
            col = (after + step - 1) % n + 1
            if col not in used:
                return col
        return None

    def action_next_sort(self):
        """c: move the last sort level to the next column (none -> start one)."""
        if not self.sort_keys:
            self.action_add_sort()
            return
        col, _ = self.sort_keys.pop()
        nxt = self.next_free_column(col)
        if nxt is None or nxt <= col:  # went past the last column: drop this level
            self.refresh_view()
            return
        self.sort_keys.append((nxt, not self.is_text(nxt)))
        self.refresh_view()

    def action_flip_sort(self):
        """C: flip the last sort level (or the ranking order)."""
        if self.sort_keys:
            col, desc = self.sort_keys[-1]
            self.sort_keys[-1] = (col, not desc)
        else:
            self.rank_desc = not self.rank_desc
        self.refresh_view()

    def action_add_sort(self):
        """n: add another sort level on the first column not used yet."""
        col = self.next_free_column()
        if col is not None:
            self.sort_keys.append((col, not self.is_text(col)))
        self.refresh_view()

    def action_reset_sort(self):
        """r: back to the ranking's own order."""
        self.sort_keys, self.rank_desc = [], True
        self.refresh_view()

    def action_pop_sort(self):
        """backspace: remove the last sort level."""
        if self.sort_keys:
            self.sort_keys.pop()
            self.refresh_view()

    def on_data_table_header_selected(self, event: DataTable.HeaderSelected):
        # click a header: add it as the next sort level; again: flip; a third time: remove
        col = event.column_index
        if col == 0:
            self.sort_keys = []
        else:
            levels = [c for c, _ in self.sort_keys]
            if col not in levels:
                self.sort_keys.append((col, not self.is_text(col)))
            else:
                i = levels.index(col)
                desc = self.sort_keys[i][1]
                if desc == (not self.is_text(col)):  # still the starting direction: flip
                    self.sort_keys[i] = (col, not desc)
                else:
                    self.sort_keys.pop(i)
        self.refresh_view()

    def action_rank(self, ranking):
        self.ranking = ranking
        self.load()

    def action_toggle_quick(self):
        self.quick = not self.quick
        self.refresh_view()

    def action_search(self):
        box = self.query_one("#search", Input)
        box.add_class("shown")
        box.focus()

    def action_clear_search(self):
        box = self.query_one("#search", Input)
        box.value = ""
        box.remove_class("shown")
        self.query_one(DataTable).focus()

    def action_toggle_select(self):
        table = self.query_one(DataTable)
        if self.rows and 0 <= table.cursor_row < len(self.rows):
            c = self.rows[table.cursor_row]
            self.selected ^= {(c["name"], c["action"])}
            row = table.cursor_row
            self.refresh_view()
            table.move_cursor(row=min(row + 1, len(self.rows) - 1))

    def action_list_best(self):
        """L: the best N things you can sell as they are, across the categories you
        tick (remembered), then the usual review."""
        settings = alerts.settings()
        default = int(settings.get("listBest", 10))
        kinds = [k for k in settings.get("listBestKinds", LIST_DEFAULT) if k in LIST_SOURCES]

        def chosen(result):
            if not result:
                return
            n, kinds = result
            s = alerts.settings()
            s["listBest"], s["listBestKinds"] = n, kinds
            alerts.save_settings(s)
            rows = sellable_pool(kinds)[:n]
            if not rows:
                self.notify("nothing in those categories can be listed as it is — scan them first",
                            severity="warning")
                return
            names = ", ".join(LIST_SOURCES[k][0].lower() for k in kinds)
            self.push_screen(ReviewScreen(rows, f"List the best {len(rows)} ({names})"),
                             lambda _: self.reset_selection())
        self.push_screen(CountScreen(default, kinds), chosen)

    def action_list_selected(self):
        table = self.query_one(DataTable)
        rows = [c for c in self.rows if (c["name"], c["action"]) in self.selected]
        if not rows and self.rows and 0 <= table.cursor_row < len(self.rows):
            rows = [self.rows[table.cursor_row]]
        if rows:
            self.push_screen(ReviewScreen(rows), lambda _: self.reset_selection())

    def action_watch(self):
        self.push_screen(WatchScreen())

    def action_builds(self):
        self.push_screen(BuildScreen())

    def reset_selection(self):
        self.selected.clear()
        self.refresh_view()

    def action_open(self):
        table = self.query_one(DataTable)
        if self.rows and 0 <= table.cursor_row < len(self.rows):
            webbrowser.open(self.rows[table.cursor_row]["url"])


    # ---- scanning ---------------------------------------------------------
    def scan_steps(self, kind):
        if kind == "sets":
            return [("checking sets", ["extras.py", "sets"])]
        steps = [(f"scanning {kind}", ["prices.py", str(DATA / f"{kind}.json")])]
        if kind == "relics":  # crack values need the relic prices just scanned
            steps.append(("working out crack values", ["extras.py", "relics"]))
        return steps

    @staticmethod
    def source(kind):
        return DATA / ("items.json" if kind == "sets" else f"{kind}.json")

    def clear_for(self, kinds):
        """Old results go before a scan starts, so the tables fill in fresh."""
        if self.proc and self.proc.returncode is None:
            return False  # a scan is running: run_steps will say so
        import prices
        prices.clear_results(kinds, DATA)
        self.load()
        return True

    def action_scan(self):
        if self.kind == "buy":  # refresh the sellers of everything in the cart
            self.buy_sellers.clear()
            self.fetch_missing_sellers(force=True)
            self.load_if_buy()
            return
        if not self.source(self.kind).exists():
            self.notify(f"{self.source(self.kind).name} not found. Press u to update your "
                        "inventory first.", severity="error")
            return
        self.clear_for([self.kind])
        self.run_steps(self.scan_steps(self.kind))

    def action_scan_all(self):
        kinds = [k for _, k in TABS if k != "buy" and self.source(k).exists()]
        steps = [step for k in kinds for step in self.scan_steps(k)]
        if not steps:
            self.notify("nothing to scan. Press u to update your inventory first.", severity="error")
            return
        self.clear_for(kinds)
        self.run_steps(steps)

    def action_update_inventory(self):
        self.run_steps([("reading game & downloading inventory", ["cli.py", "fetch"]),
                        ("sorting into mods, arcanes and items", ["cli.py", "extract"])])

    def action_stop_scan(self):
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            self.notify("scan stopped. Rankings keep what was checked so far.")

    def run_steps(self, steps):
        if self.proc and self.proc.returncode is None:
            self.notify("already running, press x to stop it first", severity="warning")
            return
        self.steps_worker(steps)

    @work(exclusive=True)
    async def steps_worker(self, steps):
        box, bar = self.query_one("#scan"), self.query_one("#scan-bar", ProgressBar)
        label = self.query_one("#scan-label", Static)
        box.add_class("running")
        try:
            for title, cmd in steps:
                bar.update(total=None, progress=0)  # indeterminate until we see a count
                label.update(markup(f"[b #3ddc84]{title}[/] [#5b6680]starting…[/]"))
                ok, last = await self.run_one(cmd, title, bar, label)
                if not ok:
                    self.notify(last or f"{title} failed", severity="error", timeout=10)
                    return
            self.notify(f"done: {steps[-1][0]}")
        finally:
            box.remove_class("running")
            self.proc = None
            self.load()

    async def run_one(self, cmd, title, bar, label):
        self.proc = await asyncio.create_subprocess_exec(
            sys.executable, "-u", *cmd, cwd=REPO,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        last, buf = "", b""
        while chunk := await self.proc.stdout.read(512):
            buf += chunk
            *parts, buf = re.split(rb"[\r\n]", buf)
            for part in parts:
                line = part.decode(errors="replace").strip()
                if not line:
                    continue
                m = PROGRESS.search(line)
                if m:
                    done, total, left, name = int(m[1]), int(m[2]), m[3], m[4].strip()
                    bar.update(total=total, progress=done)
                    label.update(markup(f"[b #3ddc84]{title}[/]  {done}/{total}  "
                                        f"[#e3c75b]~{left} left[/]  [#8a93a6]{name}[/]"
                                        f"   [#5b6680]x to stop[/]"))
                else:
                    last = line
                    label.update(markup(f"[b #3ddc84]{title}[/]  [#8a93a6]{line}[/]"))
        await self.proc.wait()
        return self.proc.returncode == 0, last

    def on_unmount(self):
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()


def run():
    PlatScout().run()


if __name__ == "__main__":
    run()
