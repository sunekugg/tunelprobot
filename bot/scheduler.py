from __future__ import annotations
import os
import sys
import time
import json
import html
import re
import asyncio
import subprocess
import psutil
import datetime
import asyncio
import datetime
import html
import aiosqlite
from aiogram import Bot
from aiogram.types import BotCommand, InlineKeyboardMarkup, InlineKeyboardButton, FSInputFile, LinkPreviewOptions
from .config import DB_PATH, ADMIN_ID, now_wib
from .db import (
    get_setting, get_servers_with_usage, add_log, get_server_by_id
)
from .system_manager import (
    refresh_all_servers_live_stats,
    lock_ssh_on_server, delete_ssh_on_server, sync_xray_by_server,
    remove_zivpn_on_server, add_zivpn_on_server,
    generate_portable_backup_sh, format_bytes_human, run_auto_heal_and_monitor,
    get_ssh_active_sessions, get_xray_sessions, get_xray_online_ips, get_zivpn_online_ips,
    get_server_isp,
)
from .db import get_effective_limit_ip

async def _periodic_tg_auto_backup(bot: Bot):
    await asyncio.sleep(45)
    while True:
        try:
            if (await get_setting("auto_backup_tg")) == "1":
                sh_path = await generate_portable_backup_sh()
                async with aiosqlite.connect(DB_PATH, timeout=15) as db:
                    u_cnt = (await (await db.execute("SELECT COUNT(*) FROM users")).fetchone())[0]
                    ssh_cnt = (await (await db.execute("SELECT COUNT(*) FROM accounts WHERE acc_type = 'ssh'")).fetchone())[0]
                    xray_cnt = (await (await db.execute("SELECT COUNT(*) FROM accounts WHERE acc_type != 'ssh'")).fetchone())[0]
                wib_str = now_wib().strftime("%Y-%m-%d %H:%M:%S WIB")
                cap = (
                    "⏰ <b>AUTO-BACKUP DATABASE VPN (TERJADWAL)</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"🕒 <b>Waktu:</b> <code>{wib_str}</code>\n"
                    f"👥 <b>Total User:</b> <code>{u_cnt}</code>\n"
                    f"🔑 <b>Akun Aktif:</b> <code>{ssh_cnt} SSH | {xray_cnt} Xray</code>\n"
                    "━━━━━━━━━━━━━━━━━━━━━━\n"
                    "<i>Simpan file ini untuk restore otomatis saat rebuild VPS.</i>"
                )
                await bot.send_document(
                    chat_id=ADMIN_ID,
                    document=FSInputFile(sh_path, filename="backup-data-vpn.sh"),
                    caption=cap
                )
        except Exception as e:
            print(f"[AUTO-BACKUP LOOP ERROR] {e}")
        await asyncio.sleep(6 * 3600)

async def _periodic_auto_heal_loop(bot: Bot):
    await asyncio.sleep(60)
    while True:
        try:
            if (await get_setting("feat_auto_heal")) == "1":
                await run_auto_heal_and_monitor(bot, manual_trigger=False)
        except Exception as e:
            print(f"[AUTO-HEAL LOOP ERROR] {e}")
        await asyncio.sleep(120)

IPLIMIT_PREFIX = "IPLIMIT:"
# Jumlah cek berturut-turut yang harus melebihi limit sebelum dikunci (×60s).
IP_GUARD_STRIKES = 1
# Jeda verifikasi setelah user Xray/zivpn dicabut: kalau masih online, service direstart.
KICK_VERIFY_DELAY = 10
_over_score: dict[int, int] = {}
# acc_id -> (chat_id, message_id, teks_notif) supaya baris "Open -" bisa ditambahkan.
_lock_msgs: dict[int, tuple[int, int, str]] = {}


def _fmt_clock(ts: float | datetime.datetime | None) -> str:
    if ts is None:
        return "-"
    if isinstance(ts, (int, float)):
        ts = datetime.datetime.fromtimestamp(ts)
    return ts.strftime("%H:%M:%S")


def _pid_start_ts(pid: int) -> float | None:
    try:
        return psutil.Process(pid).create_time()
    except Exception:
        return None


