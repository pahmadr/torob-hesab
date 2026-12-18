"""Local web app: JSON API over the engine plus a single static page.

    uv run uvicorn qeymat.api:app --reload
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import ai
from . import data
from .collect import live
from .data import DATA, load_offers, load_plans, load_products, offer_rows, title_checks
from .engine import Assumptions, Evaluation, UserConstraints, rank_sections

WEB = Path(__file__).parent / "web"
M = 1_000_000

# Where the money you don't spend today would otherwise sit. Monthly rates.
RATE_PRESETS = [
    {"id": "inflation", "label": "تورم", "rate": 0.047,
     "hint": "پول در حساب می‌ماند و تورم از ارزشش کم می‌کند (تورم ماهانه‌ی آبان ۱۴۰۵، مرکز آمار)",
     "source": "https://www.entekhab.ir/fa/amp/news/950616"},
    {"id": "deposit", "label": "سپرده‌ی بانکی", "rate": round(0.23 / 12, 4),
     "hint": "پول در سپرده می‌ماند و سود می‌گیرد (فرض: حدود ۲۳٪ در سال)", "source": ""},
    {"id": "zero", "label": "ارزشش ثابت", "rate": 0.0,
     "hint": "فرض می‌کنیم پول هیچ ارزشی از دست نمی‌دهد؛ آن‌وقت نقدی همیشه ارزان‌تر است", "source": ""},
]

app = FastAPI(title="ترب‌حساب")
app.mount("/logos", StaticFiles(directory=WEB / "logos"), name="logos")
app.mount("/phones", StaticFiles(directory=WEB / "phones"), name="phones")  # product photos from Torob, downscaled


def _limits(max_monthly: float | None, credit_cap: float | None, cash: float | None) -> UserConstraints:
    to_toman = lambda v: None if v is None else int(v * M)  # noqa: E731 (inputs are in million toman)
    return UserConstraints(max_monthly_payment=to_toman(max_monthly), credit_cap=to_toman(credit_cap), cash_on_hand=to_toman(cash))


def _ev(e: Evaluation) -> dict:
    o, p = e.offer, e.plan
    return {
        "offer_id": o.offer_id,
        "seller": o.seller,
        "cash_price": o.cash_price,
        "warranty": o.warranty,
        "source_url": o.source_url,
        "plan": {"id": p.plan_id, "provider": p.provider, "kind": p.kind, "n": p.n_installments,
                 "verified": p.verified, "guarantee": p.guarantee, "fee_estimated": p.fee_estimated},
        "real_price": e.real_price,
        "nominal_total": e.nominal_total,
        "upfront_today": e.upfront_today,
        "loan": e.financed,
        "installment": e.installment,
        "installment_gain_pct": e.installment_gain_pct,
        "hidden_fee_pct": e.hidden_fee_pct,
        "effective_annual_rate": e.effective_annual_rate,
        "subscription_fee": e.subscription_fee,
        "fee_mode": e.fee_mode_used,
        "gap_to_best": e.gap_to_best,
        "gap_to_best_pct": e.gap_to_best_pct,
        "payments": e.payments,
        "labels": e.labels,
    }


@lru_cache
def _other_methods(product_id: str) -> list[dict]:
    """Shop-specific installment offers whose terms are too vague to compute, grouped by method."""
    from .data import EXCLUDED_STATUSES
    checks = title_checks()
    groups: dict[tuple, dict] = {}
    for row in offer_rows():
        if row["product_id"] != product_id or checks.get(row["offer_id"], {}).get("status") in EXCLUDED_STATUSES:
            continue
        for r in row.get("installment_raw") or []:
            g = groups.setdefault((r["name"], r["title"]), {
                "provider": r["name"], "title": r["title"], "description": (r.get("description") or "").strip(),
                "sellers": [], "min_price": None,
            })
            g["sellers"].append(row["seller"])
            g["min_price"] = min(g["min_price"] or row["cash_price"], row["cash_price"])
    return sorted(groups.values(), key=lambda g: (-len(g["sellers"]), g["min_price"]))


@lru_cache
def _offer_extras() -> dict[str, dict]:
    """City and shop score live only in the JSON, not in the engine model."""
    return {
        row["offer_id"]: {"city": row.get("city"), "shop_score": row.get("shop_score"), "score_text": row.get("score_text")}
        for row in offer_rows()
    }


def _image(p: dict) -> str | None:
    """Local downscaled photo for snapshot phones, Torob's own image for pasted links."""
    local = WEB / "phones" / f"{p['product_id']}.webp"
    return f"/phones/{local.name}" if local.exists() else p.get("image_url")


