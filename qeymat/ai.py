"""Language layer: Claude reads and writes Persian, the engine does every money calculation.

Four jobs, each with a fixed JSON schema that code validates:
  1. parse_need       free text from the user  -> products and limits      (online)
  2. explain          engine numbers           -> 2-3 Persian sentences    (online; no new numbers allowed)
  3. check_titles     ambiguous seller titles  -> same product or not      (offline, ai_offline.py)
  4. extract_plans    shop installment texts   -> plan terms for review    (offline, ai_offline.py)

Every online job has a rule-based fallback, so the page keeps working without an API key.
Backends (chosen by environment):
  - GapGPT (OpenAI-compatible, https://gapgpt.ir): set GAPGPT_API_KEY (env or .env). Optional GAPGPT_MODEL (default
    deepseek-v4.1-flash) and GAPGPT_BASE_URL (default https://api.gapgpt.ir/v1; alt CDN https://api.gapapi.com/v1).
  - Anthropic: `ant auth login`, or set ANTHROPIC_API_KEY. Used when GAPGPT_API_KEY is not set.
"""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache

import anthropic
import openai

MODEL = "claude-opus-5-5"
GAPGPT_BASE_URL = "https://api.gapgpt.ir/v1"
GAPGPT_MODEL = "deepseek-v4.1-flash"
REASONING_HEADROOM = 8000


def _load_dotenv(path: str = os.path.join(os.path.dirname(__file__), "..", ".env")) -> None:
    """Read KEY=VALUE lines from the project's .env (gitignored); real environment variables win."""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip().strip("'\""))
    except FileNotFoundError:
        pass


_load_dotenv()
FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٫", "0123456789.")


class AIUnavailable(Exception):
    """No credentials, API error, refusal or invalid output: the caller falls back to rules."""


@lru_cache
def _client() -> anthropic.Anthropic:
    return anthropic.Anthropic()


def _use_gapgpt() -> bool:
    return bool(os.environ.get("GAPGPT_API_KEY"))


@lru_cache
def _gapgpt_client() -> openai.OpenAI:
    return openai.OpenAI(
        api_key=os.environ["GAPGPT_API_KEY"],
        base_url=os.environ.get("GAPGPT_BASE_URL", GAPGPT_BASE_URL),
        timeout=120,
        max_retries=2,
    )


def _parse_json(text: str) -> dict:
    """Parse model output as a JSON object, tolerating ```json fences or prose around it."""
    text = text.strip()
    try:
        out = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise AIUnavailable("invalid JSON from model") from None
        try:
            out = json.loads(text[start:end + 1])
        except json.JSONDecodeError as e:
            raise AIUnavailable("invalid JSON from model") from e
    if not isinstance(out, dict):
        raise AIUnavailable("model returned JSON that is not an object")
    return out


def _call_json_gapgpt(system: str, user: str, schema: dict, *, max_tokens: int) -> dict:
    """GapGPT via its OpenAI-compatible chat/completions endpoint.

    Asks for json_schema structured output; if the routed model rejects that, retries once with the
    schema written into the system prompt and parses the JSON out of plain text.
    """
    model = os.environ.get("GAPGPT_MODEL", GAPGPT_MODEL)
    max_tokens += REASONING_HEADROOM  # reasoning models (e.g. DeepSeek) spend part of max_tokens thinking
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    fmt = {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}}
    try:
        try:
            resp = _gapgpt_client().chat.completions.create(
                model=model, messages=messages, max_tokens=max_tokens, response_format=fmt,
            )
        except openai.BadRequestError:
            messages[0]["content"] = (
                f"{system}\n\nReply with only one JSON object, no prose and no code fences, that matches this "
                f"JSON Schema:\n{json.dumps(schema, ensure_ascii=False)}"
            )
            resp = _gapgpt_client().chat.completions.create(model=model, messages=messages, max_tokens=max_tokens)
    except openai.AuthenticationError as e:
        raise AIUnavailable("invalid GapGPT API key (check GAPGPT_API_KEY)") from e
    except openai.APIStatusError as e:
        raise AIUnavailable(f"GapGPT API error {e.status_code}: {e.message}") from e
    except openai.APIConnectionError as e:
        raise AIUnavailable("cannot reach the GapGPT API") from e
    if not resp.choices:
        raise AIUnavailable("empty response from GapGPT")
    choice = resp.choices[0]
    if choice.finish_reason == "length":
        raise AIUnavailable("output cut off at max_tokens")
    if choice.finish_reason == "content_filter" or getattr(choice.message, "refusal", None):
        raise AIUnavailable("request declined")
    return _parse_json(choice.message.content or "")


