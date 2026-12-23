import asyncio
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("BOT_TOKEN", "123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
os.environ.setdefault("ADMIN_ID", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot import handlers_admin as ha  # noqa: E402


class FakeState:
    def __init__(self):
        self.cleared = False

    async def clear(self):
        self.cleared = True


def _patch(store):
    async def fake_set(key, val):
        store[key] = val

    async def yes(_uid):
        return True

    async def noop(*a, **k):
        return None

    ha.set_setting = fake_set
    ha.is_user_admin = yes
    ha.generate_portable_backup_sh = noop


def _msg(user_id, text):
    got = []

    async def answer(txt, **kw):
        got.append((txt, kw))

    return SimpleNamespace(from_user=SimpleNamespace(id=user_id), text=text, answer=answer), got


def test_title_handler_saves_value():
    store = {}
    _patch(store)
    m, got = _msg(1, "  🌟  AKUN   BARU  SUNEK  ")
    st = FakeState()
    asyncio.run(ha.fsm_notif_title(m, st))
    assert store["notif_create_title"] == "🌟 AKUN BARU SUNEK", store
    assert st.cleared and got and "disimpan" in got[0][0]


def test_title_handler_dash_resets_and_empty_rejected():
    store = {"notif_create_title": "LAMA"}
    _patch(store)
    m, got = _msg(1, "-")
    asyncio.run(ha.fsm_notif_title(m, FakeState()))
    assert store["notif_create_title"] == "", store

    store = {}
    m, got = _msg(1, "   ")
    asyncio.run(ha.fsm_notif_title(m, FakeState()))
    assert "notif_create_title" not in store, store
    assert "tidak boleh kosong" in got[0][0]


def test_title_handler_truncates():
    store = {}
    _patch(store)
    m, _ = _msg(1, "X" * 200)
    asyncio.run(ha.fsm_notif_title(m, FakeState()))
    assert len(store["notif_create_title"]) == 60


def test_btn_handler_saves_and_resets():
    store = {}
    _patch(store)
    m, got = _msg(1, "  🔥  Gas   Bikin Akun ")
    asyncio.run(ha.fsm_notif_btn(m, FakeState()))
    assert store["notif_create_btn"] == "🔥 Gas Bikin Akun", store
    m, got = _msg(1, "-")
    asyncio.run(ha.fsm_notif_btn(m, FakeState()))
    assert store["notif_create_btn"] == "", store
    m, got = _msg(1, "Y" * 80)
    asyncio.run(ha.fsm_notif_btn(m, FakeState()))
    assert len(store["notif_create_btn"]) == 40


def test_handlers_and_button_registered():
    names = {getattr(getattr(x, "callback", None), "__name__", "") for x in ha.router.callback_query.handlers}
    assert "cb_adm_notif_create_title" in names
    src = open(os.path.join(os.path.dirname(__file__), "..", "bot", "keyboards.py")).read()
    assert "adm_notif_create_title" not in src  # tombol ada di handlers_admin, bukan keyboards
    adm = open(os.path.join(os.path.dirname(__file__), "..", "bot", "handlers_admin.py")).read()
    assert adm.count('callback_data="adm_notif_create_title"') == 1
    assert adm.count('F.data == "adm_notif_create_title"') == 1
    assert adm.count('callback_data="adm_notif_create_btn"') == 1
    assert adm.count('F.data == "adm_notif_create_btn"') == 1
    assert "cb_adm_notif_create_btn" in names and "fsm_notif_btn" in {
        getattr(getattr(x, "callback", None), "__name__", "") for x in ha.router.message.handlers}


if __name__ == "__main__":
    for n, fn in list(globals().items()):
        if n.startswith("test_"):
            fn()
            print("ok", n)
