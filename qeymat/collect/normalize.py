"""Turn a raw Torob snapshot into data/products.json and data/offers.json.

    uv run python -m qeymat.collect.normalize                 # latest snapshot
    uv run python -m qeymat.collect.normalize data/raw/2026-12-17
"""
from __future__ import annotations

import fnmatch
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"

BRANDS = {"سامسونگ": "Samsung", "شیائومی": "Xiaomi", "پوکو": "Xiaomi", "اپل": "Apple", "آیفون": "Apple"}
FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
# Torob's canonical title: «گوشی سامسونگ (ویتنام) A36 5G | حافظه 256 رم 8 گیگابایت (بدون رجیستر)»,
# for iPhones «گوشی آیفون 17 پرو مکس | حافظه 256 گیگابایت دو سیم‌کارت نات اکتیو (بدون رجیستر)» or «… 1 ترابایت …»
TITLE_RE = re.compile(
    r"^گوشی\s+(?P<brand>\S+)(?P<pre>.*?)\s*\|\s*حافظه\s+(?P<storage>\d+)(?:\s+رم\s+(?P<ram>\d+))?\s+(?P<unit>گیگابایت|ترابایت)(?P<rest>.*)$"
)
MIN_OFFERS = 10
APPLE_MIN_OFFERS = 3  # unregistered iPhones are sold by only a handful of shops
# How sellers write an iPhone's registration (رجیستر) status; ai_offline uses these to check each listing.
_REG = r"(?:رجیستر|ریجستر|رجستر)"
UNREGISTERED = re.compile(rf"بدون\s*(?:کد\s*)?(?:گارانتی\s*و\s*)?{_REG}|نات\s*رج|نان\s*{_REG}|{_REG}ی?\s*نشده|non[\s-]*reg|not\s*reg", re.I)
REGISTERED = re.compile(rf"{_REG}ی?\s*\u200c?\s*شده|با\s*(?:کد\s*)?{_REG}|کد\s*{_REG}|{_REG}ی?\s*(?:شرکتی|گارانتی)", re.I)
IPHONE_WORDS = {"پرو": "Pro", "مکس": "Max", "پلاس": "Plus", "ایر": "Air", "مینی": "mini"}


def _apple(m: re.Match, pre: str) -> dict:
    """Torob's iPhone titles carry registration, activation and SIM after the storage; spell them out."""
    rest = m["rest"]
    model = "iPhone " + " ".join(IPHONE_WORDS.get(w, w) for w in pre.split())
    notes = []
    if "دو سیم" in rest:
        notes.append("دو سیم‌کارت")
    elif "بدون سیم" in rest:
        notes.append("بدون سیم‌کارت")
    notes.append("نات اکتیو" if re.search(r"نات\s*\u200c?\s*اکتیو", rest) else "اکتیو" if "اکتیو" in rest else "")
    registered = "بدون رجیستر" not in rest
    notes.append("رجیستر شده" if registered else "بدون رجیستر")
    return {"model": model, "variant_note": "، ".join(n for n in notes if n), "registered": registered}


def parse_title(name: str) -> dict | None:
    m = TITLE_RE.match(name.translate(FA_DIGITS).strip())
    if not m:
        return None
    pre = m["pre"].strip()
    notes = re.findall(r"\(([^)]+)\)", pre + m["rest"])
    model = re.sub(r"\([^)]*\)", "", pre).replace("دو سیم", "").strip()
    brand = BRANDS.get(m["brand"], m["brand"])
    if m["brand"] == "پوکو":
        model = f"Poco {model}"
    storage = int(m["storage"]) * (1024 if m["unit"] == "ترابایت" else 1)
    if m["brand"] == "آیفون":
        return {"brand": "Apple", "storage_gb": storage, "ram_gb": None, **_apple(m, pre)}
    return {
        "brand": brand,
        "model": re.sub(r"\s+", " ", model),
        "storage_gb": storage,
        "ram_gb": int(m["ram"]) if m["ram"] else None,
        "variant_note": "، ".join(notes + ([m["rest"].strip()] if m["rest"].strip() and "(" not in m["rest"] else [])),
        "registered": not any("بدون رجیستر" in n for n in notes + [m["rest"]]),
    }


def load_plans() -> list[dict]:
    return json.loads((DATA / "payment_plans.json").read_text())


def match_plan(provider: dict, plans: list[dict]) -> str | None:
    for p in plans:
        torob_name = p.get("torob_provider", p["provider"])  # name as Torob shows it, if it differs
        if provider["name"].replace("\u200c", "") != torob_name.replace("\u200c", ""):
            continue
        if any(fnmatch.fnmatch(provider["title"], pat) for pat in p["torob_titles"]):
            return p["plan_id"]
    return None


