"""Hand-checked examples from the plan, written as tests."""
from dataclasses import replace

import pytest

from qeymat.engine import Assumptions, Offer, PaymentPlan, UserConstraints, rank, rank_sections, schedule
from qeymat.engine.pricing import LABEL_CASH_WINS, LABEL_CREDIT_CHECK, LABEL_INSTALLMENT_WINS, LABEL_UNVERIFIED

M = 1_000_000

# 25% at purchase + 3 monthly payments, no fee. Matches the plan's 247.7M figure for 265M.
TOROBPAY_4 = PaymentPlan("torobpay_4", "ترب‌پی", down_payment_pct=0.25, n_installments=3, interval_days=30)
PLANS = {"torobpay_4": TOROBPAY_4}

# Dpoint Insider fridge on Torob, 25 Azar 1405
FRIDGE = [
    Offer("cheap", "fridge", "فروشگاه نقدی", cash_price=243_400_000),
    Offer("tp", "fridge", "فروشنده ترب‌پی", cash_price=265 * M, payment_plans=("torobpay_4",)),
]


def by_seller_plan(evals):
    return {(e.offer.offer_id, e.plan.plan_id): e for e in evals}


def test_schedule_splits_exactly():
    upfront, financed, inst = schedule(100 * M + 1, TOROBPAY_4)
    assert upfront + sum(inst) == 100 * M + 1
    assert financed == sum(inst)


def test_fridge_real_price_matches_plan_doc():
    evals = by_seller_plan(rank(FRIDGE, PLANS)["fridge"])
    tp = evals[("tp", "torobpay_4")]
    assert tp.real_price == pytest.approx(247.7 * M, abs=0.1 * M)
    # 4-installment plan at 4.7% monthly is worth ~6.5% off
    assert tp.installment_gain_pct == pytest.approx(0.065, abs=0.001)
    # but the seller charged ~8.9% more than the cheapest cash seller
    assert tp.hidden_fee_pct == pytest.approx(0.0888, abs=0.001)


def test_fridge_cash_wins_and_is_labelled():
    ranked = rank(FRIDGE, PLANS)["fridge"]
    assert (ranked[0].offer.offer_id, ranked[0].plan.plan_id) == ("cheap", "cash")
    tp = by_seller_plan(ranked)[("tp", "torobpay_4")]
    assert LABEL_CASH_WINS in tp.labels
    assert any(l.endswith("گران‌تر از ارزان‌ترین فروشنده") for l in tp.labels)
    assert tp.gap_to_best == tp.real_price - 243_400_000


def test_installment_wins_when_no_markup():
    offers = [Offer("a", "p", "s", cash_price=100 * M, payment_plans=("torobpay_4",))]
    ranked = rank(offers, PLANS)["p"]
    assert ranked[0].plan.plan_id == "torobpay_4"
    assert LABEL_INSTALLMENT_WINS in ranked[0].labels
    assert ranked[0].effective_annual_rate == pytest.approx(0.0, abs=1e-9)  # no markup: a 0% loan


def test_discount_rate_flips_ranking():
    # 5% markup: wins at 4.7% inflation, loses when money only earns ~1.9%/month in a bank
    offers = [
        Offer("cash", "p", "s1", cash_price=100 * M),
        Offer("inst", "p", "s2", cash_price=105 * M, payment_plans=("torobpay_4",)),
    ]
    inflation = rank(offers, PLANS, assumptions=Assumptions(0.047))["p"][0]
    bank = rank(offers, PLANS, assumptions=Assumptions(0.019))["p"][0]
    assert inflation.plan.plan_id == "torobpay_4"
    assert bank.plan.plan_id == "cash"


def test_effective_annual_rate_of_markup():
    offers = [
        Offer("cash", "p", "s1", cash_price=100 * M),
        Offer("inst", "p", "s2", cash_price=105 * M, payment_plans=("torobpay_4",)),
    ]
    inst = by_seller_plan(rank(offers, PLANS)["p"])[("inst", "torobpay_4")]
    # monthly IRR m solves 26.25 + 26.25*sum(1/(1+m)^k, k=1..3) = 100
    m = (1 + inst.effective_annual_rate) ** (1 / 12) - 1
    pv = 26.25 * M + sum(26.25 * M / (1 + m) ** k for k in range(1, 4))
    assert pv == pytest.approx(100 * M, rel=1e-6)


