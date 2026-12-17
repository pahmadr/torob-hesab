"""Fetch one product from a pasted Torob link, on demand.

The raw response is saved under data/imported/ so the product survives a restart; data.py reads
those files next to the snapshot.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import httpx

from .torob import API, HEADERS

# On Vercel the code directory is read-only; only /tmp is writable (and lasts as long as the instance).
IMPORTED = (Path("/tmp/qeymat-imported") if os.environ.get("VERCEL")
            else Path(__file__).resolve().parents[2] / "data" / "imported")
# torob.com/p/<uuid>/<slug>/ ; the product key is the only part we need
_KEY = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_HOST = re.compile(r"^(?:https?://)?(?:www\.|m\.)?torob\.com/", re.I)


class LinkError(ValueError):
    """The text is not a Torob product link, or Torob did not return the product."""


def product_key(text: str) -> str:
    text = text.strip()
    m = _KEY.search(text)
    if not m or not (_HOST.match(text) or _KEY.fullmatch(text)):
        raise LinkError("این لینک صفحه‌ی یک محصول در ترب نیست. لینکی شبیه torob.com/p/… بگذار.")
    return m.group(0).lower()


def fetch(key: str, timeout: float = 20) -> Path:
    """Download Torob's details for one product and save it. Returns the saved file."""
    try:
        r = httpx.get(f"{API}/details/", params={"prk": key, "source": "next_desktop"},
                      headers=HEADERS, timeout=timeout, follow_redirects=True)
    except httpx.HTTPError as e:
        raise LinkError("ترب جواب نداد. چند لحظه بعد دوباره امتحان کن.") from e
    if r.status_code == 490:  # Torob's captcha page
        raise LinkError("ترب الان جلوی درخواست ما را گرفته و می‌پرسد «ربات هستی؟». چند دقیقه بعد دوباره امتحان کن.")
    if r.status_code == 404:
        raise LinkError("ترب این محصول را پیدا نکرد.")
    if r.status_code != 200:
        raise LinkError(f"ترب الان جواب نمی‌دهد (کد {r.status_code}). کمی بعد دوباره امتحان کن.")
    try:
        d = r.json()
    except ValueError as e:
        raise LinkError("جواب ترب قابل خواندن نبود. کمی بعد دوباره امتحان کن.") from e
    if not d.get("random_key"):
        raise LinkError("ترب این محصول را پیدا نکرد.")
    d["_fetched_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    d["_query"] = "link"
    IMPORTED.mkdir(parents=True, exist_ok=True)
    path = IMPORTED / f"{d['random_key']}.json"
    path.write_text(json.dumps(d, ensure_ascii=False))
    return path