async def _multi_login_report(acc_type: str, uname: str, sid: int,
                              ssh_map: dict, xray_api: dict) -> str:
    """Notif multi-login (HTML): <pre>DOMAIN/ISP</pre>, blockquote judul, daftar jam+IP."""
    srv = await get_server_by_id(sid)
    domain = (srv or {}).get("domain") or DOMAIN
    rows: list[tuple[float, str]] = []
    if acc_type == "ssh":
        for pid, ip in ssh_map.get(uname, []):
            rows.append((_pid_start_ts(pid) or time.time(), ip))
    else:
        for ip, seen in (xray_api.get(uname) or {}).get("entries", []):
            rows.append((float(seen), ip))
    rows.sort()
    # ISP = provider VPS (bukan ISP IP klien).
    try:
        isp = await get_server_isp()
    except Exception:
        isp = ""
    head = f"<pre>DOMAIN : {html.escape(domain)}\nISP    : {html.escape(isp or '-')}</pre>"
    lines = [
        head,
        f"<blockquote>Multi Login {html.escape(acc_type.upper())}</blockquote>",
        "",
        f"✓ {html.escape(uname)}",
    ]
    for ts, ip in rows:
        safe_ip = html.escape(ip)
        lines.append(f'{_fmt_clock(ts)} <a href="https://ipinfo.io/{safe_ip}">{safe_ip}</a>')
    return "\n".join(lines)