def test_hard_filters():
    offers = [Offer("a", "p", "s", cash_price=100 * M, payment_plans=("torobpay_4",))]
    # installment is 25M; a 20M monthly cap removes the plan, keeps cash
    ranked = rank(offers, PLANS, UserConstraints(max_monthly_payment=20 * M))["p"]
    assert [e.plan.plan_id for e in ranked] == ["cash"]
    # credit cap below the financed 75M removes it too
    ranked = rank(offers, PLANS, UserConstraints(credit_cap=50 * M))["p"]
    assert [e.plan.plan_id for e in ranked] == ["cash"]
    # with only 30M today, only the plan remains (25M down)
    ranked = rank(offers, PLANS, UserConstraints(cash_on_hand=30 * M))["p"]
    assert [e.plan.plan_id for e in ranked] == ["torobpay_4"]
    # nothing affordable: product disappears
    assert rank(offers, PLANS, UserConstraints(cash_on_hand=10 * M)) == {}


def test_fee_and_upfront_fee():
    plan = PaymentPlan("x", "x", down_payment_pct=0.0, n_installments=4, fee_pct=0.08, upfront_fee=200_000)
    upfront, financed, inst = schedule(100 * M, plan)
    assert upfront == 200_000
    assert financed == 100 * M
    assert sum(inst) == 108 * M


def test_month_end_schedule_matches_torob_text():
    # Torob on 26 Azar 1405: "X تومان امروز و ۳ قسط تا انتهای اسفند"
    from datetime import date
    from qeymat.engine.pricing import due_days
    plan = PaymentPlan("tp", "ترب‌پی", 0.25, 3, due="month_end")
    days = due_days(plan, date(2026, 12, 17))  # 1405-09-26
    # ends of Dey (1405-10-30), Bahman (1405-11-30), Esfand (1405-12-29/30)
    assert days[0] == 34
    assert days[1] == 64
    assert days[2] in (93, 94)


def test_amortized_loan_payment():
    # 100M over 12 months at 24% nominal annual (2%/month): PMT = 9,455,960
    plan = PaymentPlan("loan", "x", down_payment_pct=0.0, n_installments=12, annual_interest=0.24)
    _, financed, inst = schedule(100 * M, plan)
    assert financed == 100 * M
    assert inst[0] == pytest.approx(9_455_960, abs=2)
    assert sum(inst) == pytest.approx(113_471_516, abs=12)


def test_loan_irr_equals_its_rate_when_no_markup():
    plan = PaymentPlan("loan", "x", down_payment_pct=0.0, n_installments=12, annual_interest=0.24, kind="loan")
    sec = rank_sections([Offer("a", "p", "s", 100 * M, payment_plans=("loan",))], {"loan": plan})["p"]
    loan = sec["loans"][0]
    assert loan.effective_annual_rate == pytest.approx(1.02 ** 12 - 1, abs=1e-4)  # ~26.8% effective
    # at 4.7% monthly inflation a 2%/month loan beats paying cash: negative gap to the best main option
    assert loan.gap_to_best < 0
    assert LABEL_INSTALLMENT_WINS in loan.labels


def test_loans_kept_out_of_main_ranking():
    loan = PaymentPlan("loan", "x", 0.0, 12, annual_interest=0.24, kind="loan", guarantee="چک صیادی", verified=False)
    plans = {"loan": loan, "torobpay_4": TOROBPAY_4}
    offers = [Offer("a", "p", "s", 100 * M, payment_plans=("loan", "torobpay_4"))]
    assert [e.plan.plan_id for e in rank(offers, plans)["p"]] == ["torobpay_4", "cash"]
    sec = rank_sections(offers, plans)["p"]
    assert [e.plan.plan_id for e in sec["loans"]] == ["loan"]
    labels = sec["loans"][0].labels
    assert LABEL_CREDIT_CHECK in labels and "ضمانت: چک صیادی" in labels and LABEL_UNVERIFIED in labels


def test_digipay_example_from_its_own_page():
    # mydigipay.com/credit: 700M rial (70M toman), 12 installments of 65,853,000 rial,
    # total 790,242,000 rial, subscription 101,500,000 rial
    plan = PaymentPlan("digipay_12", "دیجی پی", 0.0, 12, annual_interest=0.23, upfront_fee_pct=0.145, kind="loan")
    upfront, financed, inst = schedule(70 * M, plan)
    assert inst[0] == pytest.approx(6_585_300, abs=100)
    assert sum(inst) == pytest.approx(79_024_200, abs=200)
    assert upfront == 10_150_000


