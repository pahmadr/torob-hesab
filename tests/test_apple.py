import pytest

from qeymat.ai_offline import rule_check
from qeymat.collect.normalize import parse_title


def test_parse_iphone_titles():
    p = parse_title("گوشی آیفون 17 پرو مکس | حافظه 256 گیگابایت نات اکتیو (بدون رجیستر)")
    assert (p["brand"], p["model"], p["storage_gb"], p["registered"]) == ("Apple", "iPhone 17 Pro Max", 256, False)
    p = parse_title("گوشی آیفون 16 | حافظه 128 گیگابایت دو سیم‌کارت نات اکتیو")
    assert (p["model"], p["registered"], p["variant_note"]) == ("iPhone 16", True, "دو سیم‌کارت، نات اکتیو، رجیستر شده")
    assert parse_title("گوشی آیفون 17 پرو مکس | حافظه 1 ترابایت نات اکتیو")["storage_gb"] == 1024


REG = {"brand": "Apple", "model": "iPhone 17 Pro Max", "storage_gb": 256, "registered": True}
UNREG = {**REG, "registered": False}


@pytest.mark.parametrize("title,product,status", [
    ("گوشی موبایل اپل iPhone 17 Pro Max ظرفیت 256 گیگابایت - نات اکتیو - رجیستر شده", REG, "ok"),
    ("آیفون 17 پرو مکس 256 گیگ نات اکتیو (بدون ریجستری)", REG, "mismatch"),
    ("آیفون 17 پرو مکس 256 گیگ نات اکتیو و رجیستر نشده", REG, "mismatch"),
    ("آیفون 17 پرو مکس 256 گیگ نات اکتیو بدون رجیستر", UNREG, "ok"),
    ("آیفون 17 پرو مکس 256 گیگ نات اکتیو رجیستر شده", UNREG, "mismatch"),
    ("iPhone 17 Pro 256GB Not Active", REG, "mismatch"),            # Pro, not Pro Max
    ("iPhone 16 Pro Max 256GB Not Active", REG, "mismatch"),        # other generation
    ("iPhone 17 Pro Max 256GB نان اکتیو", REG, "ok"),
    ("iPhone 17 Pro Max 256GB اکتیو شده", REG, "mismatch"),
    ("گوشی طرح اصلی iPhone 17 Pro Max 256GB", REG, "mismatch"),
])
def test_iphone_rules(title, product, status):
    assert rule_check(title, product)[0] == status
