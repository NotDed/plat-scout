"""Research tools the agent can call besides Claude's own web search/fetch:
Reddit (API, needs a free app key in data/reddit-app) and the official wiki
(MediaWiki API). Answers are cached for a day in data/cache/research/ so
re-running a build is cheap.
"""

import base64
import hashlib
import html
import json
import re
import time
import urllib.parse
import urllib.request

from .loadout import DATA

CACHE = DATA / "cache" / "research"
MAX_AGE = 86400
UA = {"User-Agent": "plat-scout/1.0 (build research; personal use)"}
WIKI_API = "https://wiki.warframe.com/api.php"
WIKI_LIMIT = 12000
REDDIT = "https://oauth.reddit.com"
REDDIT_APP = DATA / "reddit-app"  # "client_id:secret" of a reddit.com/prefs/apps "script" app
SUBS = ("Warframe", "WarframeRunway", "Warframebuilds")
_last_reddit = [0.0]


def reddit_enabled():
    """Reddit blocks anonymous API calls, so its tools need an app key."""
    return REDDIT_APP.exists()


_token = {}


def _reddit_headers():
    if _token.get("expires", 0) < time.time():
        cid, secret = REDDIT_APP.read_text().strip().split(":", 1)
        auth = base64.b64encode(f"{cid}:{secret}".encode()).decode()
        req = urllib.request.Request("https://www.reddit.com/api/v1/access_token",
                                     data=b"grant_type=client_credentials",
                                     headers={**UA, "Authorization": "Basic " + auth})
        with urllib.request.urlopen(req, timeout=20) as r:
            t = json.load(r)
        _token.update(value=t["access_token"], expires=time.time() + t["expires_in"] - 60)
    return {**UA, "Authorization": "Bearer " + _token["value"]}


def _get_json(url, headers=None):
    key = CACHE / (hashlib.sha1(url.encode()).hexdigest() + ".json")
    if key.exists() and time.time() - key.stat().st_mtime < MAX_AGE:
        return json.loads(key.read_text())
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers or UA), timeout=20) as r:
        data = json.load(r)
    CACHE.mkdir(parents=True, exist_ok=True)
    key.write_text(json.dumps(data))
    return data


def _text(fragment):
    fragment = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", fragment, flags=re.S)
    fragment = re.sub(r'<(span|div) class="[^"]*NavBox(Text|Icon)[^"]*">.*?</\1>', "", fragment, flags=re.S)
    fragment = re.sub(r"<br\s*/?>|</(p|li|tr|h\d|div)>", "\n", fragment)
    fragment = html.unescape(re.sub(r"<[^>]+>", " ", fragment))
    lines = (re.sub(r"[ \t]+", " ", ln).strip() for ln in fragment.splitlines())
    return "\n".join(ln for ln in lines if ln and ln != "[ edit | edit ]")


def wiki_page(title, section=None):
    """Text of a wiki page (ability pages carry the stats per rank). Long pages
    return the section list and the intro; ask again with section=<index>."""
    q = {"action": "parse", "page": title, "format": "json", "redirects": 1,
         "prop": "text|sections"}
    if section is not None:
        q["section"] = int(section)
    data = _get_json(WIKI_API + "?" + urllib.parse.urlencode(q))
    if "error" in data:
        return {"error": f"no wiki page {title!r}; try the exact in-game name"}
    p = data["parse"]
    text = _text(p["text"]["*"])
    out = {"title": p["title"],
           "url": "https://wiki.warframe.com/w/" + urllib.parse.quote(p["title"].replace(" ", "_"))}
    if section is not None or len(text) <= WIKI_LIMIT:
        out["text"] = text
    else:
        out["intro"] = text[:WIKI_LIMIT]
        out["sections"] = [{"index": x["index"], "name": x["line"]} for x in p.get("sections", [])]
    return out


def reddit_search(query, sort="top", time_range="year", limit=10):
    """Posts from the Warframe subreddits, newest-relevant first, with score and date."""
    wait = 1.0 - (time.time() - _last_reddit[0])  # stay polite: 1 request/second
    if wait > 0:
        time.sleep(wait)
    _last_reddit[0] = time.time()
    q = urllib.parse.urlencode({"q": query, "restrict_sr": 1, "sort": sort,
                                "t": time_range, "limit": min(int(limit), 25)})
    data = _get_json(f"{REDDIT}/r/{'+'.join(SUBS)}/search?{q}", _reddit_headers())
    posts = []
    for c in data.get("data", {}).get("children", []):
        d = c["data"]
        posts.append({"title": d["title"], "subreddit": d["subreddit"], "score": d["score"],
                      "comments": d["num_comments"],
                      "date": time.strftime("%Y-%m-%d", time.gmtime(d["created_utc"])),
                      "url": "https://www.reddit.com" + d["permalink"], "text": (d.get("selftext") or "")[:1500]})
    return posts


def reddit_thread(url, limit=15):
    """A thread's post and its top comments with scores."""
    path = urllib.parse.urlparse(url).path.rstrip("/")
    post, comments = _get_json(f"{REDDIT}{path}?sort=top&limit={int(limit)}", _reddit_headers())
    p = post["data"]["children"][0]["data"]
    out = {"title": p["title"], "score": p["score"],
           "date": time.strftime("%Y-%m-%d", time.gmtime(p["created_utc"])),
           "text": (p.get("selftext") or "")[:3000], "comments": []}
    for c in comments["data"]["children"][:int(limit)]:
        d = c.get("data", {})
        if d.get("body"):
            out["comments"].append({"score": d.get("score", 0), "text": d["body"][:800]})
    return out
