"""Uji penegakan limit IP (tanpa Telegram, DB salinan, aksi di-stub)."""
import asyncio
import datetime
import shutil
import sqlite3
import sys

SRC = "/etc/tunnel-bot/data.db"
TMP = "/tmp/iplimit-test.db"
shutil.copy(SRC, TMP)
sys.path.insert(0, "/opt/tunnel-bot")

import bot.scheduler as sch

sch.DB_PATH = TMP
calls = []


async def fake_setting(key):
    return {"violation_action": "lock_temp", "lock_duration_min": "15"}.get(key)


async def fake_eff(tg_id, acc_limit_ip=-1):
    return 2


sch.get_setting = fake_setting
sch.KICK_VERIFY_DELAY = 0
sch.get_effective_limit_ip = fake_eff
sch.get_ssh_active_sessions = lambda: {"t-ssh": [(1, "1.1.1.1"), (2, "1.1.1.2"), (3, "1.1.1.3")]}
sch.get_xray_online_ips = lambda w=120: {"t-vless": {"ips": {"8.8.8.8", "9.9.9.9", "7.7.7.7"}, "last": 1}}
sch.get_xray_sessions = lambda w=600: {}
sch.get_zivpn_online_ips = lambda: set()

async def fake_lock(sid, uname, lock=True, password=""):
    calls.append(("ssh_lock", uname, lock))

async def fake_sync(sid=None):
    calls.append(("xray_sync", sid))

async def fake_addz(sid, pw):
    calls.append(("zivpn_add", sid))

async def fake_remz(sid, pw):
    calls.append(("zivpn_rem", sid))


async def fake_server_isp():
    return "PT Test ISP"


sch.get_server_isp = fake_server_isp


async def fake_kick_ssh(sessions):
    calls.append(("ssh_kick", len(sessions)))


async def fake_kick_xray(uname):
    calls.append(("xray_kick", uname))


async def fake_kick_zivpn():
    calls.append(("zivpn_kick",))


sch.lock_ssh_on_server = fake_lock
sch._kick_xray = fake_kick_xray
sch._kick_ssh = fake_kick_ssh
sch._kick_zivpn = fake_kick_zivpn
sch.sync_xray_by_server = fake_sync
sch.add_zivpn_on_server = fake_addz
sch.remove_zivpn_on_server = fake_remz


class FakeBot:
    def __init__(self):
        self.msgs = []

    async def send_message(self, chat_id, text, **kw):
        self.msgs.append((chat_id, text))


con = sqlite3.connect(TMP)
cur = con.cursor()
cur.execute("DELETE FROM accounts WHERE username IN ('t-ssh','t-vless')")
cur.execute(
    "INSERT INTO accounts (tg_id, acc_type, username, password_or_uuid, expired_at, limit_ip, is_locked, locked_until, violations, created_at, server_id) "
    "VALUES (111, 'ssh', 't-ssh', 'pw1', '2027-01-01 00:00:00', -1, 0, '', 0, '2026-12-09 00:00:00', 1)"
)
cur.execute(
    "INSERT INTO accounts (tg_id, acc_type, username, password_or_uuid, expired_at, limit_ip, is_locked, locked_until, violations, created_at, server_id) "
    "VALUES (222, 'vless', 't-vless', 'uuid-1', '2027-01-01 00:00:00', -1, 0, '', 0, '2026-12-09 00:00:00', 1)"
)
con.commit()


def row(uname):
    c = sqlite3.connect(TMP)
    r = c.execute(
        "SELECT is_locked, locked_until, violations FROM accounts WHERE username=?", (uname,)
    ).fetchone()
    c.close()
    return r


async def main():
    bot = FakeBot()
    # Pengecekan SSH butuh 2 siklus: siklus pertama menyimpan set PID,
    # siklus kedua menghitung PID yang bertahan (anti burst reconnect).
    await sch.enforce_ip_limits(bot)
    await sch.enforce_ip_limits(bot)
    lock_ssh, lock_until_ssh, viol_ssh = row("t-ssh")
    assert lock_ssh == 1, row("t-ssh")
    assert lock_until_ssh.startswith("IPLIMIT:"), row("t-ssh")
    assert viol_ssh == 1
    assert ("ssh_lock", "t-ssh", True) in calls
    # Xray tidak lagi ditegakkan/notif (IP asli tak bisa dipastikan)
    assert row("t-vless")[0] == 0, row("t-vless")
    assert sum("Multi Login" in m[1] for m in bot.msgs) == 1, bot.msgs  # hanya akun SSH
    assert sum("Lock - " in m[1] for m in bot.msgs) == 1, bot.msgs
    assert any("Open - " in m[1] for m in bot.msgs), bot.msgs  # estimasi open langsung
    assert all("<blockquote>" in m[1] for m in bot.msgs if "Multi Login" in m[1])

    # uji flapping: over, under, over, over, over -> skor 3 -> terkunci
    import bot.scheduler as _s
    _s._over_score.clear()
    c = sqlite3.connect(TMP)
    c.execute("UPDATE accounts SET is_locked=0, locked_until='' WHERE username='t-ssh'")
    c.execute("UPDATE accounts SET is_locked=0, locked_until='' WHERE username='t-vless'")
    c.commit(); c.close()
    _s.get_ssh_active_sessions = lambda: {"t-ssh": [(i, "1.1.1.1") for i in (1, 2, 3)]}
    for _ in range(3):
        await sch.enforce_ip_limits(bot)
    assert row("t-ssh")[0] == 1, ("flapping tetap harus kunci", row("t-ssh"))
    print("OK flapping")

    # idempotent: tidak lock ulang akun yang sudah terkunci
    calls.clear()
    await sch.enforce_ip_limits(bot)
    assert not calls, calls

    # waktu hukuman habis -> buka lagi
    c = sqlite3.connect(TMP)
    past = (datetime.datetime.now() - datetime.timedelta(minutes=1)).isoformat(timespec="seconds")
    c.execute("UPDATE accounts SET locked_until=? WHERE username='t-ssh'", ("IPLIMIT:" + past,))
    c.commit()
    c.close()
    calls.clear()
    await sch.enforce_ip_limits(bot)
    assert row("t-ssh")[0] == 0, row("t-ssh")
    assert ("ssh_lock", "t-ssh", False) in calls, calls
    print("OK: lock, idempotensi, dan auto-unlock limit IP")


asyncio.run(main())