def _clear_caches() -> None:
    data.reload()
    _other_methods.cache_clear()
    _offer_extras.cache_clear()


@app.get("/")
@app.get("/p/{product_id}")  # result page; the same single-page app routes on the client
def index(product_id: str | None = None) -> FileResponse:
    return FileResponse(WEB / "index.html")


@app.get("/torob")  # design mockup: Torob's home page with a «ترب‌حساب» shortcut that opens this app
def torob_home() -> FileResponse:
    return FileResponse(WEB / "torob.html")


@app.get("/api/meta")
def meta() -> dict:
    offers = load_offers()
    counts: dict[str, int] = {}
    for o in offers:
        counts[o.product_id] = counts.get(o.product_id, 0) + 1
    fetched = json.loads((DATA / "offers.json").read_text())[0].get("fetched_at", "")
    plans_raw = json.loads((DATA / "payment_plans.json").read_text())
    return {
        "products": [
            {k: p[k] for k in ("product_id", "brand", "model", "storage_gb", "ram_gb", "variant_note", "torob_title", "source_url")}
            | {"offers": counts.get(p["product_id"], 0), "image": _image(p), "imported": p.get("imported", False)}
            for p in load_products().values()
        ],
        "plans": [
            {k: p.get(k) for k in ("plan_id", "provider", "kind", "verified", "fee_estimated", "guarantee",
                                    "down_payment_pct", "n_installments", "annual_interest", "upfront_fee_pct",
                                    "credit_cap", "source_url", "checked_at", "note")}
            for p in plans_raw
        ],
        "rate_presets": RATE_PRESETS,
        "fetched_at": fetched,
    }


@app.get("/api/overview")
def overview(
    rate: float = Query(0.047, ge=0, le=0.2),
    max_monthly: float | None = None,
    credit_cap: float | None = None,
    cash: float | None = None,
) -> list[dict]:
    res = rank_sections(load_offers(), load_plans(), _limits(max_monthly, credit_cap, cash), Assumptions(rate), top=1)
    products = load_products()
    cheapest: dict[str, int] = {}
    for o in load_offers():
        cheapest[o.product_id] = min(cheapest.get(o.product_id, o.cash_price), o.cash_price)
    out = []
    for pid, s in res.items():
        best = s["main"][0] if s["main"] else None
        out.append({
            "product_id": pid,
            "title": products[pid]["torob_title"],
            "cheapest_cash": cheapest[pid],
            "best": _ev(best) if best else None,
            "best_loan": _ev(s["loans"][0]) if s["loans"] else None,
        })
    return out


@app.get("/api/product/{product_id}")
def product(
    product_id: str,
    rate: float = Query(0.047, ge=0, le=0.2),
    max_monthly: float | None = None,
    credit_cap: float | None = None,
    cash: float | None = None,
    top: int = Query(15, ge=1, le=200),
) -> dict:
    products = load_products()
    if product_id not in products:
        raise HTTPException(404, "product not found")
    offers = [o for o in load_offers() if o.product_id == product_id]
    res = rank_sections(offers, load_plans(), _limits(max_monthly, credit_cap, cash), Assumptions(rate))
    sections = res.get(product_id, {"main": [], "loans": []})
    cash_prices = sorted(o.cash_price for o in offers)
    # best offer for each payment method: the comparison the user actually needs
    by_method: dict[str, Evaluation] = {}
    for e in sections["main"] + sections["loans"]:
        by_method.setdefault(e.plan.plan_id, e)
    methods = sorted(by_method.values(), key=lambda e: e.real_price)
    main, loans = [_ev(e) for e in sections["main"][:top]], [_ev(e) for e in sections["loans"][:top]]
    methods_out = [_ev(e) for e in methods]
    for e in main + loans + methods_out:
        e.update(_offer_extras().get(e["offer_id"], {}))
    # stores ranked within each payment method (sections are already sorted by real price)
    by_method: dict[str, dict] = {}
    for e in sections["main"] + sections["loans"]:
        by_method.setdefault(e.plan.plan_id, {"total": 0, "offers": []})
        bm = by_method[e.plan.plan_id]
        bm["total"] += 1
        if len(bm["offers"]) < top:
            bm["offers"].append(e)
    extras = _offer_extras()
    by_method_out = {
        pid: {"total": bm["total"], "offers": [_ev(e) | extras.get(e.offer.offer_id, {}) for e in bm["offers"]]}
        for pid, bm in by_method.items()
    }
    return {
        "product": products[product_id] | {"title_aliases": None},
        "by_method": by_method_out,
        "cheapest_cash": cash_prices[0] if cash_prices else None,
        "offers": len(offers),
        "methods": methods_out,
        "other_methods": _other_methods(product_id),
        "main": main,
        "loans": loans,
        "main_total": len(sections["main"]),
    }


