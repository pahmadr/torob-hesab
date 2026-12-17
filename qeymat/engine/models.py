"""Data models matching the four tables in the plan. All money is integer Toman."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime


@dataclass(frozen=True)
class Product:
    product_id: str
    brand: str
    model: str
    storage_gb: int
    ram_gb: int | None = None
    variant_note: str = ""
    title_aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class PaymentPlan:
    plan_id: str
    provider: str
    down_payment_pct: float  # 0.25 = 25% paid at purchase
    n_installments: int  # payments after the down payment
    interval_days: int = 30
    fee_pct: float = 0.0  # flat fee on the financed amount, spread across installments
    annual_interest: float = 0.0  # nominal annual rate of an amortized loan (0.22 = 22%); monthly = /12
    due: str = "interval"  # "interval": every interval_days; "month_end": end of each following Jalali month
    upfront_fee: int = 0  # subscription / fixed fee paid today
    # Credit-plan / subscription fee (طرح اعتباری، اشتراک) that lenders charge on top of interest.
    upfront_fee_pct: float = 0.0  # fee as a share of the loan amount, when no tier table is known
    fee_tiers: tuple[tuple[int, int], ...] = ()  # ((max_loan, fee), ...) ascending; overrides upfront_fee_pct
    fee_mode: str = "upfront"  # "upfront": paid in cash today | "deducted": taken out of the loan | "either": buyer picks
    fee_estimated: bool = False  # True: the fee is our estimate, not a published figure
    credit_cap: int | None = None
    kind: str = "bnpl"  # "cash" | "bnpl" (short, no interest) | "loan" (needs a credit check / guarantee)
    guarantee: str = ""  # e.g. «چک صیادی», «سفته الکترونیک»
    verified: bool = True  # False: terms come only from Torob's badge text, not the lender's own page
    source_url: str = ""
    checked_at: date | None = None

    @property
    def is_cash(self) -> bool:
        return self.n_installments == 0


CASH = PaymentPlan(plan_id="cash", provider="نقدی", down_payment_pct=1.0, n_installments=0, kind="cash")


@dataclass(frozen=True)
class Offer:
    offer_id: str
    product_id: str
    seller: str
    cash_price: int
    payment_plans: tuple[str, ...] = ()  # plan_ids accepted besides cash
    plan_price: int | None = None  # price when paying by installment, if different
    raw_title: str = ""
    warranty: str = ""
    registered: bool = True
    fetched_at: datetime | None = None
    source_url: str = ""
    cash_available: bool = True  # some sellers only show the installment price


@dataclass(frozen=True)
class Assumptions:
    monthly_discount_rate: float = 0.047  # Aban 1405 monthly inflation, Statistical Centre of Iran
    as_of: date | None = None  # purchase date for month_end schedules; None = today


@dataclass(frozen=True)
class UserConstraints:
    max_monthly_payment: int | None = None
    credit_cap: int | None = None
    cash_on_hand: int | None = None  # money available to pay today
    product_ids: tuple[str, ...] | None = None  # None = all products


@dataclass(frozen=True)
class Evaluation:
    """One offer x plan combination with every number the UI and the LLM explainer may show."""

    offer: Offer
    plan: PaymentPlan
    base_price: int  # price the plan is applied to
    upfront_today: int  # fee + down payment: cash needed today
    financed: int  # credit used: the loan amount (includes the subscription fee when it is deducted from the loan)
    installment: int  # each installment
    real_price: int  # present value of everything paid
    nominal_total: int  # sum of payments, no discounting
    installment_gain_pct: float  # (cash_price - real_price) / cash_price
    hidden_fee_pct: float | None  # plan_price / cheapest cash_price of the product - 1
    effective_annual_rate: float | None  # IRR of the plan vs paying cheapest cash, annualized (filled for ranked results)
    payments: tuple[tuple[int, int], ...] = ()  # (days from purchase, amount): today's payment, then installments
    subscription_fee: int = 0  # credit-plan fee for this loan
    fee_mode_used: str = ""  # "upfront" | "deducted", whichever was used for this evaluation
    gap_to_best: int = 0
    gap_to_best_pct: float = 0.0
    labels: tuple[str, ...] = field(default=())
