"""Uji Trafik BW server = SUM(accounts.used_bytes) + reset BW ikut nol-kan akun."""
import asyncio
import shutil
import sqlite3
import sys

sys.path.insert(0, "/opt/tunnel-bot")

import bot.db as dbm
import bot.handlers_admin as ha

TMP = "/tmp/bw-fix-test.db"
shutil.copy("/etc/tunnel-bot/data.db", TMP)
dbm.DB_PATH = TMP
ha.DB_PATH = TMP


async def guard(*a, **k):
    return True


async def fake_servers(call):
    return None


ha._guard_admin = guard
ha.cb_adm_servers = fake_servers


class FakeCall:
    def __init__(self, data):
        self.data = data
        self.from_user = type("U", (), {"id": 1})()

    async def answer(self, *a, **k):
        return None


def sums():
    con = sqlite3.connect(TMP)
    r = dict(con.execute(
        "SELECT COALESCE(server_id,1), SUM(COALESCE(used_bytes,0)) FROM accounts GROUP BY 1"
    ).fetchall())
    con.close()
    return r


async def main():
    exp = sums()
    rows = await dbm.get_servers_with_usage(only_active=False)
    for r in rows:
        assert r["used_bytes"] == exp.get(r["id"], 0), (r["id"], r["used_bytes"], exp)
        print(f"#{r['id']} {r['name']}: panel={r['used_bytes']} sum_db={exp.get(r['id'],0)}")
    print("OK panel = SUM(accounts)")

    # reset server 4
    await ha.cb_adm_srv_resetbw(FakeCall("adm_srv_resetbw:4"))
    con = sqlite3.connect(TMP)
    after = con.execute("SELECT SUM(COALESCE(used_bytes,0)) FROM accounts WHERE COALESCE(server_id,1)=4").fetchone()[0]
    other = con.execute("SELECT SUM(COALESCE(used_bytes,0)) FROM accounts WHERE COALESCE(server_id,1)=1").fetchone()[0]
    con.close()
    assert after == 0, after
    assert other == exp[1], "server lain ikut ter-reset!"
    print("OK reset #4 ->", after, "| server #1 utuh:", other)
    print("ALL_OK")


asyncio.run(main())
