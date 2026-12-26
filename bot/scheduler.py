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
from .config import DB_PATH, ADMIN_ID, now_wib, DOMAIN
from .db import (
    get_setting, get_servers_with_usage, add_log, get_server_by_id, set_admin_role
)
from .system_manager import (
    refresh_all_servers_live_stats,
    lock_ssh_on_server, delete_ssh_on_server, sync_xray_by_server,
    remove_zivpn_on_server, add_zivpn_on_server,
    generate_portable_backup_sh, format_bytes_human, run_auto_heal_and_monitor,
    get_ssh_active_sessions, get_xray_sessions, get_xray_online_ips, get_zivpn_online_ips,
    normalize_client_ip,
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

async def _periodic_ssh_bf_loop(bot: Bot):
    """Notifikasi brute-force SSH (on/off: setting feat_ssh_bf_notif)."""
    await asyncio.sleep(90)
    from .ssh_bruteforce import check_ssh_bruteforce
    while True:
        try:
            if (await get_setting("feat_ssh_bf_notif")) != "0":
                await check_ssh_bruteforce(bot)
        except Exception as e:
            print(f"[SSH-BF LOOP ERROR] {e}")
        await asyncio.sleep(120)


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
# Hapus akun expired dari server+DB (False = hanya kunci & beri tahu sekali).
AUTO_DELETE = os.environ.get("EXPIRED_AUTO_DELETE", "1").lower() not in ("0", "false", "no")

EXPIRED_TITLES = {
    "ssh": "SSH/Dropbear Account Expired",
    "vless": "VLESS Account Expired",
    "vmess": "VMess Account Expired",
    "trojan": "Trojan Account Expired",
    "zivpn": "ZiVPN Account Expired",
}


async def _domain_name() -> str:
    """/etc/xray/domain kalau ada, kalau tidak pakai DOMAIN dari config bot."""
    try:
        with open("/etc/xray/domain") as f:
            d = f.read().strip()
            if d:
                return d
    except Exception:
        pass
    return (DOMAIN or "").strip() or "-"


def _split_pre_block(text: str, limit: int = 3000) -> list[str]:
    """Pecah isi <pre> per baris agar tiap pesan < 4096 karakter."""
    out, cur = [], []
    for line in text.splitlines():
        if sum(len(x) + 1 for x in cur) + len(line) + 1 > limit and cur:
            out.append("\n".join(cur))
            cur = []
        cur.append(line)
    if cur:
        out.append("\n".join(cur))
    return out or [""]


async def _server_head(sid: int | None) -> str:
    """Header DOMAIN/ISP milik server pemilik akun (bukan selalu VPS utama)."""
    srv = await get_server_by_id(sid) if sid else None
    domain = ((srv or {}).get("domain") or await _domain_name() or "-").strip()
    try:
        isp = re.sub(r"^AS\d+\s+", "", (await get_server_isp((srv or {}).get("ip")) or "").strip()) or "-"
    except Exception:
        isp = "-"
    return f"<pre>DOMAIN : {html.escape(domain)}\nISP    : {html.escape(isp)}</pre>"


async def send_expired_report(bot: Bot, by_type: dict, chat_id: int | None = None) -> None:
    """Kirim rekap akun yang baru kedaluwarsa per tipe akun.

    Key `by_type`: atype (str, server utama) atau (atype, server_id).
    `chat_id` diisi untuk notifikasi per user; kosong = pakai target admin/grup.
    """
    if not by_type:
        return
    from .login_notifier import send_alert
    for key, rows in by_type.items():
        if isinstance(key, tuple):
            atype, sid = key
        else:
            atype, sid = key, None
        head = await _server_head(sid)
        rows = sorted(rows)
        width = max((len(u) for u, _ in rows), default=0)
        body = "\n".join(f"{html.escape(u).ljust(width)} | {html.escape(d)}" for u, d in rows)
        blocks = _split_pre_block(body)
        total = len(rows)
        for i, block in enumerate(blocks):
            text = (f"{head}\n<blockquote>{html.escape(EXPIRED_TITLES.get(atype, atype.upper() + ' Account Expired'))}</blockquote>"
                    f"\n<pre>{block}</pre>")
            if i == len(blocks) - 1:
                text += f"\n\n<b>Total : {total}</b>"
            if chat_id is None:
                await send_alert(bot, text)
            else:
                try:
                    await bot.send_message(
                        chat_id=chat_id, text=text,
                        link_preview_options=LinkPreviewOptions(is_disabled=True),
                    )
                except Exception:
                    pass
# Jeda verifikasi setelah user Xray/zivpn dicabut: kalau masih online, service direstart.
KICK_VERIFY_DELAY = 10
_over_score: dict[int, int] = {}
# PID sesi SSH pada pengecekan sebelumnya -> saring burst reconnect.
_ssh_pid_prev: dict[int, set[int]] = {}
# Prefix jaringan perangkat Xray pada pengecekan sebelumnya.
_xray_dev_prev: dict[int, set[str]] = {}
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
                              ssh_map: dict, xray_api: dict,
                              used_devices: int | None = None) -> str:
    """Notif multi-login (HTML): <pre>DOMAIN/ISP</pre>, blockquote judul, daftar jam+IP."""
    srv = await get_server_by_id(sid)
    domain = (srv or {}).get("domain") or DOMAIN
    rows: list[tuple[float, str]] = []
    total_sess = 0
    if acc_type == "ssh":
        for pid, ip in ssh_map.get(uname, []):
            total_sess += 1
            if ip in ("127.0.0.1", "::1"):
                continue  # sesi via SlowDNS tidak membawa IP klien
            rows.append((_pid_start_ts(pid) or time.time(), ip))
    else:
        _info = xray_api.get(uname) or {}
        _entries = _info.get("entries")
        if _entries:
            for ip, seen in _entries:
                rows.append((float(seen), ip))
        else:
            for ip in _info.get("ips", ()):  # tanpa timestamp: pakai daftar IP
                rows.append((time.time(), ip))
    rows.sort()
    # ISP = provider VPS pemilik akun (bukan ISP IP klien).
    try:
        isp = re.sub(r"^AS\d+\s+", "", (await get_server_isp((srv or {}).get("ip")) or "").strip())
    except Exception:
        isp = ""
    head = f"<pre>DOMAIN : {html.escape(domain)}\nISP    : {html.escape(isp or '-')}</pre>"
    lines = [
        head,
        f"<blockquote>Multi Login {html.escape(acc_type.upper())}</blockquote>",
        "",
        f"✓ {html.escape(uname)}",
    ]
    if not rows:
        if acc_type == "ssh":
            lines.append(f"<i>(IP klien tidak tersedia — {total_sess} sesi lewat SlowDNS)</i>")
        else:
            n_dev = used_devices or 0
            lines.append(f"<i>({n_dev} perangkat terdeteksi — detail IP tidak terbaca)</i>")
    for ts, ip in rows:
        safe_ip = html.escape(ip)
        lines.append(f'{_fmt_clock(ts)} <a href="https://ipinfo.io/{safe_ip}">{safe_ip}</a>')
    return "\n".join(lines)


