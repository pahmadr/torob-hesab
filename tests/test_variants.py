import pytest

from qeymat.collect import live
from qeymat.collect.live import group_variants, product_query


@pytest.mark.parametrize("text,query", [
    ("یه آیفون ۱۷ می‌خوام قسط ماهی ۲۰", "آیفون 17"),
    ("سامسونگ a56، نقد تا ۱۰۰ میلیون", "سامسونگ a56"),
    ("قسط ماهی ۱۰ میلیون", None),   # no product named
    ("یه گوشی سامسونگ", None),        # a brand is not a model
])
def test_product_query(text, query):
    assert product_query(text) == query


def item(title, shops=10, price=100):
    return {"product_id": title, "title": title, "price": price, "shops": shops, "image": None}


ITEMS = [
    item("گوشی آیفون 17 | حافظه 256 گیگابایت دو سیم‌کارت نات اکتیو", 74),
    item("گوشی آیفون 17 | حافظه 256 گیگابایت دو سیم‌کارت نات اکتیو (بدون رجیستر)", 7),
    item("گوشی آیفون 17 | حافظه 512 گیگابایت نات اکتیو", 3),
    item("گوشی آیفون 17 | حافظه 256 گیگابایت دو سیم‌کارت اکتیو"),        # activated: out
    item("گوشی آیفون 17 | حافظه 256 گیگابایت دو سیم‌کارت استوک"),        # used: out
    item("گوشی آیفون 17 پرو مکس | حافظه 1 ترابایت نات اکتیو", 2),
    item("گوشی طرح اپل iphone 17 pro max | حافظه 256 رم 12 گیگابایت"),  # replica: out
    item("گوشی آیفون 18 پرو مکس | حافظه 256 گیگابایت نات اکتیو"),        # other model number: out
]


def test_group_variants_best_model_first():
    groups = group_variants("آیفون 17", ITEMS)
    assert [g["model"] for g in groups] == ["iPhone 17", "iPhone 17 Pro Max"]
    v = groups[0]["variants"]
    assert [(x["storage_gb"], x["registered"]) for x in v] == [(256, True), (256, False), (512, True)]


def test_group_variants_storage_and_words():
    groups = group_variants("آیفون ۱۷ پرو مکس ۱ ترابایت", ITEMS)
    assert groups[0]["model"] == "iPhone 17 Pro Max" and groups[0]["variants"][0]["storage_gb"] == 1024
    assert [x["storage_gb"] for x in group_variants("آیفون 17 512", ITEMS)[0]["variants"]] == [512]


def test_search_falls_back_to_catalog(monkeypatch):
    monkeypatch.setattr(live, "torob_search", lambda q: None)  # captcha
    groups, source = live.search_variants("آیفون ۱۷", ITEMS)
    assert source == "catalog" and groups[0]["model"] == "iPhone 17"
    assert live.search_variants("قسط ماهی ۱۰", ITEMS) == ([], "none")