def call_json(system: str, user: str, schema: dict, *, effort: str = "low", max_tokens: int = 4000) -> dict:
    """One structured-output request. Returns parsed JSON or raises AIUnavailable."""
    if _use_gapgpt():
        return _call_json_gapgpt(system, user, schema, max_tokens=max_tokens)
    try:
        resp = _client().beta.messages.create(
            model=MODEL,
            max_tokens=max_tokens,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # on a safety decline, the API retries on Anthropic's recommended fallback model
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        )
    except anthropic.AuthenticationError as e:
        raise AIUnavailable("no valid Anthropic credentials (run `ant auth login` or set ANTHROPIC_API_KEY)") from e
    except anthropic.APIStatusError as e:
        raise AIUnavailable(f"API error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise AIUnavailable("cannot reach the Anthropic API") from e
    except TypeError as e:  # raised by the client when no credentials are configured at all
        raise AIUnavailable(f"no Anthropic credentials configured: {e}") from e
    if resp.stop_reason == "refusal":
        raise AIUnavailable("request declined")
    if resp.stop_reason == "max_tokens":
        raise AIUnavailable("output cut off at max_tokens")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise AIUnavailable("invalid JSON from model") from e


# ---------------------------------------------------------------- 1. understanding the user's need

NEED_SYSTEM = """You turn an Iranian shopper's free-text request for a mobile phone into search filters for a price \
comparison tool. You only fill filters; you never compute or invent prices.

Rules:
- product_ids: every catalog phone that fits what they asked (brand, model, storage, RAM). If they name only a brand, \
include all of that brand. If they name only a budget or nothing specific, return an empty list (means: all phones).
- Money is in million toman. Colloquial «تومن» for phone-sized amounts means million toman: «ماهی ۱۰ تومن» = 10, \
«۱۰ میلیون» = 10, «۱۰ م» = 10. «ده میلیون تومان» = 10. Amounts in rial (ریال) are divided by 10,000,000.
- max_monthly_million: the most they can pay per month or per installment. credit_cap_million: credit or loan limit \
they mention. cash_million: money they can pay today / upfront / as down payment.
- money_place: where their money would otherwise sit: "inflation" if they don't say or it would just be spent, \
"deposit" if it sits in a bank account or deposit (سپرده، حساب بانکی), "zero" if it sits idle as cash.
- show_loans: false if they say they don't want a loan, have no cheque (چک ندارم) or want no guarantee; true if they \
ask for a loan or long installments; null otherwise.
- question: one short Persian question only when something essential is genuinely unclear (e.g. two very different \
readings of an amount); otherwise null.
- understood: one short Persian sentence restating what you understood, for the user to check."""


def _need_schema(product_ids: list[str]) -> dict:
    num = {"type": ["number", "null"]}
    return {
        "type": "object",
        "properties": {
            "product_ids": {"type": "array", "items": {"type": "string", "enum": product_ids}},
            "max_monthly_million": num,
            "credit_cap_million": num,
            "cash_million": num,
            "money_place": {"type": "string", "enum": ["inflation", "deposit", "zero"]},
            "show_loans": {"type": ["boolean", "null"]},
            "question": {"type": ["string", "null"]},
            "understood": {"type": "string"},
        },
        "required": ["product_ids", "max_monthly_million", "credit_cap_million", "cash_million",
                     "money_place", "show_loans", "question", "understood"],
        "additionalProperties": False,
    }


def _catalog_text(products: dict[str, dict]) -> str:
    return "\n".join(
        f"{pid} | {p['brand']} {p['model']} | {p['storage_gb']}GB"
        + (f" RAM {p['ram_gb']}GB" if p.get("ram_gb") else "")
        + (f" | {p['variant_note']}" if p.get("variant_note") else "")
        for pid, p in products.items()
    )


def _clean_need(raw: dict, products: dict[str, dict]) -> dict:
    """Validate the model's (or the rules') output before anything uses it."""
    def money(v):
        return v if isinstance(v, (int, float)) and 0 < v < 10_000 else None

    return {
        "product_ids": [p for p in dict.fromkeys(raw.get("product_ids") or []) if p in products],
        "max_monthly_million": money(raw.get("max_monthly_million")),
        "credit_cap_million": money(raw.get("credit_cap_million")),
        "cash_million": money(raw.get("cash_million")),
        "money_place": raw.get("money_place") if raw.get("money_place") in ("inflation", "deposit", "zero") else "inflation",
        "show_loans": raw.get("show_loans") if isinstance(raw.get("show_loans"), bool) else None,
        "question": (raw.get("question") or None),
        "understood": raw.get("understood") or "",
    }


BRAND_WORDS = {
    "Samsung": ("سامسونگ", "samsung", "گلکسی", "galaxy"),
    "Xiaomi": ("شیائومی", "شیامی", "xiaomi", "ردمی", "redmi", "پوکو", "poco"),
    "Apple": ("آیفون", "ایفون", "اپل", "iphone", "apple"),
}


def parse_need_rules(text: str, products: dict[str, dict]) -> dict:
    """Fallback without the API: brand, storage, RAM and the obvious money phrases."""
    t = text.translate(FA_DIGITS).lower()
    picked = list(products)
    brands = [b for b, words in BRAND_WORDS.items() if any(w in t for w in words)]
    if brands:
        picked = [p for p in picked if products[p]["brand"] in brands]
    m = re.search(r"(\d{2,4})\s*(?:گیگ|gb|g\b)", t)
    if m:
        picked = [p for p in picked if products[p]["storage_gb"] == int(m.group(1))]
    m = re.search(r"رم\s*(\d{1,2})", t)
    if m:
        picked = [p for p in picked if products[p].get("ram_gb") == int(m.group(1))]
    for token in re.findall(r"[a-z]?\d{1,3}[a-z]*|note|ultra|fe|poco", t):
        narrowed = [p for p in picked if token in products[p]["model"].lower().split()]
        if narrowed and token not in {str(products[p]["storage_gb"]) for p in picked}:
            picked = narrowed

    def amount(pattern):
        m = re.search(pattern, t)
        return float(m.group(1)) if m else None

    raw = {
        "product_ids": picked if len(picked) < len(products) else [],
        "max_monthly_million": amount(r"(?:ماهی|ماهانه|قسط(?:ی)?(?: ماهی)?)\s*(?:حداکثر|تا|زیر)?\s*(\d+(?:\.\d+)?)"),
        "cash_million": amount(r"(?:نقد(?:ی)?|امروز|پیش ?پرداخت)\s*(?:حداکثر|تا)?\s*(\d+(?:\.\d+)?)"),
        "credit_cap_million": amount(r"(?:اعتبار|وام)\s*(?:حداکثر|تا)?\s*(\d+(?:\.\d+)?)"),
        "money_place": "deposit" if re.search(r"سپرده|بانک", t) else "inflation",
        "show_loans": False if re.search(r"وام نمی|چک ندارم|بدون چک", t) else None,
        "understood": "",
    }
    return _clean_need(raw, products)


def parse_need(text: str, products: dict[str, dict]) -> tuple[dict, str, str | None]:
    """Returns (filters, source, error): source is "claude" or "rules"."""
    try:
        raw = call_json(
            NEED_SYSTEM,
            f"Catalog (id | phone):\n{_catalog_text(products)}\n\nShopper's request:\n{text}",
            _need_schema(list(products)),
        )
        return _clean_need(raw, products), "claude", None
    except AIUnavailable as e:
        return parse_need_rules(text, products), "rules", str(e)


# ---------------------------------------------------------------- 2. explaining the choice

EXPLAIN_SYSTEM = """You explain to an Iranian shopper, in plain Persian, which way of buying a phone is best and why. \
All numbers were computed by a deterministic engine and are given to you already formatted.

«قیمت واقعی» is everything they pay, counted in today's money: money paid in later months is worth less today, \
at the monthly rate shown. A seller that sells by installments may charge more than the cheapest seller, which can \
cancel the benefit of paying later. Loans need a credit check and a cheque or promissory note, and charge a \
credit-plan fee («هزینه‌ی طرح اعتباری»).

Write 2 or 3 short sentences in everyday Persian, the way a knowledgeable friend would say it:
1. what to do: payment method and seller, and how much they pay today and per month (or the cash price);
2. why, compared with the best alternative, in concrete money ("X میلیون کمتر/بیشتر");
3. only if relevant, one sentence on loans.

Style: short sentences, active voice, address the reader as «تو». Avoid jargon such as «ارزش فعلی»، «تنزیل»، \
«نرخ مؤثر». Say «قیمت واقعی» at most once.

Strict rules: use only numbers that appear in the facts, copied exactly as written there (same Persian digits and \
words). Do not compute, round, add or subtract anything yourself. No greetings, no markdown, no lists."""

EXPLAIN_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
    "additionalProperties": False,
}


