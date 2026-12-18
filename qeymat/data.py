"""Load the normalized JSON tables into engine models."""
from __future__ import annotations

import json
from dataclasses import fields
from datetime import date
from functools import lru_cache
from pathlib import Path

from .engine import Offer, PaymentPlan

DATA = Path(__file__).resolve().parents[1] / "data"


def _build(cls, row: dict):
    names = {f.name for f in fields(cls)}
    kw = {k: v for k, v in row.items() if k in names}
    if cls is Offer:
        kw["payment_plans"] = tuple(kw.get("payment_plans", ()))
        kw.pop("fetched_at", None)  # kept as text in JSON; not used by the engine
    if cls is PaymentPlan and kw.get("checked_at"):
        kw["checked_at"] = date.fromisoformat(kw["checked_at"])
    return cls(**kw)


@lru_cache
def _imported() -> tuple[list[dict], list[dict]]:
    """Products added from a pasted Torob link (raw responses in data/imported/)."""
    from .collect.live import IMPORTED
    from .collect.normalize import load_plans as raw_plans, normalize_details
    products, offers = [], []
    plans = raw_plans()
    for f in sorted(IMPORTED.glob("*.json")):
        product, rows, _, _ = normalize_details(json.loads(f.read_text()), plans, strict=False)
        if product:
            products.append(product | {"imported": True})
            offers.extend(rows)
    return products, offers


@lru_cache
def offer_rows() -> tuple[dict, ...]:
    """Every offer as stored in JSON (snapshot first, then pasted links), with fields the engine drops."""
    snap = json.loads((DATA / "offers.json").read_text())
    known = {o["product_id"] for o in snap}
    return tuple(snap + [o for o in _imported()[1] if o["product_id"] not in known])


@lru_cache
def load_products() -> dict[str, dict]:
    out = {p["product_id"]: p for p in json.loads((DATA / "products.json").read_text())}
    for p in _imported()[0]:
        out.setdefault(p["product_id"], p)
    return out


def reload() -> None:
    """Forget cached tables after a product is imported."""
    for f in (_imported, offer_rows, load_products, load_offers, title_checks):
        f.cache_clear()


EXCLUDED_STATUSES = ("mismatch", "used")


@lru_cache
def title_checks() -> dict[str, dict]:
    """Result of `python -m qeymat.ai_offline check-titles`; empty if it hasn't been run."""
    path = DATA / "title_checks.json"
    checks = json.loads(path.read_text()) if path.exists() else {}
    products, offers = _imported()
    if offers:  # products added from Torob on demand get the same rules (no AI: it would slow the page)
        from .ai_offline import rule_results
        checks = {**rule_results({p["product_id"]: p for p in products}, offers)[0], **checks}
    return checks


@lru_cache
def load_offers() -> tuple[Offer, ...]:
    """Offers, minus those whose seller title is a different product or a used phone."""
    checks = title_checks()
    return tuple(
        _build(Offer, o) for o in offer_rows()
        if checks.get(o["offer_id"], {}).get("status") not in EXCLUDED_STATUSES
    )


@lru_cache
def load_plans() -> dict[str, PaymentPlan]:
    return {p["plan_id"]: _build(PaymentPlan, p) for p in json.loads((DATA / "payment_plans.json").read_text())}
