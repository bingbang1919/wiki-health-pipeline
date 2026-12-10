"""Build the article watchlist from Wikipedia categories plus catalog-linked articles.

Output: config/watchlist.json (committed), one entry per article keyed by page_id.
Run once with `wikipipe watchlist`; rerun to refresh. `wikipipe init` loads it.
"""

import json

from wikipipe.config import ACTION_API, CONFIG_DIR, WATCHLIST_FILE
from wikipipe.http import Client


def category_members(client: Client, category: str) -> list[dict]:
    """Direct member articles (namespace 0) of a category: [{pageid, title}]."""
    members, cont = [], {}
    while True:
        data = client.get_json(ACTION_API, {
            "action": "query", "list": "categorymembers", "cmtitle": f"Category:{category}",
            "cmnamespace": 0, "cmtype": "page", "cmlimit": 500, "format": "json", **cont,
        })
        members += [{"pageid": m["pageid"], "title": m["title"]} for m in data["query"]["categorymembers"]]
        if "continue" not in data:
            return members
        cont = data["continue"]


def resolve_titles(client: Client, titles: list[str]) -> tuple[dict[str, dict], list[str]]:
    """Map each requested title to its article {pageid, title}, following redirects.
    Returns (found, missing)."""
    found, missing = {}, []
    for i in range(0, len(titles), 50):                      # the API takes 50 titles per request
        batch = titles[i:i + 50]
        data = client.get_json(ACTION_API, {
            "action": "query", "titles": "|".join(batch), "redirects": 1, "format": "json",
        })["query"]
        rename = {}
        for step in data.get("normalized", []) + data.get("redirects", []):
            rename[step["from"]] = step["to"]
        by_title = {p["title"]: p for p in data["pages"].values()}
        for title in batch:
            final = title
            while final in rename:
                final = rename[final]
            page = by_title.get(final)
            if page is None or "missing" in page or page.get("ns") != 0:
                missing.append(title)
            else:
                found[title] = {"pageid": page["pageid"], "title": page["title"]}
    return found, missing


def build(client: Client, sources: dict) -> tuple[list[dict], list[str]]:
    articles: dict[int, dict] = {}

    def add(pageid, title, source, claim=None):
        a = articles.setdefault(pageid, {"page_id": pageid, "title": title, "sources": [], "claim_slugs": []})
        if source not in a["sources"]:
            a["sources"].append(source)
        if claim and claim not in a["claim_slugs"]:
            a["claim_slugs"].append(claim)

    for cat in sources["categories"]:
        members = category_members(client, cat)
        print(f"  Category:{cat}: {len(members)} articles")
        for m in members:
            add(m["pageid"], m["title"], f"category:{cat}")

    wanted = sorted({t for titles in sources["catalog_articles"].values() for t in titles})
    found, missing = resolve_titles(client, wanted)
    for claim, titles in sources["catalog_articles"].items():
        for t in titles:
            if t in found:
                add(found[t]["pageid"], found[t]["title"], "catalog", claim)

    return sorted(articles.values(), key=lambda a: a["title"]), missing


def main() -> None:
    sources = json.loads((CONFIG_DIR / "watchlist_sources.json").read_text())
    client = Client()
    print("Building watchlist (requests are rate-limited; this takes a few minutes)...")
    articles, missing = build(client, sources)
    WATCHLIST_FILE.write_text(json.dumps(articles, indent=1, ensure_ascii=False) + "\n")
    linked = sum(1 for a in articles if a["claim_slugs"])
    print(f"Wrote {len(articles)} articles to {WATCHLIST_FILE.name} ({linked} linked to catalog claims); "
          f"{client.requests_made} requests.")
    if missing:
        print("Catalog titles not found (skipped): " + ", ".join(missing))
