"""Uji tombol Ubah Nama Server (admin) tanpa Telegram."""
import asyncio
import pathlib
import shutil
import sqlite3
import sys

sys.path.insert(0, "/opt/tunnel-bot")

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

import bot.handlers_admin as ha
from bot.states import AdminServerFSM

TMP = "/tmp/name-test.db"
shutil.copy("/etc/tunnel-bot/data.db", TMP)
ha.DB_PATH = TMP

sent = {}


async def guard(*a, **k):
    return True


async def fake_edit(call, text, **kw):
    sent["edit"] = text


async def fake_render(msg, **kw):
    sent["render"] = True


async def fake_backup(*a, **k):
    sent["backup"] = True


ha._guard_admin = guard
ha._safe_edit = fake_edit
ha._render_admin_home = fake_render
ha.generate_portable_backup_sh = fake_backup

SID = 4


class FakeCall:
    def __init__(self, data):
        self.data = data
        self.from_user = type("U", (), {"id": 1})()

    async def answer(self, *a, **k):
        return None


class FakeMsg:
    def __init__(self, text):
        self.text = text
        self.from_user = type("U", (), {"id": 1})()

    async def answer(self, text, **kw):
        sent["answer"] = text

    async def delete(self):
        return None


def db_name(sid=SID):
    con = sqlite3.connect(TMP)
    v = con.execute("SELECT name FROM servers WHERE id=?", (sid,)).fetchone()[0]
    con.close()
    return v


async def main():
    st = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))

    before = db_name()
    await ha.cb_adm_srv_name(FakeCall(f"adm_srv_name:{SID}"), st)
    assert await st.get_state() == AdminServerFSM.edit_name, await st.get_state()
    assert (await st.get_data())["edit_server_id"] == SID
    assert "Ubah Nama Server #4" in sent["edit"], sent["edit"]
    print("PROMPT:", sent["edit"].replace("\n", " | "))

    await ha.fsm_srv_edit_name(FakeMsg("  ID-Dompay   Baru "), st)
    assert db_name() == "ID-Dompay Baru", db_name()
    assert sent.get("backup") and sent.get("render"), sent
    print("OK rename:", before, "->", db_name(), "|", sent["answer"].split("</b>")[-1])

    await ha.cb_adm_srv_name(FakeCall(f"adm_srv_name:{SID}"), st)
    await ha.fsm_srv_edit_name(FakeMsg("   "), st)
    assert db_name() == "ID-Dompay Baru"
    assert "kosong" in sent["answer"], sent["answer"]
    print("OK reject empty:", sent["answer"])

    await ha.cb_adm_srv_name(FakeCall(f"adm_srv_name:{SID}"), st)
    await ha.fsm_srv_edit_name(FakeMsg("X" * 41), st)
    assert db_name() == "ID-Dompay Baru"
    assert "40" in sent["answer"]
    print("OK reject >40:", sent["answer"])

    # restore nama asli
    await ha.cb_adm_srv_name(FakeCall(f"adm_srv_name:{SID}"), st)
    await ha.fsm_srv_edit_name(FakeMsg(before), st)
    assert db_name() == before
    print("ALL_OK")


asyncio.run(main())
