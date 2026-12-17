"""Pasted Torob link -> live fetch -> same comparison as snapshot phones. Torob itself is faked."""
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from qeymat import api, data
from qeymat.collect import live

RAW = max((Path(__file__).resolve().parents[1] / "data" / "raw").iterdir())
NEW_KEY = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "IMPORTED", tmp_path)
    api._clear_caches()
    yield TestClient(api.app)
    api._clear_caches()


def fake_torob(monkeypatch, status=200, body=None):
    calls = []

    def get(url, params=None, **kw):
        calls.append(params)
        req = httpx.Request("GET", url)
        if body is None:
            return httpx.Response(status, text="<html>ربات</html>", request=req)
        return httpx.Response(status, json=body, request=req)

    monkeypatch.setattr(live.httpx, "get", get)
    return calls


def raw_product(key=NEW_KEY):
    d = json.loads(next(RAW.glob("*-*.json")).read_text())
    d["random_key"] = key
    d["name1"] = "گوشی اپل iPhone 13 CH | حافظه 128 گیگابایت"  # Apple: left out of the snapshot, allowed from a link
    return d


@pytest.mark.parametrize("text", [
    "https://torob.com/p/097acd2a-8c2d-498a-9fc5-a72f2563060b/%DA%AF%D9%88%D8%B4%DB%8C/",
    "torob.com/p/097ACD2A-8C2D-498A-9FC5-A72F2563060B",
    "097acd2a-8c2d-498a-9fc5-a72f2563060b",
])
def test_product_key(text):
    assert live.product_key(text) == "097acd2a-8c2d-498a-9fc5-a72f2563060b"


@pytest.mark.parametrize("text", ["https://digikala.com/p/097acd2a-8c2d-498a-9fc5-a72f2563060b/", "torob.com/search?q=a"])
def test_product_key_rejects(text):
    with pytest.raises(live.LinkError):
        live.product_key(text)


def test_snapshot_phone_needs_no_fetch(client, monkeypatch):
    calls = fake_torob(monkeypatch)
    pid = next(iter(data.load_products()))
    r = client.post("/api/import", json={"url": f"https://torob.com/p/{pid}/x/"})
    assert r.json() == {"product_id": pid, "fetched": False} and calls == []


def test_new_product_is_fetched_and_compared(client, monkeypatch, tmp_path):
    fake_torob(monkeypatch, body=raw_product())
    r = client.post("/api/import", json={"url": f"https://torob.com/p/{NEW_KEY}/iphone-13/"})
    assert r.status_code == 200 and r.json()["product_id"] == NEW_KEY
    assert (tmp_path / f"{NEW_KEY}.json").exists()
    d = client.get(f"/api/product/{NEW_KEY}").json()
    assert d["product"]["torob_title"].startswith("گوشی اپل") and d["offers"] > 0 and d["methods"]
    meta = client.get("/api/meta").json()
    row = next(p for p in meta["products"] if p["product_id"] == NEW_KEY)
    assert row["imported"] and row["image"]
    assert any(o["product_id"] == NEW_KEY for o in client.get("/api/overview").json())


def test_captcha_is_explained(client, monkeypatch):
    fake_torob(monkeypatch, status=490)
    r = client.post("/api/import", json={"url": f"https://torob.com/p/{NEW_KEY}/"})
    assert r.status_code == 422 and "ربات" in r.json()["detail"]


def test_no_sellers(client, monkeypatch):
    body = raw_product()
    body["products_info"] = {"result": []}
    fake_torob(monkeypatch, body=body)
    r = client.post("/api/import", json={"url": f"https://torob.com/p/{NEW_KEY}/"})
    assert r.status_code == 422