def _fa(x: float, d: int = 1) -> str:
    s = f"{x:.{d}f}".rstrip("0").rstrip(".") if d else f"{x:.0f}"
    return s.translate(str.maketrans("0123456789.", "۰۱۲۳۴۵۶۷۸۹٫"))


def mil(toman: int) -> str:
    return f"{_fa(toman / 1e6)} میلیون تومان"


def pct(x: float) -> str:
    return f"{_fa(abs(x) * 100)}٪"


def explain_facts(product_title: str, rate: float, rate_label: str, cheapest_cash: int,
                  main: list[dict], loans: list[dict]) -> dict:
    """Pre-format every number the explainer may use. Input rows are the API's evaluation dicts."""
    def opt(e: dict) -> dict:
        p = e["plan"]
        row = {
            "فروشنده": e["seller"],
            "روش": "نقدی" if p["kind"] == "cash" else (f"وام {p['provider']}، {_fa(p['n'], 0)} قسط" if p["kind"] == "loan" else f"{p['provider']}، ۴ قسط"),
            "قیمت فروشنده": mil(e["cash_price"]),
            "قیمت واقعی": mil(e["real_price"]),
        }
        if p["kind"] != "cash":
            row |= {"پرداخت امروز": mil(e["upfront_today"]), "هر قسط": mil(e["installment"]),
                    "جمع پرداخت": mil(e["nominal_total"])}
            if e.get("hidden_fee_pct") and e["hidden_fee_pct"] > 0.005:
                row["گران‌تر از ارزان‌ترین فروشنده"] = pct(e["hidden_fee_pct"])
        if e.get("subscription_fee"):
            row["هزینه‌ی طرح اعتباری"] = mil(e["subscription_fee"])
        if p["kind"] == "loan":
            row["ضمانت"] = p.get("guarantee") or ""
            row["شرایط تأیید شده"] = "بله" if p.get("verified") else "نه، از برچسب ترب"
        if e["gap_to_best"]:
            row["در مقایسه با گزینه‌ی اول"] = f"{mil(abs(e['gap_to_best']))} {'بیشتر' if e['gap_to_best'] > 0 else 'کمتر'} ({pct(e['gap_to_best_pct'])})"
        return row

    best_cash = next((e for e in main if e["plan"]["kind"] == "cash"), None)
    best_inst = next((e for e in main if e["plan"]["kind"] != "cash"), None)
    facts = {
        "گوشی": product_title,
        "نرخ ماهانه‌ی ارزش پول": f"{pct(rate)} ({rate_label})",
        "ارزان‌ترین قیمت نقدی": mil(cheapest_cash),
        "گزینه‌ی اول": opt(main[0]) if main else None,
        "بهترین خرید نقدی": opt(best_cash) if best_cash and best_cash is not (main[0] if main else None) else None,
        "بهترین خرید قسطی": opt(best_inst) if best_inst and best_inst is not (main[0] if main else None) else None,
        "بهترین وام": opt(loans[0]) if loans else None,
    }
    return {k: v for k, v in facts.items() if v is not None}