# SnappPay app (app.snapppay.ir, 2026-12-17): 200M toman bank credit, 12 months, 23% a year,
# installment 18,815,200, total 225,782,400; requires the «آمیتیست ۱» subscription, 28M toman,
# paid in cash or deducted from the credit.
SNAPP_LOAN = PaymentPlan(
    "snapp_loan", "اسنپ‌پی", 0.0, 12, annual_interest=0.23, kind="loan",
    fee_tiers=((200 * M, 28 * M),), fee_mode="either",
)


def test_snapppay_app_example():
    upfront, loan, inst = schedule(200 * M, SNAPP_LOAN, fee_mode="upfront")
    assert inst[0] == pytest.approx(18_815_200, abs=100)
    assert sum(inst) == pytest.approx(225_782_400, abs=1_000)
    assert upfront == 28 * M


def test_subscription_deducted_needs_a_bigger_loan():
    # to cover a 172M phone with the fee taken out of the loan, you borrow the full 200M
    upfront, loan, inst = schedule(172 * M, SNAPP_LOAN, fee_mode="deducted")
    assert upfront == 0 and loan == 200 * M
    up2, loan2, inst2 = schedule(172 * M, SNAPP_LOAN, fee_mode="upfront")
    assert inst[0] > inst2[0]  # you also pay interest on the fee


def test_buyer_gets_the_cheaper_way_to_pay_the_fee():
    offers = [Offer("a", "p", "s", 172 * M, payment_plans=("snapp_loan",))]
    plans = {"snapp_loan": SNAPP_LOAN}
    # 4.7%/month inflation: borrowing the fee at ~1.9%/month is worth it
    high = rank_sections(offers, plans, assumptions=Assumptions(0.047))["p"]["loans"][0]
    assert high.fee_mode_used == "deducted"
    # money that only earns 1%/month: better to pay the fee in cash
    low = rank_sections(offers, plans, assumptions=Assumptions(0.01))["p"]["loans"][0]
    assert low.fee_mode_used == "upfront"
    assert any(l.startswith("هزینه‌ی طرح اعتباری 28.0 میلیون") for l in low.labels)


def test_subscription_wipes_out_most_of_the_loan_benefit():
    # 23% loan, no fee, vs the same loan with the 14% credit plan
    plain = PaymentPlan("x", "x", 0.0, 12, annual_interest=0.23, kind="loan")
    offers = [Offer("a", "p", "s", 200 * M, payment_plans=("x",))]
    no_fee = rank_sections(offers, {"x": plain})["p"]["loans"][0]
    with_fee = rank_sections(offers, {"x": replace(plain, fee_tiers=((200 * M, 28 * M),))})["p"]["loans"][0]
    # the fee adds 14% of the price to the real price
    assert with_fee.real_price - no_fee.real_price == 28 * M
    assert no_fee.gap_to_best_pct < -0.15  # the loan looked ~18% cheaper than paying cash...
    assert with_fee.gap_to_best_pct > -0.05  # ...the credit plan eats almost all of it


def test_fee_mode_that_breaks_the_cap_does_not_hide_one_that_fits():
    # deducting the fee pushes a 140M loan to ~165M, over a 150M cap; paying it upfront fits
    plan = replace(SNAPP_LOAN, fee_tiers=(), upfront_fee_pct=0.15, credit_cap=150 * M)
    sec = rank_sections([Offer("a", "p", "s", 140 * M, payment_plans=("snapp_loan",))], {"snapp_loan": plan})["p"]
    assert [e.fee_mode_used for e in sec["loans"]] == ["upfront"]


def test_snapppay_app_example_24_months():
    # same 200M credit over 24 months: installment 10,474,600, total 251,390,400, «اوپال ۳» 48M
    plan = replace(SNAPP_LOAN, n_installments=24, fee_tiers=((200 * M, 48 * M),))
    upfront, loan, inst = schedule(200 * M, plan, fee_mode="upfront")
    assert inst[0] == pytest.approx(10_474_600, abs=100)
    assert sum(inst) == pytest.approx(251_390_400, abs=2_000)
    assert upfront == 48 * M
