"""AI layer without network: Claude is replaced by a stub, so these test what code does with its output."""
import pytest

from qeymat import ai

PRODUCTS = {
    "a56": {"brand": "Samsung", "model": "A56 5G", "storage_gb": 256, "ram_gb": 8, "variant_note": "", "torob_title": "A56"},
    "a17_128": {"brand": "Samsung", "model": "A17 4G", "storage_gb": 128, "ram_gb": 4, "variant_note": "", "torob_title": "A17"},
    "a17_256": {"brand": "Samsung", "model": "A17 4G", "storage_gb": 256, "ram_gb": 8, "variant_note": "", "torob_title": "A17"},
    "note15": {"brand": "Xiaomi", "model": "Redmi Note 15", "storage_gb": 256, "ram_gb": 8, "variant_note": "", "torob_title": "Note 15"},
}


def stub(monkeypatch, result=None, error=None):
    def fake(system, user, schema, **kw):
        if error:
            raise ai.AIUnavailable(error)
        return result
    monkeypatch.setattr(ai, "call_json", fake)


# ---- understanding the need

def test_rules_parse_brand_storage_and_monthly():
    need = ai.parse_need_rules("یه گوشی سامسونگ ۲۵۶ گیگ، ماهی ۱۰ تومن", PRODUCTS)
    assert set(need["product_ids"]) == {"a56", "a17_256"}
    assert need["max_monthly_million"] == 10


def test_rules_parse_model_and_deposit():
    need = ai.parse_need_rules("ردمی نوت ۱۵ می‌خوام، پولم تو سپرده‌ی بانکه، چک ندارم", PRODUCTS)
    assert need["product_ids"] == ["note15"]
    assert need["money_place"] == "deposit"
    assert need["show_loans"] is False


def test_claude_need_is_validated(monkeypatch):
    stub(monkeypatch, {
        "product_ids": ["a56", "made-up-id", "a56"], "max_monthly_million": -5, "credit_cap_million": 50,
        "cash_million": 1e9, "money_place": "moon", "show_loans": None, "question": None, "understood": "x",
    })
    need, source, _ = ai.parse_need("...", PRODUCTS)
    assert source == "claude"
    assert need["product_ids"] == ["a56"]  # unknown ids and duplicates dropped
    assert need["max_monthly_million"] is None and need["cash_million"] is None  # nonsense amounts dropped
    assert need["credit_cap_million"] == 50
    assert need["money_place"] == "inflation"


def test_need_falls_back_to_rules(monkeypatch):
    stub(monkeypatch, error="no credentials")
    need, source, error = ai.parse_need("شیائومی", PRODUCTS)
    assert source == "rules" and error == "no credentials"
    assert need["product_ids"] == ["note15"]


# ---- explaining

def option(kind="cash", seller="فروشگاه الف", price=146_900_000, real=146_900_000, gap=0, **plan):
    return {
        "seller": seller, "cash_price": price, "real_price": real, "upfront_today": price // 4,
        "installment": price // 4, "nominal_total": price, "hidden_fee_pct": 0.089 if kind != "cash" else None,
        "subscription_fee": 0, "gap_to_best": gap, "gap_to_best_pct": gap / 146_900_000,
        "plan": {"kind": kind, "provider": plan.get("provider", "نقدی"), "n": 3 if kind != "cash" else 0},
    }


FACTS = ai.explain_facts(
    "Galaxy A57", 0.047, "تورم", 146_900_000,
    main=[option(), option("bnpl", "موبایل ۱۴۰", 160_000_000, 148_929_166, 2_029_166, provider="ترب‌پی")],
    loans=[],
)


def test_facts_are_preformatted():
    assert FACTS["گزینه‌ی اول"]["قیمت واقعی"] == "۱۴۶٫۹ میلیون تومان"
    assert FACTS["بهترین خرید قسطی"]["گران‌تر از ارزان‌ترین فروشنده"] == "۸٫۹٪"


def test_explanation_with_only_given_numbers_is_accepted(monkeypatch):
    text = "نقدی از فروشگاه الف بخر، قیمت واقعی ۱۴۶٫۹ میلیون تومان. ترب‌پی ۸٫۹٪ گران‌تر است و ۲ میلیون تومان بیشتر تمام می‌شود."
    stub(monkeypatch, {"text": text})
    out, source, note = ai.explain(FACTS)
    assert source == "claude" and out == text


def test_explanation_with_a_new_number_is_rejected(monkeypatch):
    # 145 appears nowhere in the facts: the model did its own arithmetic or made it up
    stub(monkeypatch, {"text": "نقدی بخر، حدود ۱۴۵ میلیون تومان می‌شود."})
    out, source, note = ai.explain(FACTS)
    assert source == "template"
    assert "145" in note
    assert "۱۴۶٫۹ میلیون تومان" in out


def test_explanation_falls_back_without_api(monkeypatch):
    stub(monkeypatch, error="no credentials")
    out, source, _ = ai.explain(FACTS)
    assert source == "template" and "فروشگاه الف" in out


@pytest.mark.parametrize("title,status", [
    ("گوشی سامسونگ A57 ظرفیت 512 گیگابایت", "mismatch"),
    ("Samsung Galaxy A57 256GB", "ok"),
    ("گوشی سامسونگ A57 استوک", "used"),
    ("گوشی سامسونگ Galaxy A57", "ambiguous"),
])
def test_title_rules(title, status):
    from qeymat.ai_offline import rule_check
    assert rule_check(title, {"storage_gb": 256})[0] == status