def _numbers(text: str) -> set[str]:
    return {n.rstrip(".") for n in re.findall(r"\d+(?:\.\d+)?", text.translate(FA_DIGITS))}


def check_numbers(text: str, facts: dict) -> list[str]:
    """Numbers in the text that are not in the facts. Must be empty."""
    allowed = _numbers(json.dumps(facts, ensure_ascii=False))
    return sorted(_numbers(text) - allowed)


def explain_template(facts: dict) -> str:
    first = facts.get("گزینه‌ی اول")
    if not first:
        return "با این محدودیت‌ها هیچ روش خریدی نمانده. سقف قسط یا پولی را که امروز داری بیشتر کن."
    if first["روش"] == "نقدی":
        text = f"نقدی از «{first['فروشنده']}» بخر: {first['قیمت فروشنده']}."
    else:
        text = (f"با {first['روش']} از «{first['فروشنده']}» بخر: امروز {first['پرداخت امروز']} می‌دهی "
                f"و بعد هر قسط {first['هر قسط']}.")
    other = facts.get("بهترین خرید نقدی") or facts.get("بهترین خرید قسطی")
    if other and "در مقایسه با گزینه‌ی اول" in other:
        text += f" بهترین راه بعدی ({other['روش']} از «{other['فروشنده']}») روی هم {other['در مقایسه با گزینه‌ی اول']} برایت تمام می‌شود."
    return text


def explain(facts: dict) -> tuple[str, str, str | None]:
    """Returns (text, source, note). Source "claude" only if every number in the text came from the facts."""
    try:
        out = call_json(EXPLAIN_SYSTEM, json.dumps(facts, ensure_ascii=False, indent=1), EXPLAIN_SCHEMA, max_tokens=2000)
    except AIUnavailable as e:
        return explain_template(facts), "template", str(e)
    text = (out.get("text") or "").strip()
    bad = check_numbers(text, facts)
    if not text or bad:
        return explain_template(facts), "template", f"Claude's text was rejected: numbers not in the facts {bad}"
    return text, "claude", None
