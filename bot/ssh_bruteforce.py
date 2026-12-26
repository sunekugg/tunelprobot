"""Guard SSH brute-force → notifikasi admin (on/off lewat setting `feat_ssh_bf_notif`).

Satu fungsi: cek_ssh_bruteforce(bot) dipanggil loop scheduler tiap 2 menit.
Sumber data: journald host lokal (sshd) + node remote via SSH (satu perintah).
Ambang: >= 20 auth gagal dari satu IP dalam 5 menit, atau MaxStartups throttling.
Anti-spam: satu laporan per (server, ip) per 6 jam, disimpan di settings JSON.
"""
from __future__ import annotations

import html
import json
import re
import time

from .config import ADMIN_ID, now_wib
from .db import get_setting, set_setting, get_servers_with_usage
from .system_manager import _run_remote_ssh_detail_sync

BF_WINDOW_MIN = 10
BF_THRESHOLD = 15
BF_COOLDOWN_SEC = 6 * 3600
BF_STATE_KEY = "ssh_bf_notif_state"
BF_TOGGLE_KEY = "feat_ssh_bf_notif"

_LOCAL_CMD = (
    "journalctl --since '-10 min' --no-pager -o cat 2>/dev/null | "
    "grep -aE 'Failed password|authentication failure|Connection closed by authenticating' | "
    "grep -aoE '(from |rhost=)[0-9a-fA-F.:]+' | sed -E 's/^(from |rhost=)//' | "
    "sort | uniq -c | sort -rn | head -20; echo GUARD:; "
    "journalctl --since '-10 min' --no-pager -o cat 2>/dev/null | grep -c 'past MaxStartups' || true"
)


def _parse_guard(raw: str) -> tuple[dict[str, int], int]:
    counts: dict[str, int] = {}
    throttled = 0
    part = raw.split("GUARD:")
    for ln in part[0].splitlines():
        m = re.match(r"^\s*(\d+)\s+(\S+)$", ln.strip())
        if m and int(m.group(1)) >= BF_THRESHOLD:
            counts[m.group(2)] = int(m.group(1))
    if len(part) > 1:
        m = re.match(r"^\s*(\d+)", part[1].strip())
        if m:
            throttled = int(m.group(1))
    return counts, throttled


async def _load_state() -> dict:
    try:
        return json.loads(await get_setting(BF_STATE_KEY) or "{}") or {}
    except Exception:
        return {}


async def check_ssh_bruteforce(bot) -> int:
    """Kirim notifikasi brute-force yang belum pernah dilaporkan. Return jumlah alert."""
    if (await get_setting(BF_TOGGLE_KEY)) == "0":
        return 0
    servers = await get_servers_with_usage(only_active=False)
    state = await _load_state()
    now = time.time()
    sent = 0

    for srv in servers:
        sid = int(srv["id"])
        name = srv.get("name") or f"Server #{sid}"
        if int(srv.get("is_local", 0) or 0) == 1:
            import asyncio
            import subprocess
            try:
                raw = await asyncio.to_thread(
                    subprocess.check_output, ["bash", "-c", _LOCAL_CMD], text=True, timeout=20
                )
            except Exception:
                continue
        else:
            ok, raw = await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, _LOCAL_CMD, 20)
            if not ok:
                continue

        counts, throttled = _parse_guard(raw or "")
        fresh: list[tuple[str, int]] = []
        for ip, n in sorted(counts.items(), key=lambda kv: -kv[1]):
            key = f"{sid}|{ip}"
            last = float(state.get(key, 0) or 0)
            if now - last < BF_COOLDOWN_SEC:
                continue
            state[key] = now
            fresh.append((ip, n))

        if throttled:
            tkey = f"{sid}|throttle"
            if now - float(state.get(tkey, 0) or 0) < BF_COOLDOWN_SEC:
                throttled = 0
            else:
                state[tkey] = now

        if not fresh and not throttled:
            continue

        lines = [
            "🛡 <b>PERINGATAN BRUTE-FORCE SSH</b>",
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"🖥 <b>Server:</b> <code>{html.escape(str(name))}</code>",
            f"🕒 <b>Waktu:</b> <code>{now_wib().strftime('%Y-%m-%d %H:%M:%S WIB')}</code>",
            f"📊 <b>Jendela:</b> <code>{BF_WINDOW_MIN} menit</code>",
        ]
        if fresh:
            lines.append("<b>Top IP penyerang:</b>")
            for ip, n in fresh[:5]:
                lines.append(f"• <code>{html.escape(ip)}</code> — <b>{n}</b> gagal")
        if throttled:
            lines.append(f"⚠️ <code>MaxStartups throttling</code>: <b>{throttled}</b> koneksi ditolak")
        lines += [
            "━━━━━━━━━━━━━━━━━━━━━━",
            "ℹ️ <i>Matikan notifikasi: Panel Admin → 🎛 ON/OFF Fitur.</i>",
        ]
        try:
            await bot.send_message(chat_id=ADMIN_ID, text="\n".join(lines))
            sent += 1
        except Exception:
            pass

    # Prune entri basi
    cutoff = now - BF_COOLDOWN_SEC * 2
    state = {k: v for k, v in state.items() if float(v or 0) >= cutoff}
    try:
        await set_setting(BF_STATE_KEY, json.dumps(state))
    except Exception:
        pass
    return sent
