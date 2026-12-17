"""Deterministic money engine. The only place in the system where a money figure is produced.

real price = U + D + sum_k I_k / (1+r)^(d_k/30), d_k = days from purchase to installment k
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
from typing import Iterable

import jdatetime

from .models import CASH, Assumptions, Evaluation, Offer, PaymentPlan, UserConstraints

LABEL_INSTALLMENT_WINS = "از خرید نقدی ارزان‌تر درمی‌آید"
LABEL_CASH_WINS = "از خرید نقدی گران‌تر درمی‌آید"
LABEL_CREDIT_CHECK = "نیاز به اعتبارسنجی"
LABEL_UNVERIFIED = "شرایط را سایت وام‌دهنده تأیید نکرده"
HIDDEN_FEE_THRESHOLD = 0.005  # below 0.5% we don't flag it


def subscription_fee(plan: PaymentPlan, loan: int) -> int:
    """Credit-plan fee for a loan of this size: from the tier table if known, else a share of the loan."""
    if plan.fee_tiers:
        for max_loan, fee in plan.fee_tiers:
            if loan <= max_loan:
                return fee
        max_loan, fee = plan.fee_tiers[-1]
        return round(loan * fee / max_loan)  # above the last tier: same ratio as the last tier
    return round(loan * plan.upfront_fee_pct)


def _has_subscription(plan: PaymentPlan) -> bool:
    return bool(plan.fee_tiers or plan.upfront_fee_pct)


def schedule_detail(base_price: int, plan: PaymentPlan, fee_mode: str | None = None) -> tuple[int, int, list[int], int]:
    """Return (upfront_today, loan, installments, subscription_fee) in Toman.

    Flat-fee plans split financed * (1 + fee_pct) equally; loans with annual_interest are amortized
    (equal payments, monthly rate = annual / 12, the way Iranian lenders quote it).
    When the subscription fee is deducted from the loan, the loan has to be larger so that what is left
    still covers the price: loan - fee(loan) = financed. Interest is then paid on the fee too.
    The last installment absorbs rounding.
    """
    if plan.is_cash:
        return base_price + plan.upfront_fee, 0, [], 0
    mode = fee_mode or ("upfront" if plan.fee_mode == "either" else plan.fee_mode)
    down = round(base_price * plan.down_payment_pct)
    financed = base_price - down
    loan, fee = financed, 0
    if _has_subscription(plan):
        if mode == "deducted":
            for _ in range(60):
                nxt = financed + subscription_fee(plan, loan)
                if nxt == loan:
                    break
                loan = nxt
        fee = subscription_fee(plan, loan)
    n = plan.n_installments
    if plan.annual_interest:
        i = plan.annual_interest / 12
        to_repay = round(loan * i / (1 - (1 + i) ** -n) * n)
    else:
        to_repay = round(loan * (1 + plan.fee_pct))
    each = to_repay // n
    installments = [each] * n
    installments[-1] += to_repay - each * n
    upfront = plan.upfront_fee + down + (fee if mode == "upfront" else 0)
    return upfront, loan, installments, fee


def schedule(base_price: int, plan: PaymentPlan, fee_mode: str | None = None) -> tuple[int, int, list[int]]:
    """Return (upfront_today, loan, installments) in Toman."""
    upfront, loan, installments, _ = schedule_detail(base_price, plan, fee_mode)
    return upfront, loan, installments


def _jalali_month_end(year: int, month: int) -> date:
    year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    nxt = jdatetime.date(year + month // 12, month % 12 + 1, 1)
    return (nxt - timedelta(days=1)).togregorian()


def due_days(plan: PaymentPlan, as_of: date | None = None) -> list[float]:
    """Days from purchase to each installment."""
    if plan.due == "month_end":
        today = as_of or date.today()
        j = jdatetime.date.fromgregorian(date=today)
        return [(_jalali_month_end(j.year, j.month + k) - today).days for k in range(1, plan.n_installments + 1)]
    return [k * plan.interval_days for k in range(1, plan.n_installments + 1)]


def present_value(upfront: int, installments: list[int], days: list[float], monthly_rate: float) -> float:
    return upfront + sum(amount / (1 + monthly_rate) ** (d / 30) for amount, d in zip(installments, days))


def effective_annual_rate(reference_cash: int, upfront: int, installments: list[int], days: list[float]) -> float | None:
    """Annual rate at which this plan's payments are worth exactly the reference cash price today.

    This is the cost of the "loan" the plan gives you compared with paying the cheapest cash price.
    """
    if not installments:
        return None
    borrowed = reference_cash - upfront
    if borrowed <= 0:
        return None  # you pay more than the cash price today: not a loan

    def npv(m: float) -> float:
        return present_value(upfront, installments, days, m) - reference_cash

    lo, hi = -0.9, 10.0  # monthly rate bounds
    if npv(lo) < 0 or npv(hi) > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        if npv(mid) > 0:
            lo = mid
        else:
            hi = mid
    monthly = (lo + hi) / 2
    return (1 + monthly) ** 12 - 1


def evaluate_options(offer: Offer, plan: PaymentPlan, cheapest_cash: int, assumptions: Assumptions) -> list[Evaluation]:
    """One evaluation per way the buyer may pay the subscription (both, when fee_mode is "either")."""
    modes = ["upfront", "deducted"] if plan.fee_mode == "either" and _has_subscription(plan) else [None]
    return [_evaluate(offer, plan, cheapest_cash, assumptions, m) for m in modes]


def evaluate(offer: Offer, plan: PaymentPlan, cheapest_cash: int, assumptions: Assumptions) -> Evaluation:
    """Cheapest way to pay this offer with this plan, ignoring user limits."""
    best = min(evaluate_options(offer, plan, cheapest_cash, assumptions), key=lambda e: e.real_price)
    return with_rate(best, cheapest_cash)


def with_rate(ev: Evaluation, cheapest_cash: int) -> Evaluation:
    upfront, *rest = ev.payments
    rate = effective_annual_rate(cheapest_cash, upfront[1], [a for _, a in rest], [d for d, _ in rest])
    return replace(ev, effective_annual_rate=rate)


def _evaluate(offer: Offer, plan: PaymentPlan, cheapest_cash: int, assumptions: Assumptions, fee_mode: str | None) -> Evaluation:
    base = offer.cash_price if plan.is_cash else (offer.plan_price or offer.cash_price)
    upfront, loan, installments, fee = schedule_detail(base, plan, fee_mode)
    r = assumptions.monthly_discount_rate
    days = due_days(plan, assumptions.as_of)
    real = present_value(upfront, installments, days, r)
    mode_used = "" if not fee else (fee_mode or ("upfront" if plan.fee_mode == "either" else plan.fee_mode))
    return Evaluation(
        offer=offer,
        plan=plan,
        base_price=base,
        upfront_today=upfront,
        financed=loan,
        installment=max(installments) if installments else 0,
        real_price=round(real),
        nominal_total=upfront + sum(installments),
        installment_gain_pct=(offer.cash_price - real) / offer.cash_price,
        hidden_fee_pct=None if plan.is_cash else base / cheapest_cash - 1,
        effective_annual_rate=None,  # costly (root finding); filled only for results that are shown
        payments=((0, upfront),) + tuple((round(d), a) for d, a in zip(days, installments)),
        subscription_fee=fee,
        fee_mode_used=mode_used,
    )


def passes(ev: Evaluation, user: UserConstraints) -> bool:
    """Hard filters: a combination that breaks a user limit is never shown."""
    if user.cash_on_hand is not None and ev.upfront_today > user.cash_on_hand:
        return False
    if ev.plan.is_cash:
        return True
    if user.max_monthly_payment is not None and ev.installment > user.max_monthly_payment:
        return False
    cap = user.credit_cap if user.credit_cap is not None else ev.plan.credit_cap
    if cap is not None and ev.financed > cap:
        return False
    return True


def _labels(ev: Evaluation, best_cash_real: int | None) -> tuple[str, ...]:
    labels = []
    if not ev.plan.is_cash:
        if best_cash_real is not None:
            labels.append(LABEL_INSTALLMENT_WINS if ev.real_price < best_cash_real else LABEL_CASH_WINS)
        if ev.hidden_fee_pct is not None and ev.hidden_fee_pct > HIDDEN_FEE_THRESHOLD:
            labels.append(f"{ev.hidden_fee_pct * 100:.1f}٪ گران‌تر از ارزان‌ترین فروشنده")
    if ev.subscription_fee:
        how = "از وام کم می‌شود" if ev.fee_mode_used == "deducted" else "نقد، موقع خرید"
        est = "، تخمینی" if ev.plan.fee_estimated else ""
        labels.append(f"هزینه‌ی طرح اعتباری {ev.subscription_fee / 1e6:.1f} میلیون ({how}{est})")
    if ev.plan.kind == "loan":
        labels.append(LABEL_CREDIT_CHECK)
        if ev.plan.guarantee:
            labels.append(f"ضمانت: {ev.plan.guarantee}")
    if not ev.plan.verified:
        labels.append(LABEL_UNVERIFIED)
    return tuple(labels)


MAIN_KINDS = ("cash", "bnpl")


def rank_sections(
    offers: Iterable[Offer],
    plans: dict[str, PaymentPlan],
    user: UserConstraints = UserConstraints(),
    assumptions: Assumptions = Assumptions(),
    top: int | None = None,
) -> dict[str, dict[str, list[Evaluation]]]:
    """Per product: {"main": cash and short installment plans, "loans": loans}, each sorted by real price.

    Loans are kept apart: they need a credit check and a guarantee, so they are not the same choice as
    paying cash or in 4 installments. Gaps in both sections are measured against the best main option,
    so a loan shows how much it saves (negative gap) compared with what anyone can buy today.
    Products are ordered by their best main real price. `top` keeps only the first N of each section.
    """
    by_product: dict[str, list[Offer]] = defaultdict(list)
    for o in offers:
        if user.product_ids is None or o.product_id in user.product_ids:
            by_product[o.product_id].append(o)

    result: dict[str, dict[str, list[Evaluation]]] = {}
    for pid, product_offers in by_product.items():
        cash_offers = [o for o in product_offers if o.cash_available]
        cheapest_cash = min((o.cash_price for o in cash_offers), default=min(o.cash_price for o in product_offers))
        evals: list[Evaluation] = []
        for o in product_offers:
            candidates = ([CASH] if o.cash_available else []) + [plans[p] for p in o.payment_plans if p in plans]
            evals += [e for p in candidates for e in evaluate_options(o, p, cheapest_cash, assumptions)]
        # filter first, then keep the cheaper fee mode, so a mode that breaks a limit can't hide one that fits
        cheapest: dict[tuple[str, str], Evaluation] = {}
        for e in evals:
            key = (e.offer.offer_id, e.plan.plan_id)
            if passes(e, user) and (key not in cheapest or e.real_price < cheapest[key].real_price):
                cheapest[key] = e
        evals = list(cheapest.values())
        main = sorted((e for e in evals if e.plan.kind in MAIN_KINDS), key=lambda e: (e.real_price, e.upfront_today))
        loans = sorted((e for e in evals if e.plan.kind not in MAIN_KINDS), key=lambda e: (e.real_price, e.upfront_today))
        if not main and not loans:
            continue
        best = (main or loans)[0].real_price
        best_cash_real = min((e.real_price for e in evals if e.plan.is_cash), default=None)

        def finish(section: list[Evaluation]) -> list[Evaluation]:
            return [
                replace(
                    with_rate(e, cheapest_cash),
                    gap_to_best=e.real_price - best,
                    gap_to_best_pct=(e.real_price - best) / best,
                    labels=_labels(e, best_cash_real),
                )
                for e in section[:top]
            ]

        result[pid] = {"main": finish(main), "loans": finish(loans)}

    def order(kv):
        sec = kv[1]
        return (sec["main"] or sec["loans"])[0].real_price

    return dict(sorted(result.items(), key=order))


def rank(
    offers: Iterable[Offer],
    plans: dict[str, PaymentPlan],
    user: UserConstraints = UserConstraints(),
    assumptions: Assumptions = Assumptions(),
) -> dict[str, list[Evaluation]]:
    """Main section only (cash and short installment plans), per product."""
    sections = rank_sections(offers, plans, user, assumptions)
    return {pid: s["main"] for pid, s in sections.items() if s["main"]}
