# ترب‌حساب (Torob Hesab)

Real price of phone offers across payment plans (cash, BNPL, installment loans), using Torob data.

## Run locally

```bash
uv sync
cp .env.example .env   # then put your GapGPT key in it
uv run uvicorn qeymat.api:app --reload
```

## AI

The language layer (`qeymat/ai.py`) uses [GapGPT](https://gapgpt.ir) (OpenAI-compatible) when `GAPGPT_API_KEY`
is set, otherwise Anthropic. Without any key the page still works with rule-based fallbacks.

| Variable | Default |
|---|---|
| `GAPGPT_API_KEY` | (none) |
| `GAPGPT_MODEL` | `deepseek-v4.1-flash` |
| `GAPGPT_BASE_URL` | `https://api.gapgpt.ir/v1` |

## Deploy on Vercel

Import this repo in Vercel (framework preset: FastAPI / Other); `app.py` is the entrypoint.
Add `GAPGPT_API_KEY` (and optionally `GAPGPT_MODEL`) under Project → Settings → Environment Variables.

## Tests

```bash
uv run pytest
```
