"""Uji alur Tambah Admin Terbatas + atur durasi (custom_duration)."""
import asyncio
import pathlib
import shutil
import sqlite3
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

import bot.db as db
import bot.handlers_admin as ha

TMP = "/tmp/adminadd-test.db"
shutil.copy("/etc/tunnel-bot/data.db", TMP)
db.DB_PATH = TMP
ha.DB_PATH = TMP

TID = 999000555
ACTOR = 1
msgs = []


class _Bot:
    async def send_message(self, chat_id=None, text="", **kw):
        msgs.append(text)
        return type("M", (), {"message_id": 1})()


class _Msg:
    def __init__(self, t):
        self.text = t
        self.from_user = type("U", (), {"id": ACTOR})()
        self.bot = _Bot()

    async def answer(self, text, **kw):
        msgs.append(text)


class _Call:
    def __init__(self, d):
        self.data = d
        self.from_user = type("U", (), {"id": ACTOR})()
        self.bot = _Bot()

    async def answer(self, *a, **k):
        pass


async def _true(*a, **k):
    return True


async def _panel(uid):
    return uid == ACTOR


async def _edit(call, text, **kw):
    msgs.append(text)


async def _log(*a, **k):
    return None


ha._guard_admin = _true
ha.has_panel_access = _panel
ha._safe_edit = _edit
ha.add_log = _log


async def main():
    con = sqlite3.connect(TMP)
    con.execute("DELETE FROM users WHERE tg_id = ?", (TID,))
    con.commit()
    con.close()

    ctx = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=ACTOR))
    await ha.fsm_adm_admin_add(_Msg(str(TID)), ctx)
    assert any("Durasi akun untuk Admin Terbatas" in m for m in msgs), msgs

    await ha.cb_adm_add_dur(_Call("adm_add_dur:7d"), ctx)
    con = sqlite3.connect(TMP)
    row = con.execute(
        "SELECT is_admin, admin_role, custom_duration FROM users WHERE tg_id = ?", (TID,)
    ).fetchone()
    con.execute("DELETE FROM users WHERE tg_id = ?", (TID,))
    con.commit()
    con.close()
    assert row == (1, "limited", "7d"), row
    assert any("Durasi akun: <code>7d</code>" in m for m in msgs), msgs
    print("OK: tambah admin terbatas + durasi (7d) tersimpan")


asyncio.run(main())