def normalize_details(d: dict, plans: list[dict], strict: bool = True) -> tuple[dict | None, list[dict], Counter, str | None]:
    """One Torob details response -> (product, offers, unmatched provider texts, skip reason).

    strict=True is the snapshot rule (new phones only, enough offers; iPhones only new and not activated). A pasted link uses
    strict=False: any product with at least one usable offer, titled as Torob titles it.
    """
    unmatched: Counter = Counter()
    name = d.get("name1") or ""
    parsed = parse_title(name)
    if strict:
        if parsed is None or "استوک" in name:
            return None, [], unmatched, "used or unparsed"
        if parsed["brand"] == "Apple" and not re.fullmatch(r"iPhone \d+e?( Pro| Plus| Air| mini)?( Max)?", parsed["model"]):
            return None, [], unmatched, "not an iPhone model"
        if parsed["brand"] == "Apple" and "نات اکتیو" not in parsed["variant_note"]:  # see APPLE_QUERIES in torob.py
            return None, [], unmatched, "activated iPhone"
    rows = [
        o for o in (d.get("products_info") or {}).get("result", [])
        if o.get("availability") and not o.get("is_price_unreliable") and o.get("price")
    ]
    min_offers = (APPLE_MIN_OFFERS if parsed and parsed["brand"] == "Apple" else MIN_OFFERS) if strict else 1
    if len(rows) < min_offers:
        return None, [], unmatched, f"{len(rows)} offers"
    if parsed is None:  # not a phone title Torob-style: keep the whole name as the model
        parsed = {"brand": "", "model": name, "storage_gb": None, "ram_gb": None, "variant_note": "",
                  "registered": "بدون رجیستر" not in name}
    if parsed["brand"] == "Apple" and parsed["registered"]:
        # Torob often leaves «بدون رجیستر» out of a new model's title while most sellers say it: go with the sellers
        unreg = sum(bool(UNREGISTERED.search(o.get("name1") or "")) for o in rows)
        if unreg * 2 > len(rows):
            parsed = {**parsed, "registered": False,
                      "variant_note": parsed["variant_note"].replace("رجیستر شده", "بدون رجیستر (طبق فروشنده‌ها)")}
    pid = d["random_key"]
    product = {
        "product_id": pid,
        "torob_title": name,
        **{k: v for k, v in parsed.items() if k != "registered"},
        "registered": parsed["registered"],
        "title_aliases": sorted({o["name1"] for o in rows}),
        "source_url": f"https://torob.com/p/{pid}/",
        "image_url": d.get("image_url"),
    }
    offers = []
    for o in rows:
        plan_ids, raw = [], []
        for prov in (o.get("installment") or {}).get("providers", []):
            pid_ = match_plan(prov, plans)
            if pid_:
                plan_ids.append(pid_)
            else:
                raw.append({"name": prov["name"], "title": prov["title"], "description": prov.get("description")})
                unmatched[(prov["name"], prov["title"])] += 1
        offers.append({
            "offer_id": o["prk"],
            "product_id": pid,
            "seller": o["shop_name"],
            "shop_id": o.get("shop_id"),
            "city": o.get("shop_name2"),
            "cash_price": o["price"],
            "payment_plans": sorted(set(plan_ids)),
            "plan_price": None,  # Torob shows one price per offer
            "raw_title": o["name1"],
            "warranty": o.get("name2") or "",
            "registered": parsed["registered"],
            "shop_score": o.get("shop_score"),
            "score_text": (o.get("score_info") or {}).get("score_text"),
            "installment_raw": raw,  # shop-specific plans, for LLM extraction
            "torobpay_cash_discount": (o.get("torobpay_cash_discount") or {}).get("amount"),  # meaning unconfirmed; not used
            "fetched_at": d.get("_fetched_at"),
            "source_url": f"https://torob.com/p/{pid}/",
        })
    return product, offers, unmatched, None


def main(snapshot: Path) -> None:
    plans = load_plans()
    products, offers = [], []
    unmatched = Counter()
    skipped = []
    for f in sorted(snapshot.glob("*-*.json")):
        d = json.loads(f.read_text())
        product, rows, um, why = normalize_details(d, plans)
        unmatched += um
        if product is None:
            skipped.append((d.get("name1"), why))
            continue
        products.append(product)
        offers.extend(rows)

    (DATA / "products.json").write_text(json.dumps(products, ensure_ascii=False, indent=1))
    (DATA / "offers.json").write_text(json.dumps(offers, ensure_ascii=False, indent=1))
    print(f"{len(products)} products, {len(offers)} offers -> data/")
    print("plans:", Counter(p for o in offers for p in o["payment_plans"]).most_common())
    print("skipped:", *skipped, sep="\n  ")
    print("unmatched provider texts (top 12):")
    for (n, t), c in unmatched.most_common(12):
        print(f"  {c:4} {n} | {t}")

if __name__ == "__main__":
    arg = Path(sys.argv[1]) if len(sys.argv) > 1 else max((DATA / "raw").iterdir())
    main(arg)
