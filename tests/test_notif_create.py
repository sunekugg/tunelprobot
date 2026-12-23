import os
import re
import sys

os.environ.setdefault("BOT_TOKEN", "123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
os.environ.setdefault("ADMIN_ID", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot.system_manager import _create_notif_text  # noqa: E402


def _plain(html_text: str) -> str:
    return re.sub(r"<[^>]+>", "", html_text)


def test_notif_format_matches_target():
    txt = _create_notif_text(
        "sggwp.suneku.web.id", "Tencent Building, Kejizhongyi Avenue",
        "trojan", 8234846737, "@Thecuperz", "sunek-yu***", "2026-12-30 23:59 WIB",
    )
    assert _plain(txt) == (
        "♻️ BANSOS BERHASIL CAIR ♻️\n"
        "❀ ━━━━━━━━━━━━━━━ ❀\n"
        "DOMAIN   : sggwp.suneku.web.id\n"
        "ISP      : Tencent Building, Kejizhongyi Avenue\n"
        "PROTO    : TROJAN\n"
        "USER     : 8234846737 @Thecuperz\n"
        "USERNAME : sunek-yu***\n"
        "EXPIRED  : 2026-12-30 23:59 WIB\n"
        "❀ ━━━━━━━━━━━━━━━ ❀"
    ), _plain(txt)


def test_notif_without_username_has_no_blank_line():
    txt = _plain(_create_notif_text("a.b", "ISP", "ssh", 42, "", "sunek-aa**", "Unlimited"))
    assert "USER     : 42 \nUSERNAME" in txt, txt
    assert "\n\n" not in txt, txt


def test_notif_escapes_html():
    txt = _create_notif_text("a<b>.c", "ISP & Co", "vless", 1, "@x", "u<1>", "-")
    assert "<b>.c" not in txt and "a&lt;b&gt;.c" in txt and "u&lt;1&gt;" in txt


def test_notif_custom_title():
    txt = _plain(_create_notif_text("a.b", "ISP", "ssh", 1, "@x", "u**", "-", title="AKUN BARU SUNEK"))
    assert txt.startswith("AKUN BARU SUNEK\n"), txt
    # judul kosong -> default
    assert "BANSOS BERHASIL CAIR" in _plain(_create_notif_text("a.b", "I", "ssh", 1, "", "u**", "-", title=""))


def test_notif_title_escaped():
    txt = _create_notif_text("a.b", "I", "ssh", 1, "", "u**", "-", title="<b>hack</b>")
    assert "&lt;b&gt;hack&lt;/b&gt;" in txt and "<b>hack" not in txt, txt


if __name__ == "__main__":
    for n, fn in list(globals().items()):
        if n.startswith("test_"):
            fn()
            print("ok", n)
