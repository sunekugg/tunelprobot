import datetime
import os
import sys

os.environ.setdefault("BOT_TOKEN", "123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
os.environ.setdefault("ADMIN_ID", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot.system_manager import calc_expiry, parse_duration  # noqa: E402


def test_day_duration_rounds_to_2359():
    now = datetime.datetime(2026, 12, 23, 17, 56, 12)
    assert calc_expiry(now, parse_duration("7d")) == datetime.datetime(2026, 12, 30, 23, 59, 59)
    assert calc_expiry(now, parse_duration("1d")) == datetime.datetime(2026, 12, 24, 23, 59, 59)


def test_hour_duration_keeps_precision():
    now = datetime.datetime(2026, 12, 23, 17, 56, 12)
    assert calc_expiry(now, parse_duration("12h")) == datetime.datetime(2026, 12, 24, 5, 56, 12)


def test_unlimited_and_renew_idempotent():
    assert calc_expiry(datetime.datetime(2026, 12, 23), None) is None
    base = datetime.datetime(2026, 12, 30, 23, 59, 59)
    assert calc_expiry(base, parse_duration("7d")) == datetime.datetime(2027, 1, 6, 23, 59, 59)


if __name__ == "__main__":
    for n, fn in list(globals().items()):
        if n.startswith("test_"):
            fn()
            print("ok", n)