async def _send_lock_notice(bot, acc_id, chat_id, base_text: str, dur_min: int = 15) -> str:
    """Kirim notif multi-login; simpan agar blok Lock/Open bisa dilengkapi."""
    now_dt = now_wib()
    lock_hm = now_dt.strftime("%H:%M:%S")
    open_hm = (now_dt + datetime.timedelta(minutes=max(1, int(dur_min or 15)))).strftime("%H:%M:%S")
    text = f"{base_text}\n\n<blockquote>Lock - {lock_hm}\nOpen - {open_hm}</blockquote>"
    try:
        msg = await bot.send_message(
            chat_id=chat_id, text=text,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        _lock_msgs[acc_id] = (chat_id, msg.message_id, base_text, lock_hm, open_hm)
        return text
    except Exception:
        return ""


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


async def _kick_ssh(sessions: list) -> None:
    """Putuskan sesi SSH: bunuh proses dropbear anak milik sesi itu.

    `pkill -u <user>` tidak mempan karena dropbear anak berjalan sebagai root
    dan sesi tunneling tidak punya shell milik user. PID diambil dari peta
    sesi (ss + log auth), jadi yang terbunuh hanya sesi akun ini.
    """
    pids = [int(pid) for pid, _ in sessions if pid]
    if not pids:
        return
    await asyncio.to_thread(
        subprocess.run, ["kill", "-9", *map(str, pids)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
    )


async def _kick_xray(uname: str):
    """Putuskan sesi Xray yang sudah berjalan.

    Mencabut user dari config hanya menolak koneksi baru — sesi yang sudah
    terbentuk tetap jalan sampai socket-nya ditutup. Karena itu xray direstart
    (klien lain reconnect otomatis dalam ~1 detik).
    """
    await asyncio.to_thread(
        subprocess.run, ["systemctl", "restart", "xray"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
    )


async def enforce_ip_limits(bot: Bot) -> None:
    """Tegakkan limit IP per akun.

    SSH: jumlah PID dropbear (=sesi/HP). Xray: jumlah perangkat (prefix IP).
    ZiVPN (UDP) tidak dihitung — tidak ada sesi per akun. Aksi mengikuti setting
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
    xray_api = get_xray_online_ips(120)
    if xray_api is None:
        xray_api = {}
    for u, v in get_xray_sessions(300).items():
        if u in xray_api:
            continue
        ips = v.get("ips_now") or v["ips"]
        if ips or v.get("last", 999) <= 300:
            xray_api[u] = {"ips": ips, "count": len(ips), "last": v.get("last", 0)}

    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        cur = await db.execute(
            "SELECT id, tg_id, acc_type, username, limit_ip, is_locked, "
            "COALESCE(locked_until,''), COALESCE(violations,0), COALESCE(server_id,1), "
            "COALESCE(password_or_uuid,''), COALESCE(notify_text,''), "
            "COALESCE(notify_chat,0), COALESCE(notify_msg,0) FROM accounts"
        )
        rows = await cur.fetchall()

    now = datetime.datetime.now()

    for (acc_id, tg_id, acc_type, uname, acc_lim, locked, locked_until, viol, sid, secret,
         n_text, n_chat, n_msg) in rows:
        if acc_type == "zivpn":
            continue  # ZiVPN (UDP) tidak punya hitungan sesi per akun → dikecualikan
        if acc_type != "ssh":
            # Xray/SlowDNS tidak bisa memastikan IP asli klien (selalu 127.0.0.1
            # atau IP resolve DNS) → jangan pernah menegakkan/notif multi-login.
            continue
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
            cur_pids = {int(pid) for pid, _ in ssh_map.get(uname, []) if pid}
            prev_pids = _ssh_pid_prev.get(acc_id)
            _ssh_pid_prev[acc_id] = cur_pids
            # Hanya sesi yang bertahan di dua pengecekan (~30s) yang dihitung,
            # supaya burst reconnect (1 HP buka/tutup sesi cepat) tidak dianggap
            # banyak perangkat.
            used = len(cur_pids & prev_pids) if prev_pids is not None else 0
        else:
            # ips_now = prefix jaringan yang aktif 90 detik terakhir; IP seluler
            # yang berganti saat reconnect tidak dihitung sebagai perangkat baru.
            _xr = xray_api.get(uname) or {}
            _keys = set()
            for _ip in _xr.get("ips", ()):
                _norm = normalize_client_ip(_ip)
                if _norm:
                    _keys.add(_norm[0])
            _prev = _xray_dev_prev.get(acc_id)
            _xray_dev_prev[acc_id] = _keys
            # Butuh perangkat yang sama muncul di 2 pengecekan berturut: perpindahan
            # WiFi<->seluler (IP berubah) tidak dihitung sebagai perangkat baru.
            used = len(_keys & _prev) if _prev is not None else 0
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
            await lock_ssh_on_server(sid, uname, lock=True, password=secret)
            await _kick_ssh(ssh_map.get(uname, []))
        else:
            # Cabut user dari config (koneksi baru ditolak), lalu paksa putus:
            # kalau masih terlihat online, restart xray (klien lain reconnect).
            await sync_xray_by_server(sid)
            await _kick_xray(uname)
        try:
            _text = await _multi_login_report(acc_type, uname, sid, ssh_map, xray_api, used)
            _full = await _send_lock_notice(bot, acc_id, tg_id, _text, dur_min)
            if _full:
                _ref = _lock_msgs.get(acc_id)
                try:
                    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
                        await db.execute(
                            "UPDATE accounts SET notify_chat = ?, notify_msg = ?, notify_text = ? WHERE id = ?",
                            ((_ref[0] if _ref else tg_id), (_ref[1] if _ref else 0), _full, acc_id),
                        )
                        await db.commit()
                except Exception:
                    pass
            # Salinan ke grup/topic bila target notifikasi diarahkan ke topic.
            if _full and (await get_setting("alert_target") or "admin").strip().lower() == "topic":
                from .login_notifier import send_alert
                await send_alert(bot, _full)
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


async def revoke_expired_admins(bot: Bot) -> None:
    """Cabut status Admin Terbatas yang masa jabatannya sudah habis."""
    now_str = now_wib().strftime("%Y-%m-%d %H:%M:%S")
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        async with db.execute(
            "SELECT tg_id, COALESCE(admin_until,'') FROM users "
            "WHERE is_admin = 1 AND COALESCE(admin_role,'') = 'limited' "
            "AND COALESCE(admin_until,'') <> '' AND admin_until <= ?",
            (now_str,),
        ) as cur:
            rows = await cur.fetchall()
    for tg_id, until in rows:
        await set_admin_role(int(tg_id), "")
        await add_log(int(tg_id), "ADMIN_EXPIRED", f"Admin terbatas berakhir ({until})")
        for chat in {ADMIN_ID, int(tg_id)} - {0}:
            try:
                await bot.send_message(
                    chat_id=chat,
                    text=("⏳ <b>Masa Jabatan Admin Berakhir</b>\n\n"
                          f"• <b>ID:</b> <code>{tg_id}</code>\n"
                          f"• <b>Berakhir:</b> <code>{html.escape(str(until))}</code>\n\n"
                          "Status <b>Admin Terbatas</b> otomatis dicabut. "
                          "Owner bisa menambahkannya lagi kapan saja."),
                )
            except Exception:
                pass


async def stamp_last_seen() -> int:
    """Catat last_seen untuk akun yang sedang online (SSH + Xray API).

    Dipakai fitur hapus akun offline: tanpa ini tidak ada data "terakhir terlihat".
    """
    online: set[str] = set(get_ssh_active_sessions().keys())
    xr = get_xray_online_ips(120)
    if xr:
        online |= set(xr.keys())
    if not online:
        return 0
    ts = now_wib().strftime("%Y-%m-%d %H:%M:%S")
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await db.executemany(
            "UPDATE accounts SET last_seen = ? WHERE username = ?", [(ts, u) for u in online]
        )
        await db.commit()
    return len(online)


async def _periodic_last_seen_loop(bot: Bot):
    await asyncio.sleep(150)
    while True:
        try:
            await stamp_last_seen()
        except Exception as e:
            print(f"[LAST-SEEN LOOP ERROR] {e}")
        await asyncio.sleep(300)


async def _periodic_admin_expiry_loop(bot: Bot):
    await asyncio.sleep(120)
    while True:
        try:
            await revoke_expired_admins(bot)
        except Exception as e:
            print(f"[ADMIN-EXPIRY LOOP ERROR] {e}")
        await asyncio.sleep(300)


async def scheduler_loop(bot: Bot):
    asyncio.create_task(_periodic_tg_auto_backup(bot))
    asyncio.create_task(_periodic_ssh_bf_loop(bot))
    asyncio.create_task(_periodic_auto_heal_loop(bot))
    asyncio.create_task(_periodic_ip_guard_loop(bot))
    asyncio.create_task(_periodic_admin_expiry_loop(bot))
    asyncio.create_task(_periodic_last_seen_loop(bot))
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
            expired_report: dict[tuple[str, int], list[tuple[str, str]]] = {}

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
                        if not AUTO_DELETE:
                            # Kebijakan: hanya kunci + beri tahu sekali (tak hapus).
                            if is_locked == 1 and locked_until == "EXPIRED":
                                continue
                            async with aiosqlite.connect(DB_PATH, timeout=15) as db:
                                await db.execute(
                                    "UPDATE accounts SET is_locked = 1, locked_until = 'EXPIRED' WHERE id = ?",
                                    (aid,),
                                )
                                await db.commit()
                            if atype == "ssh":
                                await lock_ssh_on_server(sid, uname, lock=True)
                            elif atype == "zivpn":
                                await remove_zivpn_on_server(sid, secret)
                            else:
                                affected_xray_srvs.add(sid)
                            expired_report.setdefault((atype, sid), []).append((uname, exp_dt.strftime("%Y-%m-%d")))
                            try:
                                if (await get_setting("notif_expired_user")) == "1":
                                    await send_expired_report(
                                        bot, {(atype, sid): [(uname, exp_dt.strftime("%Y-%m-%d"))]}, chat_id=uid
                                    )
                            except Exception:
                                pass
                            continue
                        expired_ids.append(aid)
                        expired_report.setdefault((atype, sid), []).append((uname, exp_dt.strftime("%Y-%m-%d")))
                        if atype == "ssh":
                            await delete_ssh_on_server(sid, uname)
                        elif atype == "zivpn":
                            # Password ZiVPN = kredensial plaintext (secret), bukan uname.
                            await remove_zivpn_on_server(sid, secret)
                        else:
                            affected_xray_srvs.add(sid)
                        try:
                            # Notif ke user format sama dengan laporan admin/grup.
                            if (await get_setting("notif_expired_user")) == "1":
                                await send_expired_report(
                                    bot, {(atype, sid): [(uname, exp_dt.strftime("%Y-%m-%d"))]}, chat_id=uid
                                )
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

            if expired_report:
                await send_expired_report(bot, expired_report)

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