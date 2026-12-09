"""Uji format & pemecahan pesan notifikasi Account Expired."""
import asyncio
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import bot.login_notifier as ln
import bot.scheduler as sc

captured: list[str] = []


async def fake_alert(bot, text):
    captured.append(text)


ln.send_alert = fake_alert


async def main():
    rows = [(f"sunek-user{i:03d}", "2026-12-01") for i in range(30)]
    await sc.send_expired_report(None, {"ssh": rows})
    assert captured, "tidak ada pesan"
    for m in captured:
        assert len(m) < 4096, len(m)
        assert "<blockquote>SSH/Dropbear/OpenVPN Account Expired</blockquote>" in m
        assert m.startswith("<pre>DOMAIN : "), m[:40]
        assert "ISP    : " in m
    assert sum("Total : 30" in m for m in captured) == 1, "Total harus sekali (pesan terakhir)"
    assert "Total : 30" in captured[-1]
    # kolom '|' sejajar
    body = [ln_ for ln_ in captured[0].splitlines() if ln_.startswith("sunek-")]
    assert all(line.index("|") == body[0].index("|") for line in body), body[:3]

    captured.clear()
    await sc.send_expired_report(None, {})
    assert not captured, "daftar kosong tidak boleh kirim"
    print(f"OK: notifikasi expired (format, chunk {len(body) if body else 0} baris, total sekali)")


asyncio.run(main())
