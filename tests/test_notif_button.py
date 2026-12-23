import asyncio
import os
import sys

os.environ.setdefault("BOT_TOKEN", "123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
os.environ.setdefault("ADMIN_ID", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot import system_manager as sm  # noqa: E402


class FakeMsg:
    def __init__(self, ok=True):
        self.ok = ok

    async def get_me(self):
        class Me:
            username = "sunekvpnfree_bot"
        return Me()


class FakeBot:
    def __init__(self):
        self.sent = []
        self.get_me_calls = 0

    async def get_me(self):
        self.get_me_calls += 1

        class Me:
            username = "sunekvpnfree_bot"
        return Me()

    async def send_message(self, **kw):
        self.sent.append(kw)


def _patch():
    async def get_setting(k):
        return {"notif_create_account": "1", "notif_topic_enabled": "1",
                "notif_group_id": "-1003448565785", "notif_topic_id": "0",
                "notif_create_btn": "", "notif_create_title": ""}.get(k, "")

    async def get_server_by_id(sid):
        return {"domain": "sggwp.suneku.web.id", "ip": "1.2.3.4"}

    async def get_user_tg_username(tg_id):
        return "PatchSensei"

    async def get_server_isp(ip=None):
        return "Tencent Building, Kejizhongyi Avenue"

    sm.get_setting = get_setting
    sm.get_server_by_id = get_server_by_id
    sm.get_user_tg_username = get_user_tg_username
    sm.get_server_isp = get_server_isp


def test_notif_has_bot_button():
    _patch()
    bot = FakeBot()
    asyncio.run(sm.send_account_topic_notification(
        bot, 7637019563, "PatchSensei", "trojan", "sunek-yu1234", 1,
        "2026-12-30 23:59:59", dur_label="7d"))
    assert len(bot.sent) == 1, bot.sent
    kw = bot.sent[0]
    btns = kw["reply_markup"].inline_keyboard
    assert btns[0][0].url == "https://t.me/sunekvpnfree_bot", btns
    assert btns[0][0].text == "🚀 Buat Akun VPN di Bot", btns
    assert kw["link_preview_options"] == {"is_disabled": True}
    assert "BANSOS BERHASIL CAIR" in kw["text"]
    # cache: getMe hanya sekali walau notif dipanggil dua kali
    asyncio.run(sm.send_account_topic_notification(
        bot, 7637019563, "PatchSensei", "ssh", "sunek-ab1234", 1, "Unlimited"))
    assert bot.get_me_calls == 1, bot.get_me_calls
    assert len(bot.sent) == 2


def test_notif_custom_button_label():
    _patch()
    async def get_setting(k):
        return {"notif_create_account": "1", "notif_topic_enabled": "1",
                "notif_group_id": "-100",
                "notif_create_btn": "🔥 Gas Bikin Akun"}.get(k, "")
    sm.get_setting = get_setting
    bot = FakeBot()
    asyncio.run(sm.send_account_topic_notification(
        bot, 1, "X", "ssh", "sunek-aa11", 1, "Unlimited"))
    btn = bot.sent[0]["reply_markup"].inline_keyboard[0][0]
    assert btn.text == "🔥 Gas Bikin Akun" and btn.url == "https://t.me/sunekvpnfree_bot"


if __name__ == "__main__":
    for n, fn in list(globals().items()):
        if n.startswith("test_"):
            fn()
            print("ok", n)
