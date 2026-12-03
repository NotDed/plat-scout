"""Pipeline rules without network: trade plan, ducat keep list, subtype stats.

  .venv/bin/python tests/pipeline.py
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import planner  # noqa: E402
import prices  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="plat-scout-test-"))


def price(lowest, tpd=2):
    return {"lowest": lowest, "average": lowest, "sellers": 3, "bestBuy": None,
            "tradesPerDay": tpd, "buyDemand": 0, "soldAvg": None, "trend": None}


def result(name, lowest, copies, ducats=0):
    return {"name": name, "slug": name.lower().replace(" ", "_"), "owned": copies,
            "ownedRank0": copies, "equipped": 0, "rarity": "Rare", "ownedMax": 0, "maxRank": 0,
            "isArcane": False, "bulk": False, "ducats": ducats, "vaulted": False,
            "rank0": price(lowest), "maxRankPrice": price(None, 0)}


def owned(name, copies):
    return {"uniqueName": "/" + name, "name": name, "count": copies, "rank": 0, "rarity": "Rare"}


PARTS = ["Saryn Prime Systems Blueprint", "Saryn Prime Chassis Blueprint"]


def write(name, data):
    (TMP / name).write_text(json.dumps(data))


def setup(set_score):
    write("item-prices.json", [result(PARTS[0], 20, 1), result(PARTS[1], 15, 2),
                               result("Ayatan Anasa Sculpture", 8, 1)])
    write("items.json", [owned(PARTS[0], 1), owned(PARTS[1], 2), owned("Ayatan Anasa Sculpture", 1)])
    write("set-candidates.json", {"candidates": [
        {"name": "Saryn Prime Set", "action": "complete! sell as a set", "complete": True, "lowestPrice": 60, "score": set_score,
         "tradesPerDay": 2, "url": "https://warframe.market/items/saryn_prime_set",
         "parts": [{"name": p, "need": 1, "have": 1} for p in PARTS]}]})


def plan(trades_left=5, mr=5):
    write("inventory.json", {"PlayerLevel": mr, "TradesRemaining": trades_left,
                             "RegularCredits": 10_000_000})
    planner.main()
    return json.loads((TMP / "trade-plan.json").read_text())


planner.DATA = TMP
planner.trading_tax = lambda slugs: {}

# set worth more than its parts: sold whole, its parts only beyond the set's copies
setup(set_score=25)
rows = {r["name"]: r for r in plan()["candidates"]}
assert rows["Saryn Prime Set"]["yourCopies"] == 1, rows
assert PARTS[0] not in rows, "part already inside the set was sold again"
assert rows[PARTS[1]]["yourCopies"] == 1, "only the spare chassis is sold on its own"

# set worth less than its parts: parts are sold, the set isn't
setup(set_score=-5)
rows = {r["name"]: r for r in plan()["candidates"]}
assert "Saryn Prime Set" not in rows, rows
assert rows[PARTS[0]]["yourCopies"] == 1 and rows[PARTS[1]]["yourCopies"] == 2

# no trades left today: nothing planned for day 1
p = plan(trades_left=0)
assert min(r["dayFirst"] for r in p["candidates"]) == 2, p["candidates"]
assert p["todayPlat"] == 0

# ducats: a part of a set worth finishing is kept once set-candidates.json exists
write("item-prices.json", [result(PARTS[0], 2, 1, ducats=45)])
write("items.json", [owned(PARTS[0], 1)])
(TMP / "set-candidates.json").unlink()
prices.rewrite_ducats(TMP)
duc = json.loads((TMP / "item-ducat-candidates.json").read_text())["candidates"]
assert duc[0]["action"].startswith("trade to Baro"), duc
setup(set_score=25)
write("item-prices.json", [result(PARTS[0], 2, 1, ducats=45)])
write("items.json", [owned(PARTS[0], 1)])
prices.rewrite_ducats(TMP)
duc = json.loads((TMP / "item-ducat-candidates.json").read_text())["candidates"]
assert duc[0]["action"].startswith("keep: completes your full Saryn Prime Set"), duc

# trade statistics only count the subtype being priced
day = "2026-11-30T00:00:00+00:00"
days = [{"datetime": day, "volume": 10, "median": 5, "avg_price": 5, "subtype": "small"},
        {"datetime": day, "volume": 2, "median": 40, "avg_price": 40, "subtype": "large"}]
assert prices.sold_price(days, "large", 0) == 40
assert prices.sold_price(days, "small", 0) == 5
assert prices.trades_per_day(days, {0}, "large")[0] == round(2 / 90, 2)
assert prices.sold_price(days) == 5  # no subtype: everything
# items whose statistics carry no subtype still count when one is asked for
plain = [{"datetime": day, "volume": 3, "median": 7, "avg_price": 7}]
assert prices.sold_price(plain, "regular", 0) == 7

print("pipeline: ok")
