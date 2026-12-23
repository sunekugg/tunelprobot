import os
import sys

os.environ.setdefault("BOT_TOKEN", "123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
os.environ.setdefault("ADMIN_ID", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot.formatter import build_vless_messages  # noqa: E402
from bot.system_manager import vless_slowdns_fields, vless_slowdns_link  # noqa: E402

SRV = {
    "id": 2, "name": "Node Biznet", "domain": "biz2.sunekvip.my.id",
    "sd_pub": "b4c2fbb2ae6c2b471c8994be55ce44bc17fca79bc84b27a7cc8486d4a710616d",
    "sd_vless_on": 1, "sd_vless_host": "", "sd_vless_ns": "", "sd_vless_key": "",
}
UUID = "c183e2a1-ea2b-4aac-9dc4-637709f823d2"


def test_link_matches_target_format():
    link = vless_slowdns_link(UUID, "trial5991", SRV)
    assert link == (
        "vless://c183e2a1-ea2b-4aac-9dc4-637709f823d2@biz2.sunekvip.my.id:80"
        "?type=ws&path=%2Fvless&security=none&host=biz2.sunekvip.my.id&encryption=none"
        "&slowdns=nsx-biz2.sunekvip.my.id"
        "&slowdnskey=b4c2fbb2ae6c2b471c8994be55ce44bc17fca79bc84b27a7cc8486d4a710616d"
        "#trial5991-slowdns"
    ), link


def test_off_or_incomplete_returns_empty():
    off = dict(SRV, sd_vless_on=0)
    assert vless_slowdns_link(UUID, "u", off) == ""
    nokey = dict(SRV, sd_pub="", sd_vless_key="")
    assert vless_slowdns_link(UUID, "u", nokey) == ""
    assert vless_slowdns_link("", "u", SRV) == ""


def test_overrides_win():
    srv = dict(SRV, sd_vless_host="CUSTOM.example.COM", sd_vless_ns="nsx.custom.example.com",
               sd_vless_key="a" * 64)
    f = vless_slowdns_fields(srv)
    assert f["host"] == "custom.example.com" and f["ns"] == "nsx.custom.example.com"
    assert f["key"] == "a" * 64 and f["on"] is True
    link = vless_slowdns_link(UUID, "acc", srv)
    assert "@custom.example.com:80" in link and "slowdns=nsx.custom.example.com" in link


def test_vless_messages_get_extra_block():
    base = build_vless_messages("acc", "city", "ISP", "dom.com", UUID, 2, "2026-12-30 23:59 WIB")
    with_sd = build_vless_messages("acc", "city", "ISP", "dom.com", UUID, 2,
                                   "2026-12-30 23:59 WIB",
                                   slowdns_link=vless_slowdns_link(UUID, "acc", SRV))
    assert len(with_sd) == len(base) + 1, (len(base), len(with_sd))
    title, _kb = with_sd[-1]
    assert "SLOWDNS" in title and "slowdnskey=" in title
    # blok terakhir tetap memuat tombol kembali
    assert with_sd[-1][1].inline_keyboard[-1][0].callback_data == "menu_main"


if __name__ == "__main__":
    for n, fn in list(globals().items()):
        if n.startswith("test_"):
            fn()
            print("ok", n)
