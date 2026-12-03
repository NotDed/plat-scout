# plat-scout

Find which of your Warframe items are worth selling on
[warframe.market](https://warframe.market), based on price, trade volume and
how many copies you own. Covers mods, arcanes, and everything else tradable you
have lying around: prime parts and blueprints, relics (per refinement), Ayatan
stars, fish, scenes...

Python 3 standard library only, except the TUI which uses [Textual](https://textual.textualize.io).

## Install

```
uv tool install -e .      # or: pipx install -e .
```

This adds a `plat-scout` command. Data stays in this repo's `data/` folder.

## Usage

```
plat-scout tui                 # interactive browser: u = update inventory, s = scan tab, S = scan all
plat-scout sets                # prime sets you own parts of: complete them or not?
plat-scout relics              # crack value of each relic vs selling it (after prices relics)
plat-scout plan                # today's best trades within your MR trade limit and credit tax
plat-scout run                 # fetch + extract + prices + sets + relics + plan, everything (~10 min)
plat-scout top                 # best 15 mods to sell, by plat from your copies
plat-scout top --quick         # only ones you can sell right now (no ranking up)
plat-scout top arcanes --by market -n 30
```

Step by step:

| Command | What it does |
|---|---|
| `plat-scout fetch` | download your inventory (game running and logged in) |
| `plat-scout extract` | split it into `mods.json`, `arcanes.json`, `relics.json` and `items.json` |
| `plat-scout prices [mods\|arcanes\|items\|relics]` | scan warframe.market (~0.7 s per item; `--fresh` ignores the price cache) |
| `plat-scout rank` | rebuild rankings from saved prices, no API calls |
| `plat-scout tui` | browse everything: `1`-`6` or `←`/`→` tabs (mods, arcanes, items, sets, relics, buy), `w` my listings (undercut check), `m` mute alerts, `,` alert sounds, `v` ranking (relics also have "sell or crack"), multi-column sort (click headers to add a level, again to flip, a third time to remove; or `n` add level, `c` change its column, `C` flip, `Backspace` remove, `r` reset), `f` sell-now only, `/` search, `o` open on warframe.market, `space`/`l` select & list, `L` list best N, `u` update inventory, `s`/`S` scan tab / all, `x` stop |
| `plat-scout plan` | day-by-day trade plan (see below), no new price scan |
| `plat-scout top [mods\|arcanes\|items\|relics\|sets\|trades]` | print a ranking (`--by market\|owned\|volume\|ducats`, `-n`, `--quick`) |

`fetch` reads your session token from the game's memory (same method as
[warframe-api-helper](https://github.com/Sainan/warframe-api-helper), rewritten
in Python). If you get "permission denied", run it with `sudo` once.

A scan first deletes the previous results for what it scans (`S` and
`plat-scout run`: every tab; `s`: that tab), so tables start empty and fill in
live. Inventory, item lists, caches, the worth history and your token are kept.

Scans fetch 3 items at a time within warframe.market's limit of 3 requests per
second, and every price is cached per item in `data/cache/market/`. Anything
fetched in the last hour is reused, so rescanning a tab, or the sets and relics
steps right after the items and relics scans, takes seconds instead of
minutes. Change the hour with `"priceMaxAgeMinutes"` in `data/settings.json`
(0 = always fetch), or pass `--fresh` to `prices` / `run`. Items not scanned
for a week are dropped from the cache.

## Listing on warframe.market

In the TUI: `space` marks rows, `l` opens a review of exactly what would be
posted (item, rank, quantity, price, new listing or price update of one you
already have). `p` switches pricing between matching the lowest online seller,
undercutting it by 1p, or the online average. `y` posts, `esc` cancels.
Nothing is posted without that review.

Only rows you can sell as-is are listed (not "rank to…", "refine…", "buy…").

`L` (**List best N**) asks how many and which categories to draw from (mods,
arcanes, items & blueprints, relics, complete prime sets — tick boxes), pools
everything that can be sold as it is, ranks it by plat from your copies, and
opens the same review with the top N: nothing is posted until you press `y`.
N and the ticked categories are remembered. If nobody online is selling an
item, its price comes from what it actually sold for.

First time it asks for your warframe.market session token: log in on
warframe.market in your browser, F12 → Application/Storage → Cookies →
`https://warframe.market` → copy the `JWT` cookie value. It's saved in
`data/wfm-token` (git-ignored, readable only by you). Your account must be
verified on warframe.market to create orders.

Press `w` for **My listings**: each of your sell orders vs the cheapest *other*
online seller of the same item, rank and subtype. `↑↓` choose a listing, `e`
edits its price and quantity with presets (**Lowest**, **Undercut** 1p,
**Typical** = median of the 5 cheapest other sellers, **Sold 90d** = median of
real trades; click one or `↑↓` in the price box, `↑↓` in quantity = ±1, Enter
saves), `h` hides / shows it, `y` reprices
every undercut one (match the cheapest, or `p` for 1p under), `r` refreshes.

**Status:** whenever plat-scout posts, edits, shows or reprices a listing, it
sets your warframe.market status to **in game** for 3 hours (buyers mostly
contact sellers who are in game), unless you're already in game for longer.
It uses warframe.market's websocket with the same token; change the duration
with `"ingameHours"` in `data/settings.json` (max 6).

## Buying (BUY tab, `6`)

A cart for things you want to buy. `a` opens a search over every tradable item
(the closest name is completed in grey as you type: `Tab` or `→` accepts it,
`↑↓` picks from the matches); then set rank, refinement, how many and an
optional max price per copy. The cart is saved in `data/cart.json`.

For every cart item the tab finds the online sellers of that exact rank /
refinement, cheapest first, in-game before online, then by reputation:

- `Enter` (or **Copy whisper**) copies warframe.market's message for the current
  seller, ready to paste in Warframe chat
- `>` / `<` (or **Next** / **Prev**) when a seller doesn't answer
- `b` (**Bought**) takes one off the quantity, `Del` (**Remove**) drops the item
- `s` refreshes all sellers

The clipboard uses `wl-copy` (Wayland), `xclip`/`xsel` (X11), or your
terminal's clipboard as a fallback.

## Game log: whispers, invites, trades (+ sound)

While the TUI is open it follows Warframe's `EE.log` (read-only; set
`PLAT_SCOUT_EE_LOG` if yours isn't in the default Proton location) and reacts:

- **You whisper a seller** from the BUY tab → that row shows "whispered X, waiting…"
- **The seller answers** (invites you, asks to trade, or whispers you) → sound +
  desktop notification, row says "answered: accept the invite / trade"
- **No answer in 5 minutes** → the row turns orange: "press > for the next seller"
  (no sound)
- **Trade successful** (you paid platinum for a cart item) → it's ticked off the
  cart automatically and recorded in `data/purchases.jsonl`
- **Someone whispers you first** → sound + notification, and `💬 name` in the
  header (likely a buyer from your listings)
- **You sold something** in a trade → sound, recorded in `data/sales.jsonl`, and
  a prompt to close those copies of your warframe.market listing (`y` closes,
  `n` keeps them listed)

Sounds play with `pw-play`/`paplay`, notifications use `notify-send`; `m` mutes /
unmutes. Only two things make a sound: an **incoming whisper** (including a seller
answering you) rings `phone-incoming-call` twice, and a **successful trade** plays
`service-login`. The same person rings at most once a minute (different people
always ring); change it with `[` / `]` on the Sounds screen.
Change them in the TUI with `,` (**Sounds**: ↑↓ pick the alert, ←→ cycle through
every sound on your system with a preview, +/− how many times it plays, `f` any file, `o` your sounds folder `data/sounds/`
whose files are listed first, `d` back to the default), preview
from a terminal with `plat-scout sound message|done`, or edit
`data/settings.json`, e.g. `{"sounds": {"message": ["alarm-clock-elapsed.oga", 1]}}`
(any name from `/usr/share/sounds/freedesktop/stereo/` or a full path). The game doesn't log the *text* of whispers
you receive, only that a conversation started.

## Trade planner (`plat-scout plan`)

Warframe allows as many trades per day as your Mastery Rank, and every item
traded costs credits. `plat-scout plan` (then `plat-scout top trades`) takes every
sell-now option from the saved scans plus complete prime sets, treats each
buyer as one trade (bulk items like relics: up to 6 copies per trade), fetches
each item's credit tax once (cached in `data/cache/trading-tax.json`), and
fills today's remaining trades first, then MR trades per day, best plat per
trade first. Trades costing more than 2,000 credits per plat are skipped, as is
anything beyond your credits. It prints today's plat, tax and how many days it
takes to sell everything.

## Build expert (`plat-scout build`, TUI `7`)

An AI agent (LangGraph + Claude API) that builds from your actual inventory:

    uv tool install --editable '.[agent]' --force     # once: installs the AI extras
    plat-scout tui, then 7, then ctrl+k                # paste your Claude API key (or export ANTHROPIC_API_KEY)
    plat-scout build "saryn prime steel path"
    plat-scout build --thread <id> "swap blind rage for something cheaper"
    plat-scout build --cart "kuva bramma"              # also add what it's missing to the BUY tab cart
    plat-scout build --list                            # past builds and their thread ids
    plat-scout build --cancel                          # stop the build running in the background
    plat-scout build --resume                          # finish a cancelled/stopped one where it left off
    plat-scout build --check                           # key + every request accepted? (nothing billed)
    plat-scout build --dry "saryn prime"               # no AI: what you own + current build check

In the TUI (`7`): `ctrl+k` API key (saved in `data/anthropic-key`, git-ignored,
checked right away), `ctrl+e` effort (low → xhigh), `ctrl+r` web research on/off
(the line under the input shows the expected cost of the next question),
`ctrl+b` adds the missing tradable mods and arcanes to the BUY tab cart at rank 0,
`ctrl+o` opens a past build and continues its conversation, `ctrl+n` starts a new
one. While it works, the status line shows the model's own progress notes.

Each build shows as a **slot diagram** like the in-game mod screen: aura/stance
and exilus on top, the 8 slots in two rows, arcanes below, each slot with the
mod, rank, polarity and cost. Compared with what you have equipped now (as of
the last inventory update): yellow = change this slot ("▲ was Continuity"),
green = already like this, red = you don't own it (with its price), ↑ = rank it
up, "forma→V" = polarize that slot. Mods are placed in the slots they already
sit in whenever that costs nothing extra, so you move as little as possible.
On weapons, slot order is respected: elements combine in reading order (slots
1–8), then with the weapon's own element, so the validator never moves
elemental mods out of the order the build gives. If keeping that order costs
capacity, it shows (forma or a swap) instead of quietly reshuffling. Each
elemental mod shows its element, and the diagram shows what the order makes
("ELEMENTS Viral + Heat") next to what you run now ("was Magnetic +
Radiation"). A build that claims elements its order doesn't make is sent back to
the agent to fix. `ctrl+g` switches to the text card. It's only a picture: plat-scout never
changes anything in the game, you copy it in yourself.

Builds from the TUI run as their own background process: close the window or
quit plat-scout and it keeps going (the header shows **⚒ BUILDING**); when it's
ready you get a sound and a notification, and `7` shows the card. `ctrl+x`
cancels it; `ctrl+u` finishes a cancelled, failed or interrupted build from where
it stopped, without paying for the research again (steps are checkpointed in
`data/builds.sqlite`). Jobs live in `data/builds/jobs/` (the last 20 are kept).

How it works:
1. **Reads your request** (Sonnet): item, content, playstyle.
2. **Loads your loadout**: item rank, reactor, exilus, forma'd polarities, archon
   shards, current build, every owned mod/arcane that fits, helminth abilities.
3. **Researches in parallel** (Sonnet + web search): current meta guides,
   the community (Reddit and official forums), wiki mechanics, and Overframe
   (treated as low-trust: votes and dates reported, single-source claims flagged).
4. **Designs up to two builds** (Opus): *best with what you own* and a *target*.
5. **Checks them** in code: capacity, polarity placement, aura/stance/exilus
   rules, mod families (Primed/Archon/Amalgam), arcane slots. Rejected builds
   go back for a fix (up to 2 times).
6. **Prices what you're missing** on warframe.market and writes a build card
   to `data/builds/` with sources and dates.

Follow-ups on the same thread reuse the research (cheap). A fresh build costs
roughly $0.40-1.20. Research answers are cached for a day in `data/cache/research/`.
Reddit blocks anonymous API calls: for direct Reddit search, create a "script" app
at reddit.com/prefs/apps and save `client_id:secret` in `data/reddit-app`;
without it, the community research uses the official forums only (Anthropic's web
search can't reach Reddit).

## Signals

- **Expected price**: scores and Potential use the cheapest ask *unless the item
  actually trades for less* (90-day median of real trades). Relics, for example,
  are often listed at 10-30p but trade at 1.5-3p in bulk.
- **Trend**: last 7 days vs 90 days of trades (↑ rising / → stable / ↓ falling,
  ±15 %); `-` when fewer than 3 trades this week. Vaulted items say so, since
  they tend to rise while vaulted.
- **Endo**: "rank to max" rows show the endo (rarity base 10/20/30/40 ×
  (2^max − 1)), credits, and plat gained per 1,000 endo.
- **Worth over time**: every scan logs each tab's sell-now worth to
  `data/history.jsonl`; the header shows a sparkline and the change vs a week ago.

## Output (in `data/`)

| File | Ranked by |
|---|---|
| `sell-candidates.json` | expected price × trades per day |
| `sell-candidates-owned.json` | expected price × your copies, capped at what sells in 7 days (bulk items: also what online buyers want right now) |
| `sell-candidates-volume.json` | your copies × trades per day (price ignored) |
| `mod-prices.json` / `.csv` | every tradable mod: lowest/average price and trades/day at rank 0 and max rank |

Arcanes, items and relics produce the same files with an `arcane-` / `item-` /
`relic-` prefix,
plus `ducat-candidates.json`: prime parts worth ≥10 ducats per plat at Baro and
safe to give up. The plat value is the better of what the part sells for and the
best buy order; parts of a set worth finishing (or of a complete set), vaulted
parts that are rising, and parts with no price data are kept and say why.

| File | What |
|---|---|
| `set-candidates.json` | prime sets you own parts of: what's missing, its cost, and the gain vs selling parts |
| `relic-candidates.json` | per relic: sell price vs expected crack value at each refinement, best action |
| `trade-plan.json` | `plat-scout plan`: day, trades, tax and plat per item |
| `history.jsonl` | sell-now worth per tab after every scan |

Every price comes with the best online **buy order** too: what someone will pay
you right now. "Avg" is the *typical* asking price (median of the 5 cheapest
online sellers) and the detail panel adds what it actually **sold for** over the
last 90 days (median of real trades), so one wishful 300p listing on a
low-demand item can't inflate either.

`--all-sellers` on `prices`/`run` counts offline sellers too (default: only
online/in-game).

## Notes

- Trade volume comes from warframe.market's v1 statistics endpoint (90 days);
  everything else uses the v2 API.
- Relics are priced at every refinement (intact → radiant). If a refined level
  sells for more, you get a "refine to X (N traces), then sell" option. When no
  one is online selling a level, its price comes from the last 90 days of sales
  (shown with `~` in the TUI).
- Relic crack value = Σ drop chance × expected price of the drop (solo
  run, drop tables from WFCD). Refining is only suggested when it adds ≥5p.
- Rivens are skipped: they trade on the separate riven auction market.
- Built frames and weapons are skipped: only loose parts and blueprints can be
  traded. Resources (Ferrite, Rubedo...) aren't tradable either.
- Equipped mods and arcanes are never counted as sellable: extract.py reads
  every build (frames, weapons, companions, archwings…) and only spare copies
  show up. After re-equipping, `plat-scout extract && plat-scout rank`
  refreshes the rankings without a new scan.
- `data/` is git-ignored: `inventory.json` contains your account ID.
- Reading the session token from game memory is a grey area under DE's terms
  of service. Use at your own risk.
