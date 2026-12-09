"""Uji langkah Limit IP saat create akun (owner / admin terbatas).

Jalankan dari /opt/tunnel-bot: python3 tests/test_create_limit_ip.py
"""
import asyncio
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

import bot.handlers_user as hu
from bot.states import CreateSSHFSM

captured = {}


class FakeCall:
    def __init__(self, data=""):
        self.data = data
        self.from_user = type("U", (), {"id": 1})()

    async def answer(self, *a, **k):
        return None


async def fake_edit(call, text, **kw):
    captured["text"] = text
    captured["kb"] = kw.get("reply_markup")


async def fake_admin(uid):
    return True


hu._safe_edit = fake_edit
hu.is_user_admin = fake_admin


async def main():
    storage = MemoryStorage()
    key = StorageKey(bot_id=1, chat_id=1, user_id=1)
    ctx = FSMContext(storage=storage, key=key)
    await ctx.update_data(create_action="create_ssh", duration="1d",
                          server_name="Srv", server_domain="x.test")

    await hu._ask_limit_ip(ctx, FakeCall(), "create_ssh", "1d")
    assert await ctx.get_state() == CreateSSHFSM.limit_ip.state, await ctx.get_state()
    assert "Limit IP" in captured["text"]
    labels = [b.text for row in captured["kb"].inline_keyboard for b in row]
    assert any("Unlimited" in t for t in labels) and any("Manual" in t for t in labels), labels

    await hu.cb_create_limit(FakeCall("create_limit:2"), ctx)
    data = await ctx.get_data()
    assert data["limit_ip"] == 2, data
    assert await ctx.get_state() == CreateSSHFSM.username.state, await ctx.get_state()
    assert "2 IP" in captured["text"], captured["text"]

    # manual input tidak valid -> tetap di state limit_ip
    await hu._ask_limit_ip(ctx, FakeCall(), "create_ssh", "1d")
    msg = type("M", (), {"text": "abc", "from_user": type("U", (), {"id": 1})()})()

    async def _answer(*a, **k):
        return None

    msg.answer = _answer
    await hu.fsm_limit_ip_manual(msg, ctx)
    assert await ctx.get_state() == CreateSSHFSM.limit_ip.state

    msg.text = "3"
    await hu.fsm_limit_ip_manual(msg, ctx)
    data = await ctx.get_data()
    assert data["limit_ip"] == 3, data
    print("OK: langkah Limit IP create akun (pilih cepat, manual valid/invalid)")


asyncio.run(main())
