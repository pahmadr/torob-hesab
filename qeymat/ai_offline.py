"""Offline AI jobs over the collected snapshot. Run after normalize.

    uv run python -m qeymat.ai_offline check-titles     # -> data/title_checks.json (used by the loader)
    uv run python -m qeymat.ai_offline extract-plans    # -> data/extracted_plans.json (for manual review)

check-titles runs rules first and sends only the titles the rules can't decide to Claude, one request per product.
Without credentials it still writes the rule results and marks the rest "unchecked" (kept).
"""
from __future__ import annotations

import json
import statistics
import re
import sys
from collections import Counter, defaultdict

from .ai import FA_DIGITS, AIUnavailable, call_json
from .collect.normalize import REGISTERED, UNREGISTERED
from .data import DATA

SIZES = {32, 64, 128, 256, 512, 1024}
USED = re.compile(r"استوک|کارکرده|ریفربیش|رفربیش|اوپن ?باکس|open ?box|refurb|دست ?دوم", re.I)

# iPhones: Torob lists registered and unregistered ones as separate products, but sellers mix them up.
NOT_ACTIVE = re.compile(r"(?:نات|نان)\s*\u200c?\s*اکتیو|not[\s-]*activ\w*|non[\s-]*activ\w*|اکتیو\s*نشده", re.I)
ACTIVE = re.compile(r"اکتیو|activ", re.I)
REPLICA = re.compile(r"طرح\s*(?:اصلی|آیفون|اپل)|کپی|replica|فیک|high\s*copy", re.I)
IPHONE_NO = re.compile(r"(?:iphone|آیفون|ایفون)\s*(\d{2})(?!\d)", re.I)


def apple_check(t: str, product: dict) -> tuple[str, str] | None:
    """Mismatches a storage match can't see on an iPhone: model, registration, activation, replicas."""
    if REPLICA.search(t):
        return "mismatch", "طرح یا کپی، اصل نیست"
    model = product["model"]  # «iPhone 17 Pro Max»
    number = re.search(r"\d+", model)[0]
    other = {n for n in IPHONE_NO.findall(t) if n != number}
    if other and number not in IPHONE_NO.findall(t):
        return "mismatch", f"عنوان آیفون {', '.join(sorted(other))} است، کالا آیفون {number}"
    for word, pattern in (("Max", r"max|مکس"), ("Pro", r"pro|پرو"), ("Plus", r"plus|پلاس")):
        if (word in model) != bool(re.search(pattern, t, re.I)):
            return "mismatch", f"مدل عنوان با {model} نمی‌خواند ({word})"
    if UNREGISTERED.search(t):
        if product["registered"]:
            return "mismatch", "عنوان بدون رجیستر است، کالا رجیستر شده"
    elif REGISTERED.search(t) and not product["registered"]:
        return "mismatch", "عنوان رجیستر شده است، کالا بدون رجیستر"
    if ACTIVE.search(NOT_ACTIVE.sub("", t)):
        return "mismatch", "اکتیو شده (کارکرده حساب می‌شود)"
    return None


def rule_check(title: str, product: dict) -> tuple[str, str]:
    """-> (status, reason). status: ok | mismatch | used | ambiguous"""
    t = title.translate(FA_DIGITS)
    if USED.search(t):
        return "used", "کالای کارکرده یا استوک"
    if product.get("brand") == "Apple" and (verdict := apple_check(t, product)):
        return verdict
    sizes = {int(n) for n in re.findall(r"(?<!\d)(\d{2,4})(?!\d)", t) if int(n) in SIZES}
    if "1TB" in t.upper() or "ترابایت" in t:
        sizes.add(1024)
    storage = product.get("storage_gb")
    if storage is None:  # a pasted link that isn't a Torob-style phone title: nothing to compare
        return "ambiguous", "حافظه‌ی کالا معلوم نیست"
    if storage in sizes:
        return "ok", f"حافظه‌ی {storage} در عنوان"
    if sizes:
        return "mismatch", f"عنوان حافظه‌ی {', '.join(map(str, sorted(sizes)))} گیگ دارد، کالا {storage} گیگ است"
    return "ambiguous", "حافظه در عنوان نیامده"


TITLES_SYSTEM = """You check whether sellers' raw listing titles on an Iranian price comparison site are the same \
phone as a catalog product. Same means: same brand and model (e.g. A17 vs A17 5G vs A17s are different), and nothing \
in the title contradicts the catalog's storage, RAM or variant. A title that simply doesn't mention storage or RAM can \
still be the same product, and so can a title that leaves out a 4G/5G suffix when nothing in it points to the other \
network version. Mark used, refurbished, open-box or display units as not the same. Be strict about model \
names but not about word order, Persian/English spelling, color or warranty text."""

TITLES_SCHEMA = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "same_product": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["index", "same_product", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["verdicts"],
    "additionalProperties": False,
}