async def _send_lock_notice(bot, acc_id, chat_id, base_text: str):
    """Kirim notif multi-login; simpan agar blok Lock/Open bisa dilengkapi."""
    lock_hm = now_wib().strftime("%H:%M:%S")
    text = f"{base_text}\n\n<blockquote>Lock - {lock_hm}</blockquote>"
    try:
        msg = await bot.send_message(
            chat_id=chat_id, text=text,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        _lock_msgs[acc_id] = (chat_id, msg.message_id, base_text, lock_hm)
    except Exception:
        pass


async def _append_open_line(bot, acc_id):
    ref = _lock_msgs.pop(acc_id, None)
    if not ref:
        return
    chat_id, msg_id, base_text, lock_hm = ref
    open_hm = now_wib().strftime("%H:%M:%S")
    new_text = f"{base_text}\n\n<blockquote>Lock - {lock_hm}\nOpen - {open_hm}</blockquote>"
    try:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=msg_id, text=new_text,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    except Exception:
        try:
            await bot.send_message(
                chat_id=chat_id, text=f"Open - {open_hm}",
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
        except Exception:
            pass


async def _kick_zivpn():
    """Putuskan sesi UDP zivpn yang sudah berjalan (restart service singkat)."""
    if not KICK_VERIFY_DELAY:
        return
    await asyncio.to_thread(
        subprocess.run, ["systemctl", "restart", "zivpn"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
    )


async def _kick_xray(uname: str):
    """Pastikan koneksi user Xray benar-benar putus.

    Cabut user dari config (sync) sudah menolak koneksi baru; kalau setelah
    jeda user masih terlihat online di Stats API, restart xray (klien lain
    reconnect otomatis).
    """
    if KICK_VERIFY_DELAY:
        await asyncio.sleep(KICK_VERIFY_DELAY)
    # Hanya restart kalau user masih benar-benar beraktifitas (10 detik terakhir).
    # Akun yang sudah idle tidak perlu diputus paksa — tidak ada trafik lagi.
    if (get_xray_online_ips(10) or {}).get(uname):
        await asyncio.to_thread(
            subprocess.run, ["systemctl", "restart", "xray"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
        )


async def enforce_ip_limits(bot: Bot) -> None:
    """Tegakkan limit IP per akun.

    SSH: jumlah PID dropbear (=sesi/HP). Xray: jumlah IP unik 10 menit. zivpn:
    flow UDP (hanya bila cuma 1 akun zivpn). Aksi mengikuti setting
    `violation_action`: lock_temp (default) = kunci `lock_duration_min` menit,
    notif = beri tahu admin saja.
    """
    action = await get_setting("violation_action") or "lock_temp"
    if action not in ("lock_temp", "notif"):
        return
    try:
        dur_min = int(await get_setting("lock_duration_min") or 15)
    except Exception:
        dur_min = 15

    ssh_map = get_ssh_active_sessions()
    zivpn_ips = get_zivpn_online_ips()
    xray_api = get_xray_online_ips(120)
    if xray_api is None:
        xray_api = {u: {"ips": v.get("ips_now") or v["ips"], "last": v["last"]}
                    for u, v in get_xray_sessions(120).items()}

    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        cur = await db.execute(
            "SELECT id, tg_id, acc_type, username, limit_ip, is_locked, "
            "COALESCE(locked_until,''), COALESCE(violations,0), COALESCE(server_id,1), "
            "COALESCE(password_or_uuid,'') FROM accounts"
        )
        rows = await cur.fetchall()

    zivpn_accounts = [r for r in rows if r[2] == "zivpn"]
    now = datetime.datetime.now()

    for acc_id, tg_id, acc_type, uname, acc_lim, locked, locked_until, viol, sid, secret in rows:
        eff = await get_effective_limit_ip(tg_id, acc_lim)
        if eff <= 0:
            continue

        # --- auto-unlock setelah masa hukuman habis ---
        if locked == 1:
            if not str(locked_until).startswith(IPLIMIT_PREFIX):
                continue  # kunci manual / kuota: jangan disentuh
            try:
                until = datetime.datetime.fromisoformat(str(locked_until)[len(IPLIMIT_PREFIX):])
            except Exception:
                continue
            if now < until:
                continue
            async with aiosqlite.connect(DB_PATH, timeout=15) as db:
                await db.execute(
                    "UPDATE accounts SET is_locked = 0, locked_until = '' WHERE id = ?", (acc_id,)
                )
                await db.commit()
            _over_score.pop(acc_id, None)
            if acc_type == "ssh":
                await lock_ssh_on_server(sid, uname, lock=False, password=secret)
            elif acc_type == "zivpn":
                await add_zivpn_on_server(sid, secret)
            else:
                await sync_xray_by_server(sid)
            try:
                if acc_id in _lock_msgs:
                    await _append_open_line(bot, acc_id)
                else:
                    await bot.send_message(
                        chat_id=tg_id,
                        text=f"Open - {now_wib().strftime('%H:%M:%S')}",
                    )
            except Exception:
                pass
            continue

        # --- hitung pemakaian ---
        if acc_type == "ssh":
            used = len(ssh_map.get(uname, []))
        elif acc_type == "zivpn":
            used = len(zivpn_ips) if len(zivpn_accounts) == 1 else 0
        else:
            # ips_now = prefix jaringan yang aktif 90 detik terakhir; IP seluler
            # yang berganti saat reconnect tidak dihitung sebagai perangkat baru.
            _xr = xray_api.get(uname) or {}
            used = _xr.get("count", len(_xr.get("ips", ())))
        if used <= eff:
            # Skor meluruh, tidak langsung nol: PID koneksi SSH dan IP seluler
            # naik-turun, reset keras membuat pelanggaran tak pernah terkunci.
            prev = _over_score.get(acc_id, 0)
            if prev:
                _over_score[acc_id] = prev - 1
            continue
        # Jejak audit: IP apa saja yang dibaca saat melebihi limit.
        try:
            _ips = sorted((xray_api.get(uname) or {}).get("ips", []))[:20]
            with open("/var/log/ip-limit-debug.log", "a") as _f:
                _f.write(f"{now.strftime('%Y-%m-%d %H:%M:%S')} {acc_type} {uname} "
                         f"used={used} limit={eff} ips={_ips}\n")
        except Exception:
            pass
        # Anti false-positive: hanya kunci bila melebihi limit beberapa cek berturut.
        _over_score[acc_id] = _over_score.get(acc_id, 0) + 1
        if _over_score[acc_id] < IP_GUARD_STRIKES:
            continue

        if action == "notif":
            try:
                await bot.send_message(
                    chat_id=ADMIN_ID,
                    text=(f"⚠️ <b>Limit IP Terlampaui</b>\n\n"
                          f"• <b>Akun:</b> <code>{html.escape(uname)}</code> ({acc_type.upper()})\n"
                          f"• <b>Dipakai:</b> {used} IP | <b>Limit:</b> {eff} IP\n"
                          f"<i>Aksi diset 'notif' — akun tidak dikunci.</i>"),
                )
            except Exception:
                pass
            continue

        until = now + datetime.timedelta(minutes=dur_min)
        async with aiosqlite.connect(DB_PATH, timeout=15) as db:
            await db.execute(
                "UPDATE accounts SET is_locked = 1, locked_until = ?, violations = ? WHERE id = ?",
                (IPLIMIT_PREFIX + until.isoformat(timespec="seconds"), viol + 1, acc_id),
            )
            await db.commit()
        if acc_type == "ssh":
            # usermod -L + pkill -9 -u <user> → sesi langsung terputus.
            await lock_ssh_on_server(sid, uname, lock=True, password=secret)
        elif acc_type == "zivpn":
            await remove_zivpn_on_server(sid, secret)
            await _kick_zivpn()
        else:
            # Cabut user dari config (koneksi baru ditolak), lalu paksa putus:
            # kalau masih terlihat online, restart xray (klien lain reconnect).
            await sync_xray_by_server(sid)
            await _kick_xray(uname)
        try:
            _text = await _multi_login_report(acc_type, uname, sid, ssh_map, xray_api)
            await _send_lock_notice(bot, acc_id, tg_id, _text)
        except Exception:
            pass


async def _periodic_ip_guard_loop(bot: Bot):
    # Cek tiap 30 detik: pelanggaran diputus ~30-60 detik setelah terdeteksi.
    await asyncio.sleep(60)
    while True:
        try:
            await enforce_ip_limits(bot)
        except Exception as e:
            print(f"[IP-GUARD LOOP ERROR] {e}")
        await asyncio.sleep(30)


async def scheduler_loop(bot: Bot):
    asyncio.create_task(_periodic_tg_auto_backup(bot))
    asyncio.create_task(_periodic_auto_heal_loop(bot))
    asyncio.create_task(_periodic_ip_guard_loop(bot))
    from .login_notifier import periodic_online_report_loop
    asyncio.create_task(periodic_online_report_loop(bot))

    # Pasang daftar command /start & /menu di tombol samping kolom chat Telegram
    try:
        await bot.set_my_commands([
            BotCommand(command="start", description="🚀 Buka Menu Utama Bot"),
            BotCommand(command="menu", description="📋 Tampilkan Menu Utama"),
        ])
    except Exception:
        pass

    # Beri jeda 3 detik saat startup agar bot langsung merespons /start tanpa tertahan
    await asyncio.sleep(3)

    kb_start_btn = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🚀 Buka Menu Utama (/start)", callback_data="menu_main")]
    ])

    while True:
        try:
            # 1. Tarik bandwidth, vnStat, dan daftar IP aktif dari semua server secara non-blocking
            await refresh_all_servers_live_stats(force=True)

            # 1b. (notifikasi login per-event tidak lagi dikirim ke topic — hanya report berkala)
            # (ssh_sessions/xray_ips untuk deteksi multi-login sudah tak dibutuhkan —
            # fitur penegakan multi-login dihapus.)

            now_dt = now_wib().replace(tzinfo=None)
            now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")

            servers_list = await get_servers_with_usage(only_active=False)
            srv_map = {int(s["id"]): s["name"] for s in servers_list}

            async with aiosqlite.connect(DB_PATH, timeout=20) as db:
                db.row_factory = aiosqlite.Row
                async with db.execute("SELECT * FROM accounts") as cur:
                    all_accounts = [dict(r) for r in await cur.fetchall()]

            expired_ids: list[int] = []
            affected_xray_srvs: set[int] = set()
            backup_needed = False

            # 2. Periksa Akun Expired, Buka Kunci Otomatis & Cek Kuota GB
            for acc in all_accounts:
                aid = int(acc["id"])
                uid = int(acc["tg_id"])
                atype = acc["acc_type"]
                uname = acc["username"]
                secret = acc["password_or_uuid"]
                exp_str = str(acc.get("expired_at") or "").replace("WIB", "").strip()
                is_locked = int(acc.get("is_locked") or 0)
                locked_until = str(acc.get("locked_until") or "").strip()
                sid = int(acc.get("server_id") or 1)
                q_gb = float(acc.get("quota_gb") or 0)
                u_bytes = int(acc.get("used_bytes") or 0)
                created_at = str(acc.get("created_at") or "-")
                s_name = srv_map.get(sid, f"Server #{sid}")

                # A. Cek Masa Aktif (Expired)
                if exp_str and exp_str.lower() != "unlimited":
                    exp_dt = None
                    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                        try:
                            exp_dt = datetime.datetime.strptime(exp_str, fmt)
                            break
                        except Exception:
                            continue
                    if exp_dt and now_dt >= exp_dt:
                        expired_ids.append(aid)
                        if atype == "ssh":
                            await delete_ssh_on_server(sid, uname)
                        elif atype == "zivpn":
                            # Password ZiVPN = kredensial plaintext (secret), bukan uname.
                            await remove_zivpn_on_server(sid, secret)
                        else:
                            affected_xray_srvs.add(sid)
                        try:
                            # Toggle notif expired ke user
                            if (await get_setting("notif_expired_user")) == "1":
                                msg = (
                                    "⏰ <b>Pemberitahuan Akun Expired</b>\n\n"
                                    f"• <b>Akun:</b> <code>{html.escape(uname)}</code> ({atype.upper()})\n"
                                    f"• <b>Server:</b> <code>{html.escape(s_name)}</code>\n"
                                    f"• <b>Tanggal Buat:</b> <code>{html.escape(created_at)} WIB</code>\n"
                                    f"• <b>Tanggal Expired:</b> <code>{html.escape(exp_str)} WIB</code>\n"
                                    f"• <b>Keterangan:</b> Lewat waktu expired ({now_str} WIB)\n\n"
                                    "Akun telah dihapus otomatis dari server."
                                )
                                await bot.send_message(chat_id=uid, text=msg, reply_markup=kb_start_btn)
                        except Exception:
                            pass
                        continue

                # B. Cek Kuota Bandwidth Habis
                if q_gb > 0 and u_bytes >= int(q_gb * (1024**3)) and is_locked == 0:
                    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
                        await db.execute(
                            "UPDATE accounts SET is_locked = 1, locked_until = 'QUOTA_EXCEEDED' WHERE id = ?",
                            (aid,)
                        )
                        await db.commit()
                    if atype == "ssh":
                        await lock_ssh_on_server(sid, uname, lock=True)
                    else:
                        # Non-SSH (termasuk zivpn): cukup flag is_locked di DB,
                        # konsisten dgn Xray — tidak mencabut kredensial.
                        affected_xray_srvs.add(sid)
                    backup_needed = True
                    try:
                        await bot.send_message(
                            chat_id=uid,
                            text=(
                                "📦 <b>Pemberitahuan Kuota Bandwidth Habis</b>\n\n"
                                f"• <b>Akun:</b> <code>{html.escape(uname)}</code> ({atype.upper()})\n"
                                f"• <b>Pemakaian:</b> <code>{format_bytes_human(u_bytes)} / {q_gb:g} GB</code>\n\n"
                                "Akun Anda telah dikunci otomatis karena melewati batas kuota."
                            ),
                            reply_markup=kb_start_btn
                        )
                    except Exception:
                        pass
                    continue

                # (Buka-kunci otomatis hukuman multi-login dihapus — fitur multi-login
                # sudah dihapus. Kuota tetap dikunci 'QUOTA_EXCEEDED' sampai admin reset.)

            if expired_ids:
                async with aiosqlite.connect(DB_PATH, timeout=15) as db:
                    placeholders = ",".join(["?"] * len(expired_ids))
                    await db.execute(f"DELETE FROM accounts WHERE id IN ({placeholders})", expired_ids)
                    await db.commit()
                backup_needed = True

            # 3. (Penegakan Limit IP Multi-Login telah dihapus atas permintaan user —
            # laporan penggunaan tetap dikirim ke topic grup.)

            # 4. Penegakan Kuota Bandwidth per-Server (GB)
            # Total pemakaian server = jumlah used_bytes seluruh akun di server tsb
            # (sama dgn cara panel statistik menjumlahkannya). Jika melewati
            # servers.quota_gb (>0), matikan server (is_active=0) agar tak bisa
            # dibuat akun baru & beri tahu admin. Server =0 berarti Unlimited.
            srv_rows = await get_servers_with_usage(only_active=False)
            srv_totals: dict[int, int] = {}
            async with aiosqlite.connect(DB_PATH, timeout=15) as db:
                async with db.execute(
                    "SELECT COALESCE(server_id, 1), SUM(COALESCE(used_bytes, 0)) FROM accounts GROUP BY COALESCE(server_id, 1)"
                ) as cur:
                    for r in await cur.fetchall():
                        srv_totals[int(r[0])] = int(r[1] or 0)
                for s in srv_rows:
                    sq = int(s["id"])
                    srv_quota_gb = float(s.get("quota_gb") or 0)
                    if srv_quota_gb <= 0:
                        continue
                    srv_used = srv_totals.get(sq, 0)
                    if srv_used >= int(srv_quota_gb * (1024**3)):
                        await db.execute("UPDATE servers SET is_active = 0 WHERE id = ?", (sq,))
                        await db.commit()
                        affected_xray_srvs.add(sq)
                        try:
                            await bot.send_message(
                                chat_id=ADMIN_ID,
                                text=(
                                    "🛑 <b>Kuota Bandwidth Server Habis</b>\n\n"
                                    f"• <b>Server:</b> <code>{html.escape(str(s['name']))}</code>\n"
                                    f"• <b>Pemakaian:</b> <code>{format_bytes_human(srv_used)} / {srv_quota_gb:g} GB</code>\n\n"
                                    "Server dimatikan otomatis (tidak bisa menerima akun baru) karena melewati batas kuota bandwidth."
                                ),
                            )
                        except Exception:
                            pass

            for x_sid in affected_xray_srvs:
                await sync_xray_by_server(x_sid)

            if backup_needed:
                await generate_portable_backup_sh()

        except Exception as e:
            print(f"[SCHEDULER ERROR] {e}")

        await asyncio.sleep(20)