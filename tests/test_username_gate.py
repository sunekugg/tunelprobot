"""Uji gate wajib @username di ForceJoinMiddleware (tanpa Telegram)."""
import asyncio
import datetime
import shutil
import sys

sys.path.insert(0, "/opt/tunnel-bot")

from aiogram.types import Chat, Message, User

import bot.db as dbmod
import bot.force_join as fj

TMP = "/tmp/username-gate-test.db"
shutil.copy("/etc/tunnel-bot/data.db", TMP)
fj.DB_PATH = TMP
dbmod.DB_PATH = TMP

# jangan panggil Telegram
async def _membership(bot, tg_id, force_refresh=False):
    return True, []


fj.check_user_membership = _membership

BOT_NOUSER = 8072639971   # Prompt Ai  (tanpa username)
BOT_NOUSER2 = 8198462656  # PT.KSM     (tanpa username)
ADMIN_NOUSER = 7637019563  # di DB punya username; dipakai dgn objek User tanpa username
OK_USER = 1112223334


def mk_msg(uid, username, text="/start"):
    return Message(
        message_id=1,
        date=datetime.datetime.now(),
        chat=Chat(id=uid, type="private"),
        from_user=User(id=uid, is_bot=False, first_name="X", username=username),
        text=text,
    )


async def main():
    called = []
    text_sent = []

    async def handler(event, data):
        called.append(1)
        return "HANDLED"

    async def _noop_answer(self, *a, **k):
        text_sent.append(a[0] if a else k)

    Message.answer = _noop_answer
    mw = fj.ForceJoinMiddleware()

    # 1. non-admin tanpa username -> ditolak, handler tak dipanggil
    ev = mk_msg(BOT_NOUSER, None)

    r = await mw(handler, ev, {"bot": None, "event_from_user": ev.from_user})
    assert r is None and not called, (r, called)
    assert "Wajib Ada" in text_sent[0], text_sent
    print("OK tolak tanpa username:", text_sent[0].split("\n")[0])

    # 2. non-admin dgn username -> lolos (force join di-stub True)
    called.clear()
    ev = mk_msg(OK_USER, "adausername")
    r = await mw(handler, ev, {"bot": None, "event_from_user": ev.from_user})
    assert r == "HANDLED" and called, r
    print("OK user ber-username lolos")

    # 3. admin tanpa username -> tetap lolos
    called.clear()
    ev = mk_msg(ADMIN_NOUSER, None)
    r = await mw(handler, ev, {"bot": None, "event_from_user": ev.from_user})
    assert r == "HANDLED" and called, r
    print("OK admin dikecualikan")

    # 4. dua ID contoh di DB memang tanpa username -> keduanya kena gate
    for uid in (BOT_NOUSER, BOT_NOUSER2):
        called.clear()
        ev = mk_msg(uid, None)
        r = await mw(handler, ev, {"bot": None, "event_from_user": ev.from_user})
        assert r is None and not called
    print("OK kedua ID contoh tertolak")

    print("ALL_OK")


asyncio.run(main())