def rule_results(products: dict[str, dict], offers: list[dict], old: dict | None = None) -> tuple[dict, dict]:
    """The rules, without the AI: -> (results by offer_id, ambiguous offers by product_id).
    Earlier AI verdicts in `old` are kept for unchanged titles."""
    old = old or {}
    results: dict[str, dict] = {}
    ambiguous: dict[str, list[dict]] = defaultdict(list)
    for o in offers:
        prev = old.get(o["offer_id"])
        if prev and prev["raw_title"] == o["raw_title"] and prev["by"] == "claude":
            results[o["offer_id"]] = prev  # keep earlier AI verdicts; only new titles cost a request
            continue
        status, reason = rule_check(o["raw_title"], products[o["product_id"]])
        if status == "ambiguous":
            ambiguous[o["product_id"]].append(o)
        else:
            results[o["offer_id"]] = {"status": status, "by": "rules", "reason": reason, "raw_title": o["raw_title"]}

    # A registered iPhone listed far below its siblings, without saying it's registered, is almost surely unregistered
    by_product: dict[str, list[dict]] = defaultdict(list)
    for o in offers:
        by_product[o["product_id"]].append(o)
    for pid, rows in by_product.items():
        p = products[pid]
        if p.get("brand") != "Apple" or not p["registered"]:
            continue
        median = statistics.median(o["cash_price"] for o in rows)
        for o in rows:
            r = results.get(o["offer_id"])
            if (r and r["status"] == "ok" and o["cash_price"] < 0.85 * median
                    and not REGISTERED.search(o["raw_title"].translate(FA_DIGITS))):
                results[o["offer_id"]] = {**r, "status": "mismatch", "by": "rules",
                                          "reason": "خیلی ارزان‌تر از بقیه و رجیستر بودنش را نگفته؛ احتمالاً بدون رجیستر"}
    return results, ambiguous


def check_titles() -> None:
    products = {p["product_id"]: p for p in json.loads((DATA / "products.json").read_text())}
    offers = json.loads((DATA / "offers.json").read_text())
    path = DATA / "title_checks.json"
    results, ambiguous = rule_results(products, offers, json.loads(path.read_text()) if path.exists() else {})

    error = None
    for pid, rows in ambiguous.items():
        p = products[pid]
        listing = "\n".join(f"{i}. {o['raw_title']}" for i, o in enumerate(rows))
        try:
            out = call_json(
                TITLES_SYSTEM,
                f"Catalog product: {p['torob_title']} (brand {p['brand']}, model {p['model']}, "
                f"storage {p['storage_gb']}GB, RAM {p.get('ram_gb')}GB, variant {p.get('variant_note') or '-'})\n\n"
                f"Seller titles:\n{listing}",
                TITLES_SCHEMA,
            )
            verdicts = {v["index"]: v for v in out["verdicts"] if 0 <= v["index"] < len(rows)}
        except AIUnavailable as e:
            error, verdicts = str(e), {}
        for i, o in enumerate(rows):
            v = verdicts.get(i)
            if v is None:
                results[o["offer_id"]] = {"status": "unchecked", "by": "none", "reason": "حافظه در عنوان نیامده؛ بررسی نشد", "raw_title": o["raw_title"]}
            else:
                results[o["offer_id"]] = {"status": "ok" if v["same_product"] else "mismatch", "by": "claude",
                                          "reason": v["reason"], "raw_title": o["raw_title"]}

    path.write_text(json.dumps(results, ensure_ascii=False, indent=1))
    print(Counter((r["status"], r["by"]) for r in results.values()))
    for r in results.values():
        if r["status"] in ("mismatch", "used"):
            print(f"  {r['status']:8} [{r['by']}] {r['raw_title'][:90]} — {r['reason']}")
    if error:
        print(f"Claude not used: {error}")


PLANS_SYSTEM = """You read short installment-plan blurbs that Iranian online shops attach to their offers, and \
extract only what the text states. Never assume terms that are not written. If a term is a range (e.g. "3 to 36 \
months", "2 to 5 percent"), report the range ends. Percent "سود" without a period is ambiguous between monthly and \
annual: put it in interest_text and leave the numeric fields null. Set can_compute true only if the text alone gives \
the number of installments, the down payment (or says there is none) and the interest or says there is none."""

PLANS_SCHEMA = {
    "type": "object",
    "properties": {
        "plans": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "kind": {"type": "string", "enum": ["bnpl", "bank_loan", "shop_credit", "credit_platform", "unclear"]},
                    "installments_min": {"type": ["integer", "null"]},
                    "installments_max": {"type": ["integer", "null"]},
                    "down_payment_pct": {"type": ["number", "null"]},
                    "annual_interest_pct": {"type": ["number", "null"]},
                    "interest_text": {"type": ["string", "null"]},
                    "credit_cap_million_toman": {"type": ["number", "null"]},
                    "guarantee": {"type": ["string", "null"]},
                    "eligibility": {"type": ["string", "null"]},
                    "can_compute": {"type": "boolean"},
                    "missing": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["index", "kind", "installments_min", "installments_max", "down_payment_pct",
                             "annual_interest_pct", "interest_text", "credit_cap_million_toman", "guarantee",
                             "eligibility", "can_compute", "missing"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["plans"],
    "additionalProperties": False,
}


def extract_plans() -> None:
    offers = json.loads((DATA / "offers.json").read_text())
    texts: dict[tuple, int] = Counter()
    for o in offers:
        for r in o.get("installment_raw") or []:
            texts[(r["name"], r["title"], (r.get("description") or "").strip())] += 1
    items = sorted(texts.items(), key=lambda kv: -kv[1])
    listing = "\n".join(f"{i}. shop/provider: {n} | badge: {t} | description: {d or '-'}" for i, ((n, t, d), _) in enumerate(items))
    try:
        out = call_json(PLANS_SYSTEM, listing, PLANS_SCHEMA, effort="medium", max_tokens=16000)
    except AIUnavailable as e:
        print(f"Claude not available: {e}")
        return
    by_index = {p["index"]: p for p in out["plans"]}
    rows = []
    for i, ((n, t, d), count) in enumerate(items):
        rows.append({"provider": n, "badge": t, "description": d, "offers": count,
                     "extracted": by_index.get(i), "reviewed": False})
    (DATA / "extracted_plans.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    ok = sum(1 for r in rows if r["extracted"] and r["extracted"]["can_compute"])
    print(f"{len(rows)} shop plan texts -> data/extracted_plans.json; {ok} have enough terms to compute; "
          "none are used in ranking until reviewed")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    {"check-titles": check_titles, "extract-plans": extract_plans}.get(cmd, lambda: print(__doc__))()
