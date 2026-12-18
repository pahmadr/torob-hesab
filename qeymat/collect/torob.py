"""Collect a snapshot of phone offers from Torob's public JSON API.

Saves raw responses only; normalization is a separate step (normalize.py) so it can be re-run
without hitting Torob again.

    uv run python -m qeymat.collect.torob            # default brands
    uv run python -m qeymat.collect.torob --delay 5
    uv run python -m qeymat.collect.torob --apple --out data/raw/2026-12-17   # add new iPhones to a snapshot
"""
from __future__ import annotations

import argparse
import json
import random
import re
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
DEFAULT_QUERIES = {
    "گوشی سامسونگ": 12,
    "گوشی شیائومی": 8,
}
# iPhones (--apple): Torob lists each model as separate products by registration («(بدون رجیستر)» = not
# registered, no tag = registered), activation («اکتیو» / «نات اکتیو») and SIM. We keep new, not-activated,
# Torob-titled iPhones («گوشی آیفون …»; not «استوک», not «گوشی طرح اپل» replicas) sold by enough shops.
APPLE_QUERIES = [
    "گوشی آیفون 16", "گوشی آیفون 17", "گوشی آیفون 17 پرو مکس", "گوشی آیفون 18 پرو",
    "گوشی آیفون بدون رجیستر", "گوشی آیفون 17 بدون رجیستر",
]
APPLE_MIN_SHOPS = 4
FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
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


def search_apple(client: httpx.Client, delay: float) -> list[dict]:
    picked: dict[str, dict] = {}
    for query in APPLE_QUERIES:
        data = polite_get(client, f"{API}/search/", {"q": query, "page": 0, "size": 24, "source": "next_desktop"}, delay)
        for item in data.get("results", []):
            name, key = item.get("name1", ""), item.get("random_key")
            shop_text = (item.get("shop_text") or "").translate(FA_DIGITS)
            m = re.search(r"(\d+)\s*فروشگاه", shop_text)
            if (not key or not item.get("price") or not name.startswith("گوشی آیفون") or "استوک" in name
                    or "نات اکتیو" not in name or not m or int(m.group(1)) < APPLE_MIN_SHOPS):
                continue
            picked.setdefault(key, {"prk": key, "name1": name, "price": item["price"], "shop_text": item.get("shop_text"), "query": query})
        print(f"search {query!r}: {len(picked)} iPhones so far")
    return list(picked.values())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--delay", type=float, default=3.0, help="seconds between requests")
    ap.add_argument("--out", type=Path, default=RAW_DIR / date.today().isoformat())
    ap.add_argument("--apple", action="store_true", help="collect new iPhones instead of the default brands")
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    with httpx.Client(headers=HEADERS, timeout=30, follow_redirects=True) as client:
        index_path = args.out / "_index.json"
        index = {i["prk"]: i for i in json.loads(index_path.read_text())} if index_path.exists() else {}
        picked: dict[str, dict] = {}
        if args.apple:
            picked = {i["prk"]: i for i in search_apple(client, args.delay)}
        else:
            for query, want in DEFAULT_QUERIES.items():
                for item in search(client, query, want, args.delay):
                    picked.setdefault(item["prk"], item)
                print(f"search {query!r}: {len(picked)} products so far")
        index.update(picked)  # adding to an existing snapshot keeps what is already there
        index_path.write_text(json.dumps(list(index.values()), ensure_ascii=False, indent=1))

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
