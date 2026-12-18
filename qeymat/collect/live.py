"""Fetch one product from a pasted Torob link, on demand.

The raw response is saved under data/imported/ so the product survives a restart; data.py reads
those files next to the snapshot.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import httpx

from .torob import API, HEADERS

# On Vercel the code directory is read-only; only /tmp is writable (and lasts as long as the instance).
IMPORTED = (Path("/tmp/qeymat-imported") if os.environ.get("VERCEL")
            else Path(__file__).resolve().parents[2] / "data" / "imported")
# torob.com/p/<uuid>/<slug>/ ; the product key is the only part we need
_KEY = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_HOST = re.compile(r"^(?:https?://)?(?:www\.|m\.)?torob\.com/", re.I)


class LinkError(ValueError):
    """The text is not a Torob product link, or Torob did not return the product."""


def product_key(text: str) -> str:
    text = text.strip()
    m = _KEY.search(text)
    if not m or not (_HOST.match(text) or _KEY.fullmatch(text)):
        raise LinkError("این لینک صفحه‌ی یک محصول در ترب نیست. لینکی شبیه torob.com/p/… بگذار.")
    return m.group(0).lower()


def fetch(key: str, timeout: float = 20) -> Path:
    """Download Torob's details for one product and save it. Returns the saved file."""
    try:
        r = httpx.get(f"{API}/details/", params={"prk": key, "source": "next_desktop"},
                      headers=HEADERS, timeout=timeout, follow_redirects=True)
    except httpx.HTTPError as e:
        raise LinkError("ترب جواب نداد. چند لحظه بعد دوباره امتحان کن.") from e
    if r.status_code == 490:  # Torob's captcha page
        raise LinkError("ترب الان جلوی درخواست ما را گرفته و می‌پرسد «ربات هستی؟». چند دقیقه بعد دوباره امتحان کن.")
    if r.status_code == 404:
        raise LinkError("ترب این محصول را پیدا نکرد.")
    if r.status_code != 200:
        raise LinkError(f"ترب الان جواب نمی‌دهد (کد {r.status_code}). کمی بعد دوباره امتحان کن.")
    try:
        d = r.json()
    except ValueError as e:
        raise LinkError("جواب ترب قابل خواندن نبود. کمی بعد دوباره امتحان کن.") from e
    if not d.get("random_key"):
        raise LinkError("ترب این محصول را پیدا نکرد.")
    d["_fetched_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    d["_query"] = "link"
    IMPORTED.mkdir(parents=True, exist_ok=True)
    path = IMPORTED / f"{d['random_key']}.json"
    path.write_text(json.dumps(d, ensure_ascii=False))
    return path


# ---------------------------------------------------------------- search by name: «آیفون ۱۷» -> its variants on Torob

FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
# Words that are about money or wishes, not the product: the product name ends where these start.
_MONEY = re.compile(r"[،,؛.]|\b(?:قسط|قسطی|اقساط|ماهی|ماهانه|نقد|نقدی|وام|اعتبار|بودجه|پول|حقوق|سپرده|چک|حداکثر|زیر|تا|میلیون|تومن|تومان)\b")
_FILLER = re.compile(r"\b(?:می‌?\s?خوام|میخوام|میخواستم|می‌خواستم|یه|یک|بخرم|خرید|گوشی|موبایل|قیمت|لطفا|لطفاً|برام|دنبال|هستم|ام)\b")
# Persian spellings -> the words in our model names
_SYNONYMS = [("پرومکس", "pro max"), ("آیفون", "iphone"), ("ایفون", "iphone"), ("پرو", "pro"), ("مکس", "max"),
             ("پلاس", "plus"), ("اولترا", "ultra"), ("الترا", "ultra"), ("نوت", "note"), ("ردمی", "redmi"),
             ("پوکو", "poco"), ("مینی", "mini"), ("ایر", "air"), ("گلکسی", "galaxy"), ("اف ای", "fe")]
_BRANDS = {"Samsung": ("سامسونگ", "samsung", "گلکسی", "galaxy"), "Xiaomi": ("شیائومی", "شیامی", "xiaomi", "redmi", "ردمی", "poco", "پوکو"),
           "Apple": ("آیفون", "ایفون", "اپل", "iphone", "apple")}
_GENERIC = {"5g", "4g", "galaxy", "iphone", "samsung", "xiaomi", "apple", "gb", "tb", "g"}
_SIZES = {64, 128, 256, 512, 1024}


def product_query(text: str) -> str | None:
    """The product name in a free-text request («یه آیفون ۱۷ می‌خوام قسط ماهی ۲۰» -> «آیفون 17»), or None."""
    t = _FILLER.sub(" ", text.translate(FA_DIGITS))
    t = _MONEY.split(t, maxsplit=1)[0]
    t = re.sub(r"\s+", " ", t).strip()
    return t if re.search(r"\d", t) and re.search(r"[^\W\d_]", t) else None  # a model needs a number and a name


def _tokens(text: str) -> set[str]:
    t = text.translate(FA_DIGITS).lower()
    for fa, en in _SYNONYMS:
        t = t.replace(fa, f" {en} ")
    return set(re.findall(r"[a-z0-9]+", t))


_SEARCH_CACHE: dict[str, tuple[float, list[dict]]] = {}
SEARCH_TTL = 30 * 60  # Torob shows a captcha to anyone searching too often: the same query is asked once per half hour


def torob_search(query: str, timeout: float = 12) -> list[dict] | None:
    """Torob's search results as plain items, or None if Torob didn't answer (captcha, error, timeout)."""
    hit = _SEARCH_CACHE.get(query)
    if hit and time.time() - hit[0] < SEARCH_TTL:
        return hit[1]
    try:
        r = httpx.get(f"{API}/search/", params={"q": f"گوشی {query}", "page": 0, "size": 48, "source": "next_desktop"},
                      headers=HEADERS, timeout=timeout, follow_redirects=True)
        results = r.json().get("results", []) if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        results = None
    if results is None:
        return None
    items = []
    for it in results:
        shops = re.search(r"(\d+)\s*فروشگاه", (it.get("shop_text") or "").translate(FA_DIGITS))
        items.append({"product_id": it.get("random_key"), "title": it.get("name1") or "", "price": it.get("price"),
                      "shops": int(shops.group(1)) if shops else 1, "image": it.get("image_url")})
    _SEARCH_CACHE[query] = (time.time(), items)
    return items


def group_variants(query: str, items: list[dict]) -> list[dict]:
    """Items ({product_id, title, price, shops, image}) of the phone named in `query`, grouped by model, best first.

    Each group: {"brand", "model", "variants": [{product_id, title, storage_gb, ram_gb, registered, note, price, shops, image}]}.
    Only new phones with Torob's own title format; iPhones only not activated.
    """
    from .normalize import parse_title  # here, not at the top, to keep this module light for the link import

    want = _tokens(query)
    brands = [b for b, words in _BRANDS.items() if any(w in query.lower() for w in words)]
    storage = re.search(r"(\d+)\s*(?:گیگ|gb|g\b|ترا|tb)", query.lower())
    if storage:
        storage = int(storage.group(1)) * (1024 if re.search(r"ترا|tb", storage.group(0)) else 1)
    else:  # a bare «512» is a storage size too; a model number never is
        storage = next((int(n) for n in re.findall(r"\d+", query.translate(FA_DIGITS)) if int(n) in _SIZES), None)
    extra_ok = _GENERIC | {str(storage), "1"}  # «1 ترا»

    groups: dict[tuple, dict] = {}
    for item in items:
        name = item["title"]
        p = parse_title(name) if item["product_id"] and item["price"] and name.startswith("گوشی") else None
        if not p or re.search(r"استوک|کارکرده", name) or (brands and p["brand"] not in brands):
            continue
        if p["brand"] == "Apple" and ("نات اکتیو" not in p["variant_note"]
                                     or not re.fullmatch(r"iPhone \d+e?( Pro| Plus| Air| mini)?( Max)?", p["model"])):
            continue
        model_tokens = _tokens(p["model"])
        if not any(re.search(r"\d", t) for t in model_tokens & want):  # the model number must be what they typed
            continue
        g = groups.setdefault((p["brand"], p["model"]), {
            "brand": p["brand"], "model": p["model"], "variants": [],
            # words of the model they didn't type, and words they typed that the model lacks: fewer is closer
            "missing": len(model_tokens - want - _GENERIC) + len(want - model_tokens - extra_ok),
        })
        g["variants"].append(item | {
            "storage_gb": p["storage_gb"], "ram_gb": p["ram_gb"], "note": p["variant_note"],
            "registered": p["registered"] if p["brand"] == "Apple" else None,
        })
    out = []
    for g in groups.values():
        if storage and any(v["storage_gb"] == storage for v in g["variants"]):
            g["variants"] = [v for v in g["variants"] if v["storage_gb"] == storage]
        g["variants"].sort(key=lambda v: (v["storage_gb"] or 0, v["registered"] is False, -v["shops"]))
        g["shops"] = sum(v["shops"] for v in g["variants"])
        out.append(g)
    out.sort(key=lambda g: (g["missing"], -g["shops"]))
    return out[:4]


def search_variants(text: str, catalog: list[dict]) -> tuple[list[dict], str]:
    """-> (groups, source): Torob's live search, or our own `catalog` items when Torob doesn't answer."""
    query = product_query(text)
    if not query:
        return [], "none"
    items = torob_search(query)
    if items is None:
        return group_variants(query, catalog), "catalog"
    return group_variants(query, items), "torob"