class LinkBody(BaseModel):
    url: str


@app.post("/api/import")
def import_link(body: LinkBody) -> dict:
    """A pasted Torob link -> product_id. Fetches live prices unless the phone is already in the snapshot."""
    try:
        key = live.product_key(body.url[:500])
        if key in load_products() and not load_products()[key].get("imported"):
            return {"product_id": key, "fetched": False}
        live.fetch(key)
    except live.LinkError as e:
        raise HTTPException(422, str(e)) from e
    _clear_caches()
    if key not in load_products() or not any(o.product_id == key for o in load_offers()):
        raise HTTPException(422, "ترب الان هیچ فروشنده‌ی موجودی برای این محصول نشان نمی‌دهد.")
    return {"product_id": key, "fetched": True}


# ---------------------------------------------------------------- AI layer


class AskBody(BaseModel):
    text: str


@app.post("/api/ask")
def ask(body: AskBody) -> dict:
    """Free text -> filters. Claude if available, rules otherwise. The page then calls the normal endpoints."""
    text = body.text.strip()[:500]
    if not text:
        raise HTTPException(400, "empty request")
    known = load_products()
    with ThreadPoolExecutor(1) as pool:  # Torob's search runs while the AI reads the request
        found = pool.submit(live.search_variants, text, _catalog_items())
        need, source, error = ai.parse_need(text, known)
        groups, found_in = found.result()
    for g in groups:
        for v in g["variants"]:
            p = known.get(v["product_id"])
            v["in_catalog"] = bool(p and not p.get("imported"))
            if p and p.get("brand") == "Apple":  # our label: registration as the sellers state it
                v["registered"], v["note"] = p["registered"], p["variant_note"]
            if p:
                v["image"] = _image(p)
    preset = next(p for p in RATE_PRESETS if p["id"] == need["money_place"])
    return {"need": need, "rate": preset["rate"], "source": source, "error": error, "torob": groups, "torob_source": found_in}


def _catalog_items() -> list[dict]:
    """Our own phones in the shape of Torob's search results, for when Torob doesn't answer."""
    offers: dict[str, list[int]] = {}
    for o in load_offers():
        offers.setdefault(o.product_id, []).append(o.cash_price)
    return [{"product_id": pid, "title": p["torob_title"], "price": min(offers[pid]), "shops": len(offers[pid]), "image": None}
            for pid, p in load_products().items() if pid in offers]


_explanations: dict[tuple, dict] = {}


@app.get("/api/explain/{product_id}")
def explain(
    product_id: str,
    rate: float = Query(0.047, ge=0, le=0.2),
    max_monthly: float | None = None,
    credit_cap: float | None = None,
    cash: float | None = None,
) -> dict:
    """Two or three Persian sentences on the best choice, from engine numbers only. Cached per input."""
    key = (product_id, round(rate, 4), max_monthly, credit_cap, cash)
    if key in _explanations:
        return _explanations[key]
    d = product(product_id, rate, max_monthly, credit_cap, cash, top=10)
    label = next((p["label"] for p in RATE_PRESETS if abs(p["rate"] - rate) < 0.0006), "نرخ انتخابی کاربر")
    facts = ai.explain_facts(d["product"]["torob_title"], rate, label, d["cheapest_cash"], d["main"], d["loans"])
    text, source, note = ai.explain(facts)
    out = {"text": text, "source": source, "note": note}
    if source == "claude":
        _explanations[key] = out
    return out


@app.get("/api/title-checks")
def title_check_report() -> dict:
    """Offers dropped by the title check, for the "behind the scenes" view."""
    checks = title_checks()
    dropped = [{"offer_id": k} | v for k, v in checks.items() if v["status"] in ("mismatch", "used")]
    by_claude = [{"offer_id": k} | v for k, v in checks.items() if v["by"] == "claude"]
    return {"checked": len(checks), "dropped": dropped, "claude": by_claude}
