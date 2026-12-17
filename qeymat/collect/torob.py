"""Collect a snapshot of phone offers from Torob's public JSON API.

Saves raw responses only; normalization is a separate step (normalize.py) so it can be re-run
without hitting Torob again.

    uv run python -m qeymat.collect.torob            # default brands
    uv run python -m qeymat.collect.torob --delay 5
"""
from __future__ import annotations

import argparse
import json
import random
import time
from datetime import date
from pathlib import Path

import httpx

API = "https://api.torob.com/v4/base-product"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131 Safari/537.36",
    "Accept": "application/json",
}
# query -> how many top results (Torob's own popularity order) to keep.
# Apple is left out: listings split into active / not-active / dual-sim / registered / used variants,
# and most cost more than the 4-installment credit caps.
DEFAULT_QUERIES = {
    "گوشی سامسونگ": 12,
    "گوشی شیائومی": 8,
}
RAW_DIR = Path(__file__).resolve().parents[2] / "data" / "raw"


def polite_get(client: httpx.Client, url: str, params: dict, delay: float) -> dict:
    time.sleep(delay + random.uniform(0, delay / 2))
    for attempt in range(3):
        r = client.get(url, params=params)
        if r.status_code == 200:
            return r.json()
        if r.status_code in (429, 503):
            time.sleep(30 * (attempt + 1))
            continue
        r.raise_for_status()
    r.raise_for_status()
    return {}


def search(client: httpx.Client, query: str, want: int, delay: float) -> list[dict]:
    data = polite_get(client, f"{API}/search/", {"q": query, "page": 0, "size": 24, "source": "next_desktop"}, delay)
    seen, out = set(), []
    for item in data.get("results", []):
        key = item.get("random_key")
        name = item.get("name1", "")
        if not key or key in seen or not name.startswith("گوشی") or not item.get("price"):
            continue
        seen.add(key)
        out.append({"prk": key, "name1": name, "price": item["price"], "shop_text": item.get("shop_text"), "query": query})
        if len(out) >= want:
            break
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--delay", type=float, default=3.0, help="seconds between requests")
    ap.add_argument("--out", type=Path, default=RAW_DIR / date.today().isoformat())
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    with httpx.Client(headers=HEADERS, timeout=30, follow_redirects=True) as client:
        picked: dict[str, dict] = {}
        for query, want in DEFAULT_QUERIES.items():
            for item in search(client, query, want, args.delay):
                picked.setdefault(item["prk"], item)
            print(f"search {query!r}: {len(picked)} products so far")
        (args.out / "_index.json").write_text(json.dumps(list(picked.values()), ensure_ascii=False, indent=1))

        for i, (prk, item) in enumerate(picked.items(), 1):
            path = args.out / f"{prk}.json"
            if path.exists():
                continue
            details = polite_get(client, f"{API}/details/", {"prk": prk, "source": "next_desktop"}, args.delay)
            details["_fetched_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            details["_query"] = item["query"]
            path.write_text(json.dumps(details, ensure_ascii=False))
            n = len((details.get("products_info") or {}).get("result", []))
            print(f"[{i}/{len(picked)}] {item['name1']}: {n} offers")


if __name__ == "__main__":
    main()
