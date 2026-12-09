"""Uji Ubah Limit IP & Perpanjang Akun dari menu 'Kelola Akun' (admin/terbatas).

Jalankan dari /opt/tunnel-bot: python3 tests/test_admin_self_manage.py
"""
import asyncio
import datetime
import pathlib
import shutil
import sqlite3
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

import bot.handlers_user as hu

SRC = "/etc/tunnel-bot/data.db"
TMP = "/tmp/selfmanage-test.db"
shutil.copy(SRC, TMP)
hu.DB_PATH = TMP

UID = 987654321
captured = {}

con = sqlite3.connect(TMP)
con.execute(
    "INSERT INTO accounts (tg_id, acc_type, username, password_or_uuid, expired_at, limit_ip, created_at, server_id) "
    "VALUES (?, 'vless', 't-adminself', 'uuid-x', '2027-01-01 00:00:00', -1, '2026-12-09 00:00:00', 1)",
    (UID,),
)
con.commit()
ACC_ID = con.execute("SELECT id FROM accounts WHERE username='t-adminself'").fetchone()[0]
con.close()


class FakeCall:
    def __init__(self, data):
        self.data = data
        self.from_user = type("U", (), {"id": UID})()

    async def answer(self, *a, **k):
        return None


class FakeMsg:
    def __init__(self, text):
        self.text = text
        self.from_user = type("U", (), {"id": UID})()

    async def answer(self, text, **kw):
        captured["answer"] = text


async def guard_admin(uid):
    return True


async def fake_edit(call, text, **kw):
    captured["edit"] = text


async def fake_backup():
    return "/tmp/x.sh"


async def fake_menu(uid):
    return None


hu.is_user_admin = guard_admin
hu._safe_edit = fake_edit
hu.generate_portable_backup_sh = fake_backup
hu._menu_kb = fake_menu

async def fake_log(*a, **k):
    return None


hu.add_log = fake_log


def col(name):
    c = sqlite3.connect(TMP)
    v = c.execute(f"SELECT {name} FROM accounts WHERE id=?", (ACC_ID,)).fetchone()[0]
    c.close()
    return v


async def main():
    storage = MemoryStorage()
    ctx = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=1, user_id=UID))

    # --- Ubah limit IP ---
    await hu.cb_usr_act_limit(FakeCall(f"usr_act_limit:{ACC_ID}"), ctx)
    assert "Ubah Limit IP" in captured["edit"], captured
    await hu.fsm_self_limit_ip(FakeMsg("3"), ctx)
    assert col("limit_ip") == 3, col("limit_ip")
    assert "3 IP" in captured["answer"], captured["answer"]

    # manual invalid -> tetap di state? (state sudah clear; cek pesan error)
    await hu.cb_usr_act_limit(FakeCall(f"usr_act_limit:{ACC_ID}"), ctx)
    await hu.fsm_self_limit_ip(FakeMsg("999"), ctx)
    assert col("limit_ip") == 3, col("limit_ip")  # tidak berubah
    assert "0-100" in captured["answer"]

    # --- Perpanjang akun ---
    before = col("expired_at")
    await hu.cb_usr_act_extend(FakeCall(f"usr_act_extend:{ACC_ID}"), ctx)
    assert "Perpanjang Akun" in captured["edit"], captured
    await hu.fsm_self_extend(FakeMsg("7d"), ctx)
    after = col("expired_at")
    d_before = datetime.datetime.strptime(before, "%Y-%m-%d %H:%M:%S")
    d_after = datetime.datetime.strptime(after, "%Y-%m-%d %H:%M:%S")
    assert (d_after - d_before).days == 7, (before, after)
    assert "diperpanjang" in captured["answer"]

    # unlimited
    await hu.cb_usr_act_extend(FakeCall(f"usr_act_extend:{ACC_ID}"), ctx)
    await hu.fsm_self_extend(FakeMsg("unlimited"), ctx)
    assert col("expired_at") == "Unlimited", col("expired_at")

    print("OK: ubah limit IP + perpanjang akun dari menu kelola (admin)")


asyncio.run(main())
