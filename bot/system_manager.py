from __future__ import annotations
import os
import sys
import logging
import time
import json
import html
import re
import asyncio
import datetime
import asyncio
import base64
import ipaddress
import datetime
import html
import json
import os
import pwd
import re
import shlex
import subprocess
import time
import aiohttp
import psutil
import aiosqlite
from .config import DB_PATH, XRAY_CONFIG, XRAY_ACCESS_LOG, AUTO_BACKUP_SH, DOMAIN, ADMIN_ID, now_wib
from .db import get_server_by_id, get_servers_with_usage, get_setting, get_user_tg_username

_ISP_CACHE: dict[str, tuple[str, str, float]] = {}  # key (ip / "") -> (city, isp, ts)
SSH_KEY_PRIV = "/root/.ssh/id_ed25519_vpn"
SSH_KEY_PUB = "/root/.ssh/id_ed25519_vpn.pub"

# Cache global untuk sesi online & resource seluruh server (Lokal + Remote Nodes)
_CLUSTER_ONLINE_CACHE: dict = {
    "ssh_by_srv": {},     # {server_id: {username: [ip1, ip2]}}
    "xray_by_srv": {},    # {server_id: {username: [ip1, ip2]}}
    "node_stats": {},     # {server_id: {"ram": ..., "rx_gb": ..., "tx_gb": ..., "online": True}}
    "ts": 0.0
}

def format_bytes_human(num_bytes: int | float) -> str:
    b = float(num_bytes or 0)
    if b < 1024:
        return f"{int(b)} B"
    if b < 1024**2:
        return f"{b / 1024:.2f} KB"
    if b < 1024**3:
        return f"{b / (1024**2):.2f} MB"
    return f"{b / (1024**3):.2f} GB"

async def get_isp_info(ip: str | None = None) -> tuple[str, str]:
    """Kota & ISP untuk IP server tertentu. ip=None -> IP bot ini sendiri."""
    key = (ip or "").strip()
    if key in ("127.0.0.1", "localhost", "::1"):
        key = ""
    now = time.time()
    hit = _ISP_CACHE.get(key)
    if hit and now - hit[2] < 3600:
        return hit[0], hit[1]
    city, isp = "Jakarta", "Cloud ISP"
    try:
        url = f"http://ip-api.com/json/{key}?fields=status,city,isp" if key else "http://ip-api.com/json/"
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=5) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if not key or data.get("status") == "success":
                        city = data.get("city") or "Jakarta"
                        isp = data.get("isp") or "Cloud Provider"
                        _ISP_CACHE[key] = (city, isp, now)
    except Exception:
        pass
    return city, isp

_IP_ISP_CACHE: dict[str, tuple[str, float]] = {}


async def get_ip_isp(ip: str) -> str:
    """Nama ISP/org untuk satu IP klien (cache 6 jam, dipakai notif multi-login)."""
    if not ip or ip in ("127.0.0.1", "::1"):
        return ""
    now = time.time()
    hit = _IP_ISP_CACHE.get(ip)
    if hit and now - hit[1] < 6 * 3600:
        return hit[0]
    try:
        async with aiohttp.ClientSession() as session:
            url = f"http://ip-api.com/json/{ip}?fields=status,isp,org,as"
            async with session.get(url, timeout=5) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if data.get("status") == "success":
                        name = data.get("isp") or data.get("org") or data.get("as") or ""
                        _IP_ISP_CACHE[ip] = (name, now)
                        return name
    except Exception:
        return ""
    return ""


ISP_OVERRIDE = os.environ.get("ISP_OVERRIDE", "").strip()
_SERVER_ISP_CACHE: dict = {"isp": "", "ip": "", "ts": 0.0}
_SERVER_ISP_CACHE_BY_IP: dict[str, tuple[str, float]] = {}

PUBLIC_IP_URLS = (
    "https://api.ipify.org",
    "https://ifconfig.me/ip",
    "https://icanhazip.com",
)


async def _fetch_text(url: str, timeout: int = 6) -> str:
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=timeout) as resp:
                if resp.status == 200:
                    return (await resp.text()).strip()
    except Exception:
        return ""
    return ""


async def get_public_ip() -> str:
    """IP publik VPS ini (bukan hasil resolve domain — domain bisa di CF)."""
    for url in PUBLIC_IP_URLS:
        txt = await _fetch_text(url)
        if txt and re.match(r"^[0-9a-fA-F\.:]+$", txt):
            return txt
    return ""


async def _lookup_isp(ip: str) -> str:
    """ISP/org pemilik IP (ipinfo.io dulu, lalu ip-api.com)."""
    if not ip:
        return ""
    txt = await _fetch_text(f"https://ipinfo.io/{ip}/json")
    if txt:
        try:
            data = json.loads(txt)
            org = data.get("org") or data.get("isp") or ""
            if org:
                return org
        except Exception:
            pass
    txt = await _fetch_text(f"http://ip-api.com/json/{ip}?fields=status,isp,org,as")
    if txt:
        try:
            data = json.loads(txt)
            if data.get("status") == "success":
                return data.get("isp") or data.get("org") or data.get("as") or ""
        except Exception:
            pass
    return ""


async def get_server_isp(ip: str | None = None) -> str:
    """ISP/provider VPS (cache 24 jam). ip=None -> IP bot ini; ip diisi -> ISP VPS node tsb."""
    key = (ip or "").strip()
    if key in ("127.0.0.1", "localhost", "::1"):
        key = ""
    if not key:
        if ISP_OVERRIDE:
            return ISP_OVERRIDE
        now = time.time()
        if _SERVER_ISP_CACHE["isp"] and now - _SERVER_ISP_CACHE["ts"] < 24 * 3600:
            return _SERVER_ISP_CACHE["isp"]
        ip = await get_public_ip()
        isp = await _lookup_isp(ip)
        if isp:
            _SERVER_ISP_CACHE.update({"isp": isp, "ip": ip, "ts": now})
            return isp
        return _SERVER_ISP_CACHE["isp"] or ""
    now = time.time()
    hit = _SERVER_ISP_CACHE_BY_IP.get(key)
    if hit and now - hit[1] < 24 * 3600:
        return hit[0]
    isp = await _lookup_isp(key)
    if isp:
        _SERVER_ISP_CACHE_BY_IP[key] = (isp, now)
    return isp or ""


def get_short_isp(isp: str) -> str:
    cleaned = re.sub(r"\b(PT\.?|CV\.?|Inc\.?|LLC|Ltd\.?|Pte\.?|tbk\.?|Indonesia|Nusantara|Corporation|Corp\.?)\b", "", isp, flags=re.IGNORECASE).strip(" ,.-")
    parts = [p for p in cleaned.split() if p]
    return " ".join(parts[:2]) if parts else (isp.strip() or "CLOUD")

def parse_duration(dur_str: str) -> datetime.timedelta | None:
    if not dur_str:
        return None
    s = dur_str.strip().lower()
    if s in ("0", "unlimited", "tanpa expired", "inf", "permanent"):
        return None
    m = re.match(r"^(\d+)\s*(m|min|mnt|menit|h|jam|hour|d|day|hari)?$", s)
    if not m:
        return None
    val = int(m.group(1))
    unit = m.group(2) or "d"
    if val <= 0:
        return None
    if unit in ("m", "min", "mnt", "menit"):
        return datetime.timedelta(minutes=val)
    if unit in ("h", "jam", "hour"):
        return datetime.timedelta(hours=val)
    return datetime.timedelta(days=val)

def calc_expiry(base_dt: datetime.datetime, td: datetime.timedelta | None):
    """Expired = base + durasi.

    Durasi hari dibulatkan ke 23:59:59 hari terakhir (kebiasaan "expired tanggal X"),
    durasi jam/menit tetap presisi. None = Unlimited.
    """
    if not td:
        return None
    end = base_dt + td
    if td.days and td.seconds == 0:
        end = end.replace(hour=23, minute=59, second=59, microsecond=0)
    return end


def format_expired_display(expired_at: str) -> str:
    if not expired_at or expired_at.lower() == "unlimited":
        return "Unlimited"
    return f"{expired_at.replace('WIB', '').strip()} WIB"

def system_user_exists(username: str) -> bool:
    try:
        pwd.getpwnam(username)
        return True
    except KeyError:
        return False

def create_os_ssh_user(username: str, password: str) -> bool:
    try:
        if not system_user_exists(username):
            subprocess.run(["useradd", "-M", "-s", "/bin/false", username], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        proc = subprocess.Popen(["chpasswd"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        proc.communicate(input=f"{username}:{password}\n".encode("utf-8"), timeout=10)
        subprocess.run(["usermod", "-U", "-e", "", username], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        # Dropbear menolak user tanpa home dir (Error changing directory → sesi
        # langsung drop → tidak pernah terdeteksi online). Shell tetap /bin/false
        # (tunneling saja, tak interaktif), tapi harus ada $HOME supaya sesi hidup.
        try:
            home = f"/home/{username}"
            subprocess.run(["mkdir", "-p", home], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
            subprocess.run(["chown", f"{username}:{username}", home], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
            subprocess.run(["chmod", "750", home], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
        except Exception:
            pass
        if proc.returncode != 0:
            logging.error("create_os_ssh_user: chpasswd returncode %s utk user %s", proc.returncode, username)
        return proc.returncode == 0
    except Exception as e:
        stderr = ""
        if hasattr(e, "stderr") and isinstance(getattr(e, "stderr"), bytes):
            stderr = e.stderr.decode("utf-8", "ignore")[:200]
        logging.error("create_os_ssh_user EXC utk %s: %s | stderr=%s", username, e, stderr)
        return False

def lock_os_ssh_user(username: str, lock: bool = True, password: str = ""):
    try:
        if lock:
            subprocess.run(["usermod", "-L", username], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
            subprocess.run(["pkill", "-9", "-u", username], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        else:
            subprocess.run(["usermod", "-U", username], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
            if password:
                proc = subprocess.Popen(["chpasswd"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                proc.communicate(input=f"{username}:{password}\n".encode("utf-8"), timeout=10)
    except Exception:
        pass

def delete_os_ssh_user(username: str):
    try:
        subprocess.run(["usermod", "-L", "-s", "/usr/sbin/nologin", username], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
        subprocess.run(["pkill", "-9", "-u", username], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
        subprocess.run(["userdel", "-r", "-f", username], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    except Exception:
        pass

def _ensure_local_ssh_keypair():
    if not os.path.exists(SSH_KEY_PRIV):
        os.makedirs("/root/.ssh", mode=0o700, exist_ok=True)
        subprocess.run(
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", SSH_KEY_PRIV, "-C", "tgbot-vpn-master"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10
        )

def _clear_plaintext_ssh_pass_db_sync(server_id: int):
    try:
        import sqlite3
        conn = sqlite3.connect(DB_PATH, timeout=10)
        conn.execute("UPDATE servers SET ssh_pass = '[SSH-KEY]' WHERE id = ? AND is_local = 0", (server_id,))
        conn.commit()
        conn.close()
    except Exception:
        pass

def _run_remote_ssh_detail_sync(srv: dict, remote_cmd: str, timeout_sec: int = 30) -> tuple[bool, str]:
    try:
        if srv.get("is_local", 1) == 1:
            res = subprocess.run(["bash", "-c", remote_cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout_sec)
            return res.returncode == 0, (res.stdout or res.stderr or "OK").strip()

        _ensure_local_ssh_keypair()
        ip_clean = str(srv.get("ip", "")).strip()
        port_clean = str(srv.get("ssh_port", 22)).strip()
        user_clean = str(srv.get("ssh_user", "root")).strip() or "root"
        raw_pass = str(srv.get("ssh_pass", "")).strip()

        # 1. Prioritaskan SSH Key (Ed25519) tanpa password
        if os.path.exists(SSH_KEY_PRIV):
            key_cmd = [
                "ssh", "-i", SSH_KEY_PRIV,
                "-o", "BatchMode=yes",
                "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=/dev/null",
                "-o", "LogLevel=ERROR",
                "-o", "ConnectTimeout=6",
                "-p", port_clean,
                f"{user_clean}@{ip_clean}",
                remote_cmd
            ]
            res_k = subprocess.run(key_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout_sec)
            if res_k.returncode == 0:
                if raw_pass and raw_pass != "[SSH-KEY]" and srv.get("id"):
                    _clear_plaintext_ssh_pass_db_sync(int(srv["id"]))
                return True, (res_k.stdout or "OK").strip()

        # 2. Fallback ke sshpass jika SSH Key belum terpasang di node, sekaligus pasang SSH Key otomatis
        if not raw_pass or raw_pass == "[SSH-KEY]":
            return False, "Koneksi SSH Key gagal dan password root tidak tersedia."

        env = os.environ.copy()
        env["SSHPASS"] = raw_pass
        pub_key_str = ""
        if os.path.exists(SSH_KEY_PUB):
            with open(SSH_KEY_PUB, "r", encoding="utf-8") as pf:
                pub_key_str = pf.read().strip()

        install_key_prefix = ""
        if pub_key_str:
            pub_q = shlex.quote(pub_key_str)
            install_key_prefix = (
                f"mkdir -p ~/.ssh && chmod 700 ~/.ssh && "
                f"(grep -qxF {pub_q} ~/.ssh/authorized_keys 2>/dev/null || echo {pub_q} >> ~/.ssh/authorized_keys) && "
                f"chmod 600 ~/.ssh/authorized_keys; "
            )

        cmd = [
            "sshpass", "-e", "ssh",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "LogLevel=ERROR",
            "-o", "PreferredAuthentications=password,keyboard-interactive",
            "-o", "PubkeyAuthentication=no",
            "-o", "ConnectTimeout=8",
            "-p", port_clean,
            f"{user_clean}@{ip_clean}",
            install_key_prefix + remote_cmd
        ]
        res = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout_sec)
        out = (res.stdout or "").strip()
        err = (res.stderr or "").strip()
        if res.returncode == 0 and pub_key_str and srv.get("id"):
            _clear_plaintext_ssh_pass_db_sync(int(srv["id"]))
        return res.returncode == 0, (out if res.returncode == 0 else (err or out or f"Exit code {res.returncode}"))
    except Exception as e:
        return False, str(e)

def _run_remote_ssh_sync(srv: dict, remote_cmd: str) -> bool:
    ok, _ = _run_remote_ssh_detail_sync(srv, remote_cmd, timeout_sec=30)
    return ok

def update_ssh_banner(banner_html: str) -> bool:
    try:
        lines = [line.strip() for line in banner_html.splitlines() if line.strip()]
        formatted = [ln if ln.endswith("<br>") else ln + "<br>" for ln in lines]
        final_html = "\n".join(formatted) if formatted else banner_html
        with open("/etc/issue.net", "w", encoding="utf-8") as f:
            f.write(final_html + "\n")
        subprocess.run(["systemctl", "reload", "ssh"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        subprocess.run(["systemctl", "restart", "dropbear"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        return True
    except Exception:
        return False

async def sync_banner_to_server(srv: dict) -> tuple[bool, str]:
    if not os.path.exists("/etc/issue.net"):
        return False, "File /etc/issue.net belum ada di VPS Utama."
    if srv.get("is_local", 1) == 1:
        return True, "Lokal OK"
    with open("/etc/issue.net", "rb") as f:
        b64_banner = base64.b64encode(f.read()).decode("ascii")
    remote_cmd = (
        f"echo '{b64_banner}' | base64 -d > /etc/issue.net && "
        "chmod 644 /etc/issue.net && "
        "sed -i '/^#*Banner /d' /etc/ssh/sshd_config && "
        "echo 'Banner /etc/issue.net' >> /etc/ssh/sshd_config && "
        "(systemctl reload ssh 2>/dev/null || systemctl restart ssh 2>/dev/null || systemctl restart sshd 2>/dev/null || true) && "
        "(systemctl restart dropbear 2>/dev/null || true) && "
        "echo 'Banner OK'"
    )
    return await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, remote_cmd, 25)

async def sync_banner_all_servers() -> list[tuple[str, bool, str]]:
    servers = await get_servers_with_usage(only_active=False)
    results = []
    for srv in servers:
        if srv.get("is_local", 1) == 0:
            ok, msg = await sync_banner_to_server(srv)
            results.append((srv["name"], ok, msg))
    return results

async def set_server_speed_limit(server_id: int, mbps: int) -> tuple[bool, str]:
    srv = await get_server_by_id(server_id)
    if not srv:
        return False, "Server tidak ditemukan."
    if srv.get("is_local", 1) == 1:
        res = await asyncio.to_thread(
            subprocess.run,
            ["/usr/bin/python3", "/usr/local/bin/vpn-bw-manager.py", "server_speed", str(mbps)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15
        )
        return res.returncode == 0, (res.stdout or res.stderr or "OK").strip()

    with open("/usr/local/bin/vpn-bw-manager.py", "rb") as f:
        b64_mgr = base64.b64encode(f.read()).decode("ascii")
    remote_cmd = (
        f"echo '{b64_mgr}' | base64 -d > /usr/local/bin/vpn-bw-manager.py && "
        "chmod +x /usr/local/bin/vpn-bw-manager.py && "
        f"python3 /usr/local/bin/vpn-bw-manager.py server_speed {int(mbps)}"
    )
    return await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, remote_cmd, 25)

async def sync_ssh_bw_rules_on_server(server_id: int):
    srv = await get_server_by_id(server_id)
    if not srv:
        return
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        async with db.execute(
            "SELECT username, COALESCE(speed_mbps, 0), acc_type FROM accounts WHERE COALESCE(server_id, 1) = ? AND is_locked = 0",
            (server_id,)
        ) as cur:
            rows = await cur.fetchall()
    users_list = [{"u": r[0], "mbps": r[1], "type": ("ssh" if r[2] == "ssh" else "xray")} for r in rows]
    b64_payload = base64.b64encode(json.dumps(users_list).encode("utf-8")).decode("ascii")

    if srv.get("is_local", 1) == 1:
        await asyncio.to_thread(
            subprocess.run,
            ["/usr/bin/python3", "/usr/local/bin/vpn-bw-manager.py", "sync_bw_b64", b64_payload],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15
        )
    else:
        with open("/usr/local/bin/vpn-bw-manager.py", "rb") as f:
            b64_mgr = base64.b64encode(f.read()).decode("ascii")
        remote_cmd = (
            f"echo '{b64_mgr}' | base64 -d > /usr/local/bin/vpn-bw-manager.py && "
            "chmod +x /usr/local/bin/vpn-bw-manager.py && "
            f"python3 /usr/local/bin/vpn-bw-manager.py sync_bw_b64 {b64_payload}"
        )
        await asyncio.to_thread(_run_remote_ssh_sync, srv, remote_cmd)



async def inspect_remote_node(server_id: int) -> tuple[bool, dict]:
    srv = await get_server_by_id(server_id)
    if not srv:
        return False, {"error": "Server tidak ditemukan di database."}
    check_script = (
        "XRAY_ACT=$(systemctl is-active xray 2>/dev/null || echo inactive); "
        "XRAY_BIN=$([ -f /usr/local/bin/xray ] || [ -f /usr/bin/xray ] && echo yes || echo no); "
        "DROP_ACT=$(systemctl is-active dropbear 2>/dev/null || echo inactive); "
        "DROP_BIN=$(command -v dropbear >/dev/null 2>&1 || [ -f /usr/sbin/dropbear ] && echo yes || echo no); "
        "HAP_ACT=$(systemctl is-active haproxy 2>/dev/null || echo inactive); "
        "HAP_BIN=$(command -v haproxy >/dev/null 2>&1 || [ -f /usr/sbin/haproxy ] && echo yes || echo no); "
        "NGX_ACT=$(systemctl is-active nginx 2>/dev/null || echo inactive); "
        "SSL_OK=$([ -s /etc/xray/certs/fullchain.pem ] || [ -s /etc/xray/xray.crt ] && echo yes || echo no); "
        "echo \"XRAY=${XRAY_BIN}:${XRAY_ACT}|DROPBEAR=${DROP_BIN}:${DROP_ACT}|HAPROXY=${HAP_BIN}:${HAP_ACT}|NGINX=${NGX_ACT}|SSL=${SSL_OK}\""
    )
    ok, raw = await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, check_script, 20)
    if not ok:
        return False, {"error": raw}
    info = {}
    for item in raw.splitlines()[-1].split("|"):
        if "=" in item:
            k, v = item.split("=", 1)
            info[k.strip()] = v.strip()
    return True, info

async def use_existing_remote_node(server_id: int) -> tuple[bool, str]:
    srv = await get_server_by_id(server_id)
    if not srv:
        return False, "Server tidak ditemukan."
    if srv.get("is_local", 1) == 1:
        await sync_xray_clients()
        return True, "Server Utama (Lokal) disinkronkan."
    prep_cmd = (
        "timedatectl set-timezone Asia/Jakarta 2>/dev/null || ln -sf /usr/share/zoneinfo/Asia/Jakarta /etc/localtime; "
        "systemctl stop tgbot-vpn 2>/dev/null || true; "
        "systemctl disable tgbot-vpn 2>/dev/null || true; "
        "rm -f /etc/cron.d/vpn-auto-expired /usr/local/bin/check-vpn-expired.py; "
        "grep -qxF '/bin/false' /etc/shells || echo '/bin/false' >> /etc/shells; "
        "grep -qxF '/usr/sbin/nologin' /etc/shells || echo '/usr/sbin/nologin' >> /etc/shells; "
        "echo 'Mode Existing Aktif (SSH Key Ed25519 Terpasang)'"
    )
    ok, msg = await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, prep_cmd, 25)
    if ok:
        await sync_xray_by_server(server_id)
        await sync_banner_to_server(srv)
    return ok, msg

async def install_remote_node_stack(server_id: int) -> tuple[bool, str]:
    srv = await get_server_by_id(server_id)
    if not srv:
        return False, "Server tidak ditemukan."
    tpl_path = next(
        (p for p in ("/usr/local/bin/node-agent-setup.sh", "/root/node-agent-setup.sh") if os.path.exists(p)),
        None,
    )
    if not tpl_path:
        return False, "Template node-agent-setup.sh tidak ditemukan (dicari di /usr/local/bin dan /root)."
    with open(tpl_path, "rb") as f:
        b64_script = base64.b64encode(f.read()).decode("ascii")
    dom_q = shlex.quote(srv.get("domain", "localhost"))
    remote_cmd = (
        f"echo '{b64_script}' | base64 -d > /root/node-agent-setup.sh && "
        f"chmod +x /root/node-agent-setup.sh && "
        f"bash /root/node-agent-setup.sh {dom_q}"
    )
    ok, msg = await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, remote_cmd, 600)
    if ok:
        await sync_xray_by_server(server_id)
        await sync_banner_to_server(srv)
    return ok, msg


# === SlowDNS di VPS tambahan (node) ===
# Satu sumber kebenaran: script instalasi yang sama untuk semua node, mirror
# konfigurasi VPS utama (slowdns-server multi-record, bind :53 -> dropbear :90).
def _sd_pub_ok(v: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-fA-F]{64}", (v or "").strip()))


def _sd_node_ns(domain: str) -> str:
    d = (domain or "").strip().lower().rstrip(".")
    return d if d.startswith("ns-") else f"ns-{d}"


def _slowdns_node_install_script(domain: str) -> str:
    ns = _sd_node_ns(domain)
    unit = (
        "[Unit]\n"
        "Description=SlowDNS Multi-Record (DNS :53 langsung -> Dropbear :90)\n"
        "After=network.target\n\n"
        "[Service]\nType=simple\n"
        "ExecStart=/usr/local/bin/slowdns-server -udp __IP__:53 "
        "-privkey-file /etc/slowdns/server.key -mtu 1232 -record-type auto "
        f"{ns} 127.0.0.1:{SLOWDNS_UPSTREAM_PORT}\n"
        "Restart=on-failure\nRestartSec=3\n\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )
    unit_b64 = base64.b64encode(unit.encode()).decode("ascii")
    db90 = (
        "[Unit]\nDescription=Dropbear SSH :90 (upstream SlowDNS)\nAfter=network.target\n\n"
        "[Service]\nExecStart=/usr/sbin/dropbear -EF -p 90 -b /etc/issue.net -W 65536\n"
        "Restart=always\nRestartSec=2\n\n[Install]\nWantedBy=multi-user.target\n"
    )
    db90_b64 = base64.b64encode(db90.encode()).decode("ascii")
    return (
        "set -e\n"
        "mkdir -p /etc/slowdns\n"
        "A=amd64; if [ \"$(uname -m)\" = \"aarch64\" ]; then A=arm64; fi\n"
        "BIN=/usr/local/bin/slowdns-server\n"
        "__MD5V__\n"
        "if [ ! -f $BIN ] || [ \"$(md5sum $BIN | cut -d' ' -f1)\" != \"$MD5\" ]; then\n"
        "  wget -qO $BIN.new \"https://raw.githubusercontent.com/sunekugg/tunelv2/main/bin/slowdns-server-linux-$A\" || true\n"
        "  if [ \"$(md5sum $BIN.new 2>/dev/null | cut -d' ' -f1)\" = \"$MD5\" ]; then mv -f $BIN.new $BIN; else rm -f $BIN.new; echo \"ERR=unduh binary slowdns-server gagal\"; exit 3; fi\n"
        "fi\n"
        "chmod +x $BIN\n"
        "[ -s /etc/slowdns/server.pub ] || $BIN -gen-key -privkey-file /etc/slowdns/server.key -pubkey-file /etc/slowdns/server.pub\n"
        "chmod 600 /etc/slowdns/server.key 2>/dev/null || true\n"
        "IP=$(ip -4 addr show $(ip route get 1.1.1.1 2>/dev/null | awk '{print $5; exit}') 2>/dev/null | awk '/inet /{print $2}' | cut -d/ -f1 | head -1)\n"
        "[ -n \"$IP\" ] || IP=$(hostname -I | awk '{print $1}')\n"
        "LISTEN=$IP\n"
        "case \"$IP\" in 10.*|192.168.*|172.1[6-9].*|172.2[0-9].*|172.3[0-1].*) LISTEN=0.0.0.0;; esac\n"
        "echo __UNITB64__ | base64 -d | sed \"s/__IP__/$LISTEN/\" > /etc/systemd/system/slowdns.service\n"
        "if [ \"$LISTEN\" = \"0.0.0.0\" ] || ss -ulnp 2>/dev/null | awk '$5 ~ /:53$/ && $5 !~ /^127\\.0\\.0\\.53/{print $5}' | grep -q .; then\n"
        "  systemctl stop systemd-resolved 2>/dev/null || true\n"
        "  systemctl disable systemd-resolved 2>/dev/null || true\n"
        "  rm -f /etc/resolv.conf; printf 'nameserver 1.1.1.1\\nnameserver 8.8.8.8\\n' > /etc/resolv.conf\n"
        "fi\n"
        "iptables -C INPUT -p udp --dport 53 -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p udp --dport 53 -j ACCEPT\n"
        "IFACE=$(ip route get 8.8.8.8 2>/dev/null | awk '{print $5; exit}')\n"
        "[ -n \"$IFACE\" ] && { iptables -t nat -C PREROUTING -i \"$IFACE\" -p udp --dport 53 -j ACCEPT 2>/dev/null || iptables -t nat -I PREROUTING 1 -i \"$IFACE\" -p udp --dport 53 -j ACCEPT; } || true\n"
        "if ! ss -lnt 2>/dev/null | grep -q ':90 ' && [ -x /usr/sbin/dropbear ]; then\n"
        f"  echo {db90_b64} | base64 -d > /etc/systemd/system/dropbear90.service\n"
        "  systemctl daemon-reload\n"
        "  systemctl enable --now dropbear90 >/dev/null 2>&1 || true\n"
        "  systemctl restart dropbear90\n"
        "  sleep 1\n"
        "fi\n"
        "systemctl daemon-reload\n"
        "systemctl enable slowdns >/dev/null 2>&1 || true\n"
        "systemctl restart slowdns\n"
        "sleep 1\n"
        "echo \"SLOWDNS=$(systemctl is-active slowdns)\"\n"
        "echo \"DROPBEAR90=$(ss -lnt 2>/dev/null | grep -c ':90 ')\"\n"
        "echo \"IP=$IP\"\n"
        "echo \"LISTEN=$LISTEN\"\n"
        f"echo \"NS={ns}\"\n"
        "echo \"PUB=$(cat /etc/slowdns/server.pub 2>/dev/null)\"\n"
    ).replace("__MD5V__", f"MD5={_SLOWDNS_MULTI_MD5}").replace("__UNITB64__", unit_b64)


async def _save_server_sd_pub(server_id: int, pub: str) -> None:
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15) as db:
            await db.execute("UPDATE servers SET sd_pub = ? WHERE id = ?", (pub, int(server_id)))
            await db.commit()
    except Exception:
        pass


async def get_server_slowdns_pub(srv: dict | None) -> str:
    """Pubkey SlowDNS milik server tujuan (lokal baca file, node via DB/SSH)."""
    if not srv:
        return get_slowdns_pubkey()
    if int(srv.get("is_local", 0) or 0) == 1 or str(srv.get("ip", "")) in ("127.0.0.1", "::1"):
        return get_slowdns_pubkey()
    pub = (srv.get("sd_pub") or "").strip()
    if _sd_pub_ok(pub):
        return pub
    ok, raw = await asyncio.to_thread(
        _run_remote_ssh_detail_sync, srv, "cat /etc/slowdns/server.pub 2>/dev/null", 20
    )
    if ok:
        for ln in raw.splitlines():
            cand = ln.strip()
            if _sd_pub_ok(cand):
                await _save_server_sd_pub(int(srv["id"]), cand)
                return cand
    return "-"


SLOWDNS_LINK_KINDS = {
    # kind: (prefix kolom DB, prefix NS default)
    "vless": ("sd_vless", "nsx-"),
    "ssh": ("sd_ssh", "ns-"),
}


def slowdns_link_fields(srv: dict | None, kind: str) -> dict:
    """Host/NS/key link SlowDNS untuk satu tipe link (vless/ssh). Kosong = turunan server."""
    prefix, ns_prefix = SLOWDNS_LINK_KINDS[kind]
    srv = srv or {}
    dom = (srv.get("domain") or "").strip().lower().lstrip(".")
    host = (srv.get(f"{prefix}_host") or "").strip().lower() or dom
    ns = (srv.get(f"{prefix}_ns") or "").strip().lower() or (f"{ns_prefix}{host}" if host else "")
    key = (srv.get(f"{prefix}_key") or "").strip().lower() or (srv.get("sd_pub") or "").strip().lower()
    return {
        "on": int(srv.get(f"{prefix}_on") or 0) == 1,
        "host": host,
        "ns": ns,
        "key": key,
    }


def vless_slowdns_fields(srv: dict | None) -> dict:
    return slowdns_link_fields(srv, "vless")


def ssh_slowdns_fields(srv: dict | None) -> dict:
    return slowdns_link_fields(srv, "ssh")


def vless_slowdns_link(uuid_val: str, remark: str, srv: dict | None) -> str:
    """Link VLESS tambahan lewat SlowDNS (1FTunnel) milik node akun. '' bila OFF/tidak lengkap."""
    f = vless_slowdns_fields(srv)
    if not f["on"] or not (uuid_val and f["host"] and f["ns"] and f["key"]):
        return ""
    return (
        f"vless://{uuid_val}@{f['host']}:80?type=ws&path=%2Fvless&security=none"
        f"&host={f['host']}&encryption=none&slowdns={f['ns']}&slowdnskey={f['key']}"
        f"#{remark}-slowdns"
    )


def ssh_slowdns_link(user: str, password: str, srv: dict | None) -> str:
    """Link SSH tambahan lewat SlowDNS (1FTunnel) milik node akun. '' bila OFF/tidak lengkap."""
    f = ssh_slowdns_fields(srv)
    if not f["on"] or not (user and password and f["host"] and f["ns"] and f["key"]):
        return ""
    return (
        f"ssh://{user}:{password}@{f['host']}:22"
        f"?slowdns={f['ns']}&slowdnskey={f['key']}#{user}"
    )


async def save_server_slowdns(server_id: int, kind: str, **fields) -> None:
    """Update kolom sd_<kind>_* server. field yang diizinkan: on, host, ns, key."""
    prefix = SLOWDNS_LINK_KINDS[kind][0]
    allowed = {"on": f"{prefix}_on", "host": f"{prefix}_host", "ns": f"{prefix}_ns", "key": f"{prefix}_key"}
    sets, vals = [], []
    for k, v in fields.items():
        col = allowed.get(k)
        if not col:
            continue
        sets.append(f"{col} = ?")
        vals.append(int(v) if k == "on" else str(v))
    if not sets:
        return
    vals.append(int(server_id))
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await db.execute(f"UPDATE servers SET {', '.join(sets)} WHERE id = ?", vals)
        await db.commit()


async def save_server_vless_sd(server_id: int, **fields) -> None:
    await save_server_slowdns(server_id, "vless", **fields)


async def get_node_udp_status(srv: dict) -> dict:
    """Status SlowDNS/UDP-Custom/UDPGW live di satu node (satu kali SSH)."""
    script = (
        "A=$(systemctl is-active slowdns 2>/dev/null || true); echo SD=${A:-inactive}; "
        "A=$(systemctl is-active udp-custom 2>/dev/null || true); echo UDPC=${A:-inactive}; "
        "A=$(systemctl is-active udpgw 2>/dev/null || true); echo UDPGW=${A:-inactive}; "
        "echo PROC=$(pgrep -c -x slowdns-server 2>/dev/null || echo 0); "
        "echo PUB=$(cat /etc/slowdns/server.pub 2>/dev/null)"
    )
    ok, raw = await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, script, 15)
    out = {"ok": ok}
    for ln in raw.splitlines():
        m = re.match(r"^(SD|UDPC|UDPGW|PROC|PUB)=(.*)$", ln.strip())
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def _udp_node_install_script() -> str:
    """Script idempotent UDP-Custom (:36712) + UDPGW (:7300) untuk VPS node.

    Hanya dua layanan ini; SlowDNS sudah punya installer sendiri. Catch-all
    REDIRECT 1:65535 -> udp-custom WAJIB di bawah ACCEPT 53/7300.
    """
    conf_b64 = base64.b64encode(_UDP_CUSTOM_CONF.encode()).decode("ascii")
    uc_unit_b64 = base64.b64encode(_UDP_CUSTOM_UNIT.encode()).decode("ascii")
    gw_unit_b64 = base64.b64encode(_UDPGW_UNIT.encode()).decode("ascii")
    ipt = (
        "#!/bin/bash\n"
        'IFACE=$(ip route get 8.8.8.8 2>/dev/null | awk \'{print $5; exit}\')\n'
        '[ -z "$IFACE" ] && IFACE="eth0"\n'
        'for P in 53 7300; do\n'
        '  iptables -t nat -C PREROUTING -i "$IFACE" -p udp --dport $P -j ACCEPT 2>/dev/null || '
        'iptables -t nat -I PREROUTING 1 -i "$IFACE" -p udp --dport $P -j ACCEPT\n'
        'done\n'
        'iptables -t nat -C PREROUTING -i "$IFACE" -p udp --dport 1:65535 -j REDIRECT --to-ports 36712 2>/dev/null || '
        'iptables -t nat -A PREROUTING -i "$IFACE" -p udp --dport 1:65535 -j REDIRECT --to-ports 36712\n'
        'for P in 53 36712 7300; do\n'
        '  iptables -C INPUT -p udp --dport $P -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p udp --dport $P -j ACCEPT\n'
        'done\n'
        'mkdir -p /etc/iptables\n'
        'iptables-save > /etc/iptables/rules.v4 2>/dev/null || true\n'
    )
    ipt_b64 = base64.b64encode(ipt.encode()).decode("ascii")
    ipt_unit = (
        "[Unit]\nDescription=Restore iptables NAT rules\nAfter=network.target\n\n"
        "[Service]\nType=oneshot\nRemainAfterExit=yes\n"
        "ExecStart=/etc/iptables/apply-udp.sh\n\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )
    ipt_unit_b64 = base64.b64encode(ipt_unit.encode()).decode("ascii")
    return (
        "set -e\n"
        "mkdir -p /etc/udp /etc/iptables\n"
        "A=amd64; if [ \"$(uname -m)\" = \"aarch64\" ]; then A=arm64; fi\n"
        "is_elf(){ [ -s \"$1\" ] && head -c4 \"$1\" | grep -q ELF; }\n"
        "get(){ wget -qO /tmp/$2 \"$1\" 2>/dev/null || true; is_elf /tmp/$2 && install -m755 /tmp/$2 /usr/local/bin/$2; }\n"
        "is_elf /usr/local/bin/udpgw || {\n"
        "  get \"https://raw.githubusercontent.com/sunekugg/tunelv2/main/bin/udpgw-linux-$A\" udpgw\n"
        "  is_elf /usr/local/bin/udpgw || get \"https://raw.githubusercontent.com/Midas-XYZ/tunnel/main/udpgw\" udpgw\n"
        "}\n"
        "is_elf /usr/local/bin/udp-custom || {\n"
        "  if [ \"$A\" = \"arm64\" ]; then\n"
        "    get \"https://raw.githubusercontent.com/fisabiliyusri/Mantap/main/udp-custom/udp-custom-linux-arm\" udp-custom\n"
        "  else\n"
        "    get \"https://raw.githubusercontent.com/http-custom/udp-custom/main/bin/udp-custom-linux-amd64\" udp-custom\n"
        "    is_elf /usr/local/bin/udp-custom || get \"https://ghfast.top/https://raw.githubusercontent.com/http-custom/udp-custom/main/bin/udp-custom-linux-amd64\" udp-custom\n"
        "  fi\n"
        "}\n"
        "is_elf /usr/local/bin/udpgw || { echo \"ERR=unduh udpgw gagal\"; exit 4; }\n"
        "is_elf /usr/local/bin/udp-custom || { echo \"ERR=unduh udp-custom gagal\"; exit 5; }\n"
        f"echo {conf_b64} | base64 -d > /etc/udp/config.json\n"
        f"echo {uc_unit_b64} | base64 -d > /etc/systemd/system/udp-custom.service\n"
        f"echo {gw_unit_b64} | base64 -d > /etc/systemd/system/udpgw.service\n"
        f"echo {ipt_unit_b64} | base64 -d > /etc/systemd/system/iptables-restore.service\n"
        f"echo {ipt_b64} | base64 -d > /etc/iptables/apply-udp.sh\n"
        "chmod +x /etc/iptables/apply-udp.sh\n"
        "systemctl daemon-reload\n"
        "systemctl enable udp-custom udpgw iptables-restore >/dev/null 2>&1 || true\n"
        "/etc/iptables/apply-udp.sh\n"
        "systemctl restart udp-custom udpgw\n"
        "sleep 1\n"
        "A=$(systemctl is-active udp-custom 2>/dev/null || true); echo \"UDPC=${A:-inactive}\"\n"
        "A=$(systemctl is-active udpgw 2>/dev/null || true); echo \"UDPGW=${A:-inactive}\"\n"
    )


async def install_udp_stack_on_server(server_id: int) -> tuple[bool, str]:
    """Pasang/aktifkan UDP-Custom + UDPGW di VPS node (idempotent)."""
    srv = await get_server_by_id(server_id)
    if not srv:
        return False, "Server tidak ditemukan."
    if int(srv.get("is_local", 0) or 0) == 1:
        return False, "Server Utama sudah punya stack UDP lokal."
    ok, raw = await asyncio.to_thread(
        _run_remote_ssh_detail_sync, srv, _udp_node_install_script(), 300
    )
    vals: dict[str, str] = {}
    for ln in raw.splitlines():
        m = re.match(r"^([A-Z0-9_]+)=(.*)$", ln.strip())
        if m:
            vals[m.group(1)] = m.group(2).strip()
    if ok and vals.get("UDPC") == "active" and vals.get("UDPGW") == "active":
        return True, (
            f"UDP stack aktif di #{server_id} ({srv['name']})\n"
            f"• udp-custom: {vals.get('UDPC')} (UDP 1-65535 -> 36712)\n"
            f"• udpgw: {vals.get('UDPGW')} (UDP 7300)"
        )
    err = next((ln for ln in reversed(raw.splitlines()) if ln.strip()), "tanpa output")
    return False, f"Gagal install UDP di #{server_id}: {err[:300]}"


async def _node_port53_holder(srv: dict) -> str:
    """Nama proses lain yang memegang UDP :53 publik (bukan slowdns-server kita)."""
    script = ("ss -ulnp 2>/dev/null | grep ':53 ' | grep -v '127\\.' | grep -o 'pid=[0-9]*' "
              "| cut -d= -f2 | while read P; do ps -o comm= -p $P 2>/dev/null; done "
              "| grep -v '^slowdns-server$' | head -1")
    ok, raw = await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, script, 15)
    if not ok or not raw.strip():
        return ""
    line = raw.strip().splitlines()[-1].strip()
    return "" if line in ("OK", "slowdns-server") else line


async def install_slowdns_on_server(server_id: int) -> tuple[bool, str]:
    """Install/aktifkan SlowDNS di VPS node (idempotent), simpan pubkey ke DB."""
    srv = await get_server_by_id(server_id)
    if not srv:
        return False, "Server tidak ditemukan."
    if int(srv.get("is_local", 0) or 0) == 1:
        return False, "Server Utama sudah memakai SlowDNS lokal."
    dom = (srv.get("domain") or "").strip()
    if not dom:
        return False, "Domain server kosong — isi dulu di Ganti Domain."
    holder = await _node_port53_holder(srv)
    if holder:
        return False, (f"UDP :53 di node #{server_id} dipakai proses lain ({holder}). "
                       "Tidak ada unit yang dimatikan otomatis — bebaskan port dulu bila ingin SlowDNS bot dipakai.")
    ok, raw = await asyncio.to_thread(
        _run_remote_ssh_detail_sync, srv, _slowdns_node_install_script(dom), 240
    )
    vals: dict[str, str] = {}
    for ln in raw.splitlines():
        m = re.match(r"^([A-Z0-9_]+)=(.*)$", ln.strip())
        if m:
            vals[m.group(1)] = m.group(2).strip()
    pub = vals.get("PUB", "")
    if ok and _sd_pub_ok(pub):
        await _save_server_sd_pub(server_id, pub)
        return True, (
            f"SlowDNS aktif di #{server_id} ({srv['name']})\n"
            f"• NS: {vals.get('NS', _sd_node_ns(dom))}\n"
            f"• IP bind: {vals.get('IP', '-')} (listen {vals.get('LISTEN', '-')}:53)\n"
            f"• slowdns: {vals.get('SLOWDNS', '-')} | dropbear:90 proc={vals.get('DROPBEAR90', '?')}\n"
            f"• PUB: {pub}"
        )
    err = next((ln for ln in reversed(raw.splitlines()) if ln.strip()), "tanpa output")
    return False, f"Gagal install SlowDNS di #{server_id}: {err[:300]}"


async def migrate_account(acc_id: int, new_sid: int) -> tuple[bool, str]:
    """Pindahkan satu akun ke server lain (logika sama dengan fitur Pindah Server user)."""
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        async with db.execute(
            "SELECT acc_type, username, password_or_uuid, is_locked, COALESCE(server_id,1) "
            "FROM accounts WHERE id = ?", (acc_id,)
        ) as cur:
            row = await cur.fetchone()
    if not row:
        return False, "akun tidak ditemukan"
    acc_type, uname, secret, is_locked, old_sid = row
    if int(old_sid) == int(new_sid):
        return True, "sudah di server itu"

    if acc_type == "zivpn":
        ok_add, add_msg = await add_zivpn_on_server(new_sid, secret)
        if not ok_add:
            return False, f"gagal add zivpn: {add_msg}"
        await remove_zivpn_on_server(old_sid, secret)
    elif acc_type == "ssh":
        if not await create_ssh_on_server(new_sid, uname, secret):
            return False, "gagal buat user SSH di tujuan"
        if int(is_locked or 0) == 1:
            await lock_ssh_on_server(new_sid, uname, lock=True)
        await delete_ssh_on_server(old_sid, uname)

    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await db.execute("UPDATE accounts SET server_id = ? WHERE id = ?", (int(new_sid), acc_id))
        await db.commit()

    if acc_type in ("vless", "vmess", "trojan"):
        await sync_xray_by_server(old_sid)
        await sync_xray_by_server(new_sid)
    elif acc_type == "ssh":
        await sync_ssh_bw_rules_on_server(old_sid)
        await sync_ssh_bw_rules_on_server(new_sid)
    return True, "ok"


async def migrate_server_accounts(old_sid: int, new_sid: int) -> tuple[list[str], list[str]]:
    """Pindahkan SEMUA akun server lama ke server baru sebelum server dihapus.

    Return (moved_usernames, failed_usernames). Akun yang gagal dipindah tetap
    terikat ke server lama (yang akan dihapus) — dilaporkan ke admin.
    """
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        async with db.execute(
            "SELECT id, username FROM accounts WHERE COALESCE(server_id,1) = ?", (int(old_sid),)
        ) as cur:
            rows = await cur.fetchall()
    moved, failed = [], []
    for acc_id, uname in rows:
        ok, why = await migrate_account(acc_id, new_sid)
        (moved if ok else failed).append(uname)
        if not ok:
            print(f"[MIGRATE SRV ERROR] {uname}: {why}")
    return moved, failed


async def create_ssh_on_server(server_id: int, username: str, password: str) -> bool:
    srv = await get_server_by_id(server_id)
    if not srv or srv.get("is_local", 1) == 1:
        ok = await asyncio.to_thread(create_os_ssh_user, username, password)
        await sync_ssh_bw_rules_on_server(1)
        if ok:
            # Akun SSH juga dipakai sebagai login UDP ZiVPN (username = password).
            await zivpn_sync_ssh_user(1, username, add=True)
        return ok
    u_q = shlex.quote(username)
    p_q = shlex.quote(f"{username}:{password}")
    cmd = (
        "systemctl stop tgbot-vpn 2>/dev/null || true; "
        "rm -f /etc/cron.d/vpn-auto-expired; "
        "grep -qxF '/bin/false' /etc/shells || echo '/bin/false' >> /etc/shells; "
        f"(id {u_q} >/dev/null 2>&1 || useradd -M -s /bin/false {u_q}) && "
        f"echo {p_q} | chpasswd && usermod -s /bin/false -U -e '' {u_q}"
    )
    ok = await asyncio.to_thread(_run_remote_ssh_sync, srv, cmd)
    await sync_ssh_bw_rules_on_server(server_id)
    if ok:
        await zivpn_sync_ssh_user(server_id, username, add=True)
    return ok

async def delete_ssh_on_server(server_id: int, username: str):
    srv = await get_server_by_id(server_id)
    if not srv or srv.get("is_local", 1) == 1:
        await asyncio.to_thread(delete_os_ssh_user, username)
        await zivpn_sync_ssh_user(1, username, add=False)
        return
    u_q = shlex.quote(username)
    await asyncio.to_thread(
        _run_remote_ssh_sync,
        srv,
        f"usermod -L -s /usr/sbin/nologin {u_q} 2>/dev/null || true; pkill -9 -u {u_q} 2>/dev/null || true; userdel -r -f {u_q} 2>/dev/null || true"
    )
    await zivpn_sync_ssh_user(server_id, username, add=False)

async def lock_ssh_on_server(server_id: int, username: str, lock: bool = True, password: str = ""):
    srv = await get_server_by_id(server_id)
    if not srv or srv.get("is_local", 1) == 1:
        await asyncio.to_thread(lock_os_ssh_user, username, lock, password)
        return
    u_q = shlex.quote(username)
    if lock:
        await asyncio.to_thread(_run_remote_ssh_sync, srv, f"usermod -L {u_q}; pkill -9 -u {u_q} || true")
    else:
        await asyncio.to_thread(_run_remote_ssh_sync, srv, f"usermod -U {u_q}")


def _zivpn_remote_py(action: str, password: str, restart: bool = True) -> str:
    """Bash cmd (python3 inline) utk tambah/hapus password ZiVPN di VPS mana pun.
    Dipakai lokal & remote supaya tak bergantung pada repo/vpn_engine di node tujuan.
    action: 'add' | 'remove'. Array auth.config tak pernah dikosongkan (min 1 'zivpn')."""
    p_b64 = base64.b64encode((password or "").encode("utf-8")).decode("ascii")
    if action == "add":
        mutate = "conf.append(pw) if pw not in conf else None"
    else:
        # tak pernah kosongkan array: sisakan minimal 1 default 'zivpn'
        mutate = 'conf=[x for x in conf if x!=pw]\nif not conf: conf=["zivpn"]'
    py = (
        "import json,base64,os,sys\n"
        f"pw=base64.b64decode('{p_b64}').decode('utf-8')\n"
        f"cf={ZIVPN_CONFIG!r}\n"
        "import re\n"
        "if not re.match(r'^[A-Za-z0-9._-]{3,64}$', pw): print('ERR:pass-format'); sys.exit(1)\n"
        "if not os.path.exists(cf): print('ERR:no-config'); sys.exit(1)\n"
        "cfg=json.load(open(cf))\n"
        "auth=cfg.setdefault('auth',{})\n"
        "conf=auth.get('config')\n"
        "if not isinstance(conf,list): conf=[]\n"
        f"{mutate}\n"
        "auth['config']=conf; cfg['auth']=auth\n"
        "tmp=cf+'.tmp'; json.dump(cfg,open(tmp,'w'),indent=2); os.replace(tmp,cf)\n"
        "print('OK')\n"
    )
    if restart:
        py += "os.system('systemctl restart zivpn >/dev/null 2>&1')\n"
    return "python3 -c " + shlex.quote(py)


async def _zivpn_local(action: str, password: str, restart: bool = True) -> tuple[bool, str]:
    """Ubah auth.config ZiVPN di node lokal (tanpa SSH ke diri sendiri)."""
    cmd = _zivpn_remote_py(action, password, restart)
    res = await asyncio.to_thread(
        subprocess.run, ["bash", "-c", cmd],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=25,
    )
    out = (res.stdout or "").strip()
    return res.returncode == 0 and "OK" in out, out or (res.stderr or "").strip()


async def zivpn_sync_ssh_user(server_id: int, username: str, add: bool = True,
                             restart: bool = True) -> tuple[bool, str]:
    """Sinkronkan akun SSH sebagai password ZiVPN (add/remove).

    Dipanggil otomatis saat SSH dibuat/dihapus: satu akun SSH = satu login UDP
    ZiVPN (username jadi password). Array auth.config tak pernah kosong.
    """
    srv = await get_server_by_id(server_id)
    if not srv or srv.get("is_local", 1) == 1:
        return await _zivpn_local("add" if add else "remove", username, restart)
    return (await add_zivpn_on_server(server_id, username)) if add \
        else (await remove_zivpn_on_server(server_id, username))


async def add_zivpn_on_server(server_id: int, password: str) -> tuple[bool, str]:
    """Tambah password ZiVPN di server (lokal / remote via SSH)."""
    srv = await get_server_by_id(server_id)
    if not srv:
        return False, "Server tidak ditemukan."
    if not srv.get("is_local", 1) == 1 and not os.path.exists(SSH_KEY_PRIV) \
            and not str(srv.get("ssh_pass", "")).strip():
        return False, "Kredensial SSH node remote belum tersedia."
    ok, msg = await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, _zivpn_remote_py("add", password), 25)
    return ok, (msg if ok else f"Gagal tambah ZiVPN di server: {msg}")


async def remove_zivpn_on_server(server_id: int, password: str) -> tuple[bool, str]:
    """Hapus password ZiVPN dari server (lokal / remote via SSH)."""
    srv = await get_server_by_id(server_id)
    if not srv:
        return True, "Server tidak ditemukan (dianggap sudah terhapus)."
    ok, msg = await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, _zivpn_remote_py("remove", password), 25)
    return ok, msg

def _write_local_xray_sync(trojan_clients: list, vless_clients: list, vmess_clients: list):
    try:
        payload_b64 = base64.b64encode(json.dumps({"trojan": trojan_clients, "vless": vless_clients, "vmess": vmess_clients}).encode("utf-8")).decode("ascii")
        subprocess.run(["/usr/bin/python3", "/usr/local/bin/xray-hot-sync.py", "--b64", payload_b64], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
    except Exception as e:
        print(f"[ERROR] Gagal hot-sync Xray lokal: {e}")

async def sync_xray_clients():
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        async with db.execute(
            "SELECT acc_type, username, password_or_uuid FROM accounts WHERE COALESCE(server_id, 1) = 1 AND acc_type IN ('trojan', 'vless', 'vmess') AND is_locked = 0"
        ) as cur:
            rows = await cur.fetchall()

    trojan_c = [{"password": r[2], "email": r[1]} for r in rows if r[0] == "trojan"]
    vless_c = [{"id": r[2], "email": r[1]} for r in rows if r[0] == "vless"]
    vmess_c = [{"id": r[2], "alterId": 0, "email": r[1]} for r in rows if r[0] == "vmess"]
    await asyncio.to_thread(_write_local_xray_sync, trojan_c, vless_c, vmess_c)
    await sync_ssh_bw_rules_on_server(1)

async def sync_xray_by_server(server_id: int | None = None):
    servers = [await get_server_by_id(server_id)] if server_id else await get_servers_with_usage(only_active=False)
    hot_script_b64 = ""
    if os.path.exists("/usr/local/bin/xray-hot-sync.py"):
        with open("/usr/local/bin/xray-hot-sync.py", "rb") as f:
            hot_script_b64 = base64.b64encode(f.read()).decode("ascii")

    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        for srv in servers:
            if not srv:
                continue
            sid = srv["id"]
            if srv.get("is_local", 1) == 1:
                await sync_xray_clients()
                continue
            async with db.execute(
                "SELECT acc_type, username, password_or_uuid FROM accounts WHERE COALESCE(server_id, 1) = ? AND acc_type IN ('trojan', 'vless', 'vmess') AND is_locked = 0",
                (sid,)
            ) as cur:
                rows = await cur.fetchall()

            trojan_c = [{"password": r[2], "email": r[1]} for r in rows if r[0] == "trojan"]
            vless_c = [{"id": r[2], "email": r[1]} for r in rows if r[0] == "vless"]
            vmess_c = [{"id": r[2], "alterId": 0, "email": r[1]} for r in rows if r[0] == "vmess"]
            payload_b64 = base64.b64encode(json.dumps({"trojan": trojan_c, "vless": vless_c, "vmess": vmess_c}).encode("utf-8")).decode("ascii")

            remote_cmd = (
                "systemctl stop tgbot-vpn 2>/dev/null || true; "
                "systemctl disable tgbot-vpn 2>/dev/null || true; "
                "rm -f /etc/cron.d/vpn-auto-expired /usr/local/bin/check-vpn-expired.py; "
                f"echo '{hot_script_b64}' | base64 -d > /usr/local/bin/xray-hot-sync.py && "
                "chmod +x /usr/local/bin/xray-hot-sync.py && "
                f"python3 /usr/local/bin/xray-hot-sync.py --b64 {payload_b64}"
            )
            await asyncio.to_thread(_run_remote_ssh_sync, srv, remote_cmd)
            await sync_ssh_bw_rules_on_server(sid)



def get_server_stats() -> dict:
    cpu = psutil.cpu_percent(interval=0.1)
    ram = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    net = psutil.net_io_counters()
    return {
        "cpu": f"{cpu:.1f}%",
        "ram": f"{ram.used // (1024**2)} MB / {ram.total // (1024**2)} MB ({ram.percent}%)",
        "disk": f"{disk.used // (1024**3)} GB / {disk.total // (1024**3)} GB ({disk.percent}%)",
        "tx": f"{net.bytes_sent / (1024**3):.2f} GB",
        "rx": f"{net.bytes_recv / (1024**3):.2f} GB"
    }

def check_service_status(srv: str) -> str:
    try:
        res = subprocess.run(["systemctl", "is-active", srv], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=5)
        return "🟢 Aktif" if res.stdout.strip() == "active" else "🔴 Mati"
    except Exception:
        return "🔴 Mati"

# === SLOWDNS (VayDNS) + UDP-CUSTOM + UDPGW (badvpn) ===
SLOWDNS_DIR = "/etc/slowdns"
SLOWDNS_PUB = "/etc/slowdns/server.pub"
SLOWDNS_KEY = "/etc/slowdns/server.key"
# -dnstt-compat memaksa record-type=jadi TXT di VayDNS >=0.2.7 dan wire format
# dnstt lama. Default: wire VayDNS (clientid 2) + record-type dari config.
SLOWDNS_RECORD_TYPES = (  # dipakai binary vaydns-server (nama record DNS)
    "txt", "null", "cname", "a", "aaaa", "mx", "ns", "srv", "caa")
SLOWDNS_COMPAT = os.getenv("SLOWDNS_COMPAT", "0").strip().lower() in ("1", "true", "yes")
SLOWDNS_CLIENTID_SIZE = os.getenv("SLOWDNS_CLIENTID_SIZE", "2").strip()
# direct (default): slowdns-server multi-record bind IP publik :53 -> dropbear :90
# (= konfigurasi VPS1 yang terbukti konek). mux = legacy vaydns :5300 + NAT.
SLOWDNS_MODE = (os.getenv("SLOWDNS_MODE", "direct") or "direct").strip().lower()
SLOWDNS_LISTEN_IP = (os.getenv("SLOWDNS_LISTEN_IP", "") or "").strip()
SLOWDNS_UPSTREAM_PORT = (os.getenv("SLOWDNS_UPSTREAM_PORT", "90") or "90").strip()

# --- binary SlowDNS server: DUA interface berbeda, keypair saling tukar ---
# vaydns-server : flag interface (-domain/-upstream/-record-type nama/-dnstt-compat)
# slowdns-server: multi-record, DOMAIN & UPSTREAMADDR POSISIONAL, mode auto/1-6.
#                 TIDAK punya -domain, -upstream, -clientid-size, -dnstt-compat, -v.
SLOWDNS_BIN_VAYDNS = "/usr/local/bin/vaydns-server"
SLOWDNS_BIN_MULTI = "/usr/local/bin/slowdns-server"
# md5 binary multi-record dari commit installer (tak ada .sha256 di sumbernya).
_SLOWDNS_MULTI_MD5 = "6e60e126dcb7b8cedb50c4350cfd8c35"
# mode wire binary multi-record; "auto" = binary pilih sendiri.
SLOWDNS_DNS_MODES = ("auto", "1", "2", "3", "4", "5", "6")


def normalize_dns_mode(value: str) -> str:
    """Mode wire binary multi-record. '2' sah; 'cname' bukan mode (itu milik vaydns)."""
    m = (value or "").strip().lower()
    if m not in SLOWDNS_DNS_MODES:
        raise ValueError(f"dns mode harus salah satu dari: {', '.join(SLOWDNS_DNS_MODES)}")
    return m


SLOWDNS_DNS_MODE = normalize_dns_mode(os.getenv("SLOWDNS_DNS_MODE", "auto"))


def detect_slowdns_binary() -> str:
    """Binary mana yang dipakai unit: 'slowdns' (multi-record) atau 'vaydns'.

    Kehadiran file TIDAK menentukan wire: multi-record tak punya -dnstt-compat,
    jadi server dnstt lama yang di-upgrade otomatis ke multi-record akan memutus
    semua klien existing. Pilihan berurutan:
      1. SLOWDNS_BINARY=slowdns|vaydns di config.env (eksplisit)
      2. SLOWDNS_COMPAT=1 -> wajib vaydns (compat hanya ada di vaydns)
      3. slowdns-server terpasang -> multi-record (build terbaru)
      4. vaydns-server
    """
    forced = (os.getenv("SLOWDNS_BINARY", "") or "").strip().lower()
    if forced in ("slowdns", "multi", "multi-record"):
        return "slowdns"
    if forced == "vaydns":
        return "vaydns"
    if SLOWDNS_COMPAT:
        return "vaydns"
    if os.path.exists(SLOWDNS_BIN_MULTI):
        return "slowdns"
    return "vaydns"


def normalize_record_type(value: str) -> str:
    rt = (value or "").strip().lower()
    if rt not in SLOWDNS_RECORD_TYPES:
        raise ValueError(f"record-type harus salah satu dari: {', '.join(SLOWDNS_RECORD_TYPES)}")
    return rt


SLOWDNS_RECORD_TYPE = normalize_record_type(os.getenv("SLOWDNS_RECORD_TYPE", "txt"))

SLOWDNS_PORT = 5300
UDPC_PORT = 36712
UDPGW_PORT = 7300

# === ZIVPN (UDP proxy :5667, redirect 6000:19999) ===
ZIVPN_BIN = "/usr/local/bin/zivpn"
ZIVPN_CONFIG = "/etc/zivpn/config.json"
ZIVPN_SERVICE = "zivpn"
ZIVPN_LISTEN_PORT = 5667
# Regex ZiVPN hanya menerima alfanumerik (tanda '-' DITOLAK oleh binary) —
# karena itu prefix akun di-join tanpa '-' (lihat handlers_user).
_ZIVPN_PASS_RE = re.compile(r"^[A-Za-z0-9]{3,64}$")

def _sh(cmd: str, timeout: int = 120) -> tuple[int, str]:
    try:
        r = subprocess.run(["bash", "-c", cmd], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip()
    except Exception as e:
        return 1, str(e)

def get_slowdns_pubkey() -> str:
    try:
        with open(SLOWDNS_PUB, encoding="utf-8") as f:
            return f.read().strip() or "-"
    except Exception:
        return "-"

def _x25519_pub(priv_hex: str) -> str:
    """Turunkan public key X25519 (32 byte, hex) dari private key hex 64 digit."""
    raw = bytes.fromhex(priv_hex.strip())
    if len(raw) != 32:
        raise ValueError("private key harus 32 byte (64 hex)")
    k = bytearray(raw)
    k[0] &= 248
    k[31] &= 127
    k[31] |= 64
    n = int.from_bytes(k, "little")
    p = 2 ** 255 - 19
    x1, x2, z2, x3, z3, swap = 9, 1, 0, 9, 1, 0
    for t in range(254, -1, -1):
        kt = (n >> t) & 1
        swap ^= kt
        if swap:
            x2, x3 = x3, x2
            z2, z3 = z3, z2
        swap = kt
        a = (x2 + z2) % p
        aa = a * a % p
        b = (x2 - z2) % p
        bb = b * b % p
        e = (aa - bb) % p
        c = (x3 + z3) % p
        d = (x3 - z3) % p
        da = d * a % p
        cb = c * b % p
        x3 = (da + cb) % p
        x3 = x3 * x3 % p
        z3 = (da - cb) % p
        z3 = x1 * z3 * z3 % p
        x2 = aa * bb % p
        z2 = e * (aa + 121665 * e) % p
    if swap:
        x2, x3 = x3, x2
        z2, z3 = z3, z2
    out = x2 * pow(z2, p - 2, p) % p
    return out.to_bytes(32, "little").hex()


def _sd_priv_ok(v: str) -> bool:
    v = (v or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{64}", v):
        return False
    try:
        _x25519_pub(v)
        return True
    except Exception:
        return False


def import_slowdns_key(priv_hex: str) -> tuple[bool, str]:
    """Pakai keypair SlowDNS sendiri (private key 64 hex) di VPS utama."""
    priv = (priv_hex or "").strip().lower()
    if not _sd_priv_ok(priv):
        return False, "Private key harus 64 karakter hex (32 byte)."
    pub = _x25519_pub(priv)
    try:
        _write(SLOWDNS_KEY, priv + "\n", 0o600)
        _write(SLOWDNS_PUB, pub + "\n", 0o644)
    except Exception as e:
        return False, f"Gagal tulis key: {e}"
    _sh("systemctl restart slowdns 2>&1")
    return True, pub


async def import_slowdns_key_on_server(server_id: int, priv_hex: str) -> tuple[bool, str]:
    """Pakai keypair SlowDNS sendiri di VPS node; pubkey diturunkan & disimpan."""
    srv = await get_server_by_id(server_id)
    if not srv:
        return False, "Server tidak ditemukan."
    priv = (priv_hex or "").strip().lower()
    if not _sd_priv_ok(priv):
        return False, "Private key harus 64 karakter hex (32 byte)."
    holder = await _node_port53_holder(srv)
    if holder:
        return False, (f"Key valid, tapi UDP :53 di node #{server_id} dipakai proses lain ({holder}). "
                       "slowdns bot pasti gagal bind (status activating). Unit lain tidak disentuh.")
    pub = _x25519_pub(priv)
    key_b64 = base64.b64encode((priv + "\n").encode()).decode("ascii")
    pub_b64 = base64.b64encode((pub + "\n").encode()).decode("ascii")
    script = (
        "set -e\n"
        "mkdir -p /etc/slowdns\n"
        f"echo {key_b64} | base64 -d > /etc/slowdns/server.key\n"
        f"echo {pub_b64} | base64 -d > /etc/slowdns/server.pub\n"
        "chmod 600 /etc/slowdns/server.key; chmod 644 /etc/slowdns/server.pub\n"
        "systemctl restart slowdns\n"
        "sleep 1\n"
        "A=$(systemctl is-active slowdns 2>/dev/null || true); echo \"SLOWDNS=${A:-inactive}\"\n"
    )
    ok, raw = await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, script, 60)
    state = "inactive"
    for ln in raw.splitlines():
        m = re.match(r"^SLOWDNS=(.*)$", ln.strip())
        if m:
            state = m.group(1).strip()
    if ok and state == "active":
        await _save_server_sd_pub(server_id, pub)
        return True, f"Keypair node #{server_id} diganti\n• slowdns: {state}\n• PUB: {pub}"
    return False, f"Gagal import key di #{server_id}: {raw[-300:]}"


def get_slowdns_ns() -> str:
    d = (DOMAIN or "").strip()
    if not d:
        return "-"
    return d if d.startswith("ns-") else f"ns-{d}"

def get_slowdns_ns_from_host(host: str) -> str:
    h = (host or "").strip()
    if not h:
        return "-"
    return h if h.startswith("ns-") else f"ns-{h}"

SLOWDNS_MUX = "/usr/local/bin/slowdns_mux.py"
SLOWDNS_MUX_PORT = 10017

def _slowdns_mux_unit() -> str:
    """Unit mux Multi-Protokol. slowdns.service bergantung padanya (After+Wants)."""
    return (
        "[Unit]\n"
        "Description=SlowDNS Multi-Protokol Multiplexer (SSH + Xray WS)\n"
        "After=network.target\n"
        "Before=slowdns.service\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"ExecStart=/usr/bin/python3 {SLOWDNS_MUX}\n"
        "Restart=on-failure\nRestartSec=3\n\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )

def _slowdns_unit(domain: str) -> str:
    """Unit slowdns. Dua mode (SLOWDNS_MODE di config.env):

    - direct (DEFAULT, gaya VPS1 yang terbukti konek): slowdns-server
      multi-record bind IP publik :53 LANGSUNG, upstream dropbear :90.
      Tanpa mux, tanpa NAT 53->5300. Keypair unik per VPS.
    - mux (legacy): vaydns-server di :5300 + NAT 53->5300 + mux :10017.
    """
    ns = f"ns-{domain}"
    direct = SLOWDNS_MODE == "direct"
    if direct:
        # Gaya VPS1 yang terbukti konek: bind IP publik :53, upstream dropbear :90.
        # IP publik didapat dari config (SLOWDNS_LISTEN_IP) atau Fallback 0.0.0.0.
        # 0.0.0.0 bentrok dgn systemd-resolved 127.0.0.53? TIDAK — 127.0.0.53
        # itu alamat spesifik, tapi bind 0.0.0.0:53 menutupnya. Makanya
        # lebih baik IP publik eksplisit (sama seperti VPS2).
        listen = SLOWDNS_LISTEN_IP or "0.0.0.0"
        head = (f"{SLOWDNS_BIN_MULTI} -udp {listen}:53 -privkey-file {SLOWDNS_KEY} "
                f"-mtu 1232 -record-type {SLOWDNS_DNS_MODE} {ns} 127.0.0.1:{SLOWDNS_UPSTREAM_PORT}")
        deps = "After=network.target\n\n"
        desc = "SlowDNS Multi-Record (DNS :53 langsung -> Dropbear :90)"
    elif detect_slowdns_binary() == "slowdns":
        head = (f"{SLOWDNS_BIN_MULTI} -udp :{SLOWDNS_PORT} -privkey-file {SLOWDNS_KEY} "
                f"-mtu 1232 -record-type {SLOWDNS_DNS_MODE} {ns} "
                f"127.0.0.1:{SLOWDNS_MUX_PORT}")
        deps = "After=vpn-slowdns-mux.service\nWants=vpn-slowdns-mux.service\n\n"
        desc = "SlowDNS dnstt Server (Multi-Protokol via mux)"
    else:
        if SLOWDNS_COMPAT:
            # compat memaksa record-type=txt di vaydns >=0.2.7 — jangan digabung.
            wire = "-dnstt-compat"
        else:
            wire = f"-clientid-size {SLOWDNS_CLIENTID_SIZE} -record-type {SLOWDNS_RECORD_TYPE}"
        head = (f"{SLOWDNS_BIN_VAYDNS} -udp :{SLOWDNS_PORT} -privkey-file {SLOWDNS_KEY} "
                f"-mtu 1232 -domain {ns} -upstream 127.0.0.1:{SLOWDNS_MUX_PORT} {wire}")
        deps = "After=vpn-slowdns-mux.service\nWants=vpn-slowdns-mux.service\n\n"
        desc = "SlowDNS VayDNS Server (Multi-Protokol via mux)"
    return (
        "[Unit]\n"
        f"Description={desc}\n"
        f"{deps}"
        "[Service]\n"
        f"ExecStart={head}\n"
        "Restart=on-failure\nRestartSec=3\n\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )

_UDP_CUSTOM_UNIT = (
    "[Unit]\nDescription=UDP Custom (HTTP Custom)\nAfter=network.target\n\n"
    "[Service]\nWorkingDirectory=/etc/udp\n"
    f"ExecStart=/usr/local/bin/udp-custom server -exclude 53,{SLOWDNS_PORT}\n"
    "Restart=on-failure\nRestartSec=3\n\n"
    "[Install]\nWantedBy=multi-user.target\n"
)

_UDPGW_UNIT = (
    "[Unit]\nDescription=BadVPN UDP Gateway (udpgw)\nAfter=network.target\n\n"
    "[Service]\nType=simple\n"
    f"ExecStart=/usr/local/bin/udpgw --listen-addr 0.0.0.0:{UDPGW_PORT} "
    "--max-clients 200 --max-connections-for-client 6 --udp-mtu 65507\n"
    "Restart=on-failure\nRestartSec=3\n\n"
    "[Install]\nWantedBy=multi-user.target\n"
)

_UDP_CUSTOM_CONF = (
    "{\n"
    f'  "listen": ":{UDPC_PORT}",\n'
    '  "stream_buffer": 33554432,\n'
    '  "receive_buffer": 83886080,\n'
    '  "auth": { "mode": "passwords" }\n'
    "}\n"
)

def _iptables_script() -> str:
    """Rule NAT/INPUT idempotent. 7300 di-ACCEPT SEBELUM catch-all 1:65535,
    kalau tidak paket UDPGW ikut ter-REDIRECT ke udp-custom dan badvpn mati."""
    return (
        "#!/bin/bash\n"
        'IFACE=$(ip route get 8.8.8.8 2>/dev/null | awk \'{print $5; exit}\')\n'
        '[ -z "$IFACE" ] && IFACE="eth0"\n'
        "# hapus hanya rule milik kita, jangan flush PREROUTING (bisa buang rule lain)\n"
        f'iptables -t nat -D PREROUTING -i "$IFACE" -p udp --dport {SLOWDNS_PORT} -j ACCEPT 2>/dev/null\n'
        f'iptables -t nat -D PREROUTING -i "$IFACE" -p udp --dport 53 -j REDIRECT --to-ports {SLOWDNS_PORT} 2>/dev/null\n'
        f'iptables -t nat -D PREROUTING -i "$IFACE" -p udp --dport {UDPGW_PORT} -j ACCEPT 2>/dev/null\n'
        f'iptables -t nat -D PREROUTING -i "$IFACE" -p udp --dport {ZIVPN_LISTEN_PORT} -j REDIRECT --to-ports {ZIVPN_LISTEN_PORT} 2>/dev/null\n'
        f'iptables -t nat -D PREROUTING -i "$IFACE" -p udp --dport 6000:19999 -j REDIRECT --to-ports {ZIVPN_LISTEN_PORT} 2>/dev/null\n'
        f'iptables -t nat -D PREROUTING -i "$IFACE" -p udp --dport 1:65535 -j REDIRECT --to-ports {UDPC_PORT} 2>/dev/null\n'
        "# urutan WAJIB: pengecualian dulu, catch-all terakhir.\n"
        "# ZiVPN (6000:19999 -> 5667) HARUS di atas catch-all. Beberapa VPS punya rule\n"
        "# DNAT usang (mis. 5301:65535 -> 36712) yang berada di atas rule baru, sehingga\n"
        "# -A biasa kalah. Karena itu ZiVPN di-INSERT di posisi TERATAS (-I 1), idempoten.\n"
        f'iptables -t nat -C PREROUTING -i "$IFACE" -p udp --dport {ZIVPN_LISTEN_PORT} -j REDIRECT --to-ports {ZIVPN_LISTEN_PORT} 2>/dev/null || iptables -t nat -I PREROUTING 1 -i "$IFACE" -p udp --dport {ZIVPN_LISTEN_PORT} -j REDIRECT --to-ports {ZIVPN_LISTEN_PORT}\n'
        f'iptables -t nat -C PREROUTING -i "$IFACE" -p udp --dport 6000:19999 -j REDIRECT --to-ports {ZIVPN_LISTEN_PORT} 2>/dev/null || iptables -t nat -I PREROUTING 1 -i "$IFACE" -p udp --dport 6000:19999 -j REDIRECT --to-ports {ZIVPN_LISTEN_PORT}\n'
        f'iptables -t nat -A PREROUTING -i "$IFACE" -p udp --dport {SLOWDNS_PORT} -j ACCEPT\n'
        f'iptables -t nat -A PREROUTING -i "$IFACE" -p udp --dport {UDPGW_PORT} -j ACCEPT\n'
        f'iptables -t nat -A PREROUTING -i "$IFACE" -p udp --dport 1:65535 -j REDIRECT --to-ports {UDPC_PORT}\n'
        # mode direct: :53 diterima langsung (server bind :53), bukan REDIRECT.
        # RULE ini WAJIB di ATAS catch-all 1:65535 (udp-custom akan menelan :53).
        f'iptables -t nat -C PREROUTING -i "$IFACE" -p udp --dport 53 -j ACCEPT 2>/dev/null || '
        f'iptables -t nat -I PREROUTING 1 -i "$IFACE" -p udp --dport 53 -j ACCEPT\n'
        f"for P in 53 {SLOWDNS_PORT} {UDPC_PORT} {UDPGW_PORT} {ZIVPN_LISTEN_PORT} 6000:19999; do\n"
        "  iptables -C INPUT -p udp --dport $P -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p udp --dport $P -j ACCEPT\n"
        "done\n"
        "mkdir -p /etc/iptables\n"
        "iptables-save > /etc/iptables/rules.v4 2>/dev/null || true\n"
    )

def _write(path: str, content: str, mode: int = 0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    os.chmod(path, mode)

def _fetch_bin(name: str, urls: list[str], timeout: int = 120) -> bool:
    """Unduh binary ke /usr/local/bin/<name>; sukses bila ELF valid.

    ELF yang sudah ada dianggap cukup. Untuk validasi lebih tegas (versi /
    checksum), pakai install_vaydns_server atau _fetch_bin_opts(force=True).
    """
    return _fetch_bin_opts(name, urls, timeout=timeout)


def _fetch_bin_opts(name: str, urls: list[str], timeout: int = 120,
                    force: bool = False) -> bool:
    """Unduh binary; force=True abaikan ELF yang sudah ada (untuk downgrade
    build `dev` ke rilis resmi).

    Unduh ke temp lalu `os.replace`: menulis langsung ke path binary yang
    sedang jalan gagal dengan ETXTBSY ("Text file busy"). Rename atomik
    menukar inode, jadi proses lama tetap jalan sampai di-restart.
    """
    dst = f"/usr/local/bin/{name}"
    if not force and os.path.exists(dst):
        try:
            with open(dst, "rb") as f:
                if f.read(4) == b"\x7fELF":
                    return True
        except Exception:
            pass
        os.remove(dst)
    tmp = f"{dst}.new.{os.getpid()}"
    for u in urls:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        _sh(f"wget -qO {shlex.quote(tmp)} {shlex.quote(u)}", timeout=timeout)
        if os.path.exists(tmp):
            try:
                with open(tmp, "rb") as f:
                    if f.read(4) == b"\x7fELF":
                        os.chmod(tmp, 0o755)
                        os.replace(tmp, dst)
                        return True
            except Exception:
                pass
            try:
                os.remove(tmp)
            except Exception:
                pass
    return False


# Build vaydns-server yang WAJIB dipakai — dikunci per-arch lewat sha256.
#
# Alasan amd64 memakai build mirror, bukan rilis resmi v0.2.8: rilis resmi
# menolak HTTP Custom v8.1.5. Di noise.go, NewServer menolak handshake klien
# yang membawa payload ("unexpected client payload"); HC mengirim payload,
# sehingga tunnel mati di handshake walau UDP wire sudah "session ready".
# Build mirror melonggarkan cek itu dan tetap melayani vaydns-client resmi.
# arm64 mirror identik dengan rilis resmi (sha256 sama), jadi aman.
#
# Saat ganti binary: verifikasi ulang dengan HC, jangan hanya dengan
# vaydns-client — klien resmi tak pernah mengirim payload, jadi bug ini lolos.
_VAYDNS_PINNED = {
    "amd64": ("5bcbb9843ab112e195a41ab69334e05c9591675be7067a93e85ce28b3972e58f", "mirror-dev"),
    "arm64": ("8755e68cc7a0b725da78d811f90670c7042375ad5a9abef400bf6fc1c8af959b", "resmi-v0.2.8"),
}
_VAYDNS_MIRROR = ("https://raw.githubusercontent.com/sunekugg/tunelv2/main/bin/"
                  "vaydns-server-linux-{arch}")
VAYDNS_VERSION = "0.2.8"


def _md5_of(path: str) -> str:
    try:
        import hashlib
        h = hashlib.md5()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return ""


def _sha256_of(path: str) -> str:
    try:
        import hashlib
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return ""


def _vaydns_version(bin_path: str = "/usr/local/bin/vaydns-server") -> str:
    """Baca `-v` binary; `dev` berarti build mirror, bukan rilis bertag."""
    rc, out = _sh(f"{shlex.quote(bin_path)} -v", timeout=20)
    return (out or "").strip() if rc == 0 else ""


def install_slowdns_multi_server(arch: str | None = None) -> tuple[bool, str]:
    """Pasang slowdns-server MULTI-RECORD (build terbaru, TXT/NULL/CNAME/A/AAAA/NS/
    MX/SRV/CAA otomatis) — binary ini pengganti vaydns-server di installer terbaru.

    Sumber: bin/ di repo biner milik pemilik stack (installer resminya juga
    mengambil dari sini). Verifikasi md5; tak ada .sha256 di sumber, jadi md5
    dikunci dari commit installer yang memperkenalkan binary ini.
    """
    arch = arch or _arch()
    binp = SLOWDNS_BIN_MULTI
    if os.path.exists(binp) and _md5_of(binp) == _SLOWDNS_MULTI_MD5:
        return True, "slowdns-server multi-record (sudah pas)"
    url = (f"https://raw.githubusercontent.com/sunekugg/tunelv2/main/bin/"
           f"slowdns-server-linux-{arch}")
    if _fetch_bin_opts("slowdns-server", [url], force=True) and _md5_of(binp) == _SLOWDNS_MULTI_MD5:
        # keypair dari vaydns tetap valid — keduanya pakai format key yang sama.
        return True, "slowdns-server multi-record"
    return False, "slowdns-server multi-record gagal diunduh / checksum beda"


def install_vaydns_server(arch: str | None = None) -> tuple[bool, str]:
    """Pasang build HC-compatible, dikunci sha256 per-arch.

    JANGAN mengganti amd64 ke rilis resmi v0.2.8: rilis resmi menolak
    HTTP Custom v8.1.5 dengan "unexpected client payload" di Noise handshake.
    Build mirror melonggarkan validasi handshake; klien vaydns resmi tetap
    kompatibel. arm64 mirror identik dengan rilis resmi.
    """
    arch = arch or _arch()
    binp = "/usr/local/bin/vaydns-server"
    pinned = _VAYDNS_PINNED.get(arch)
    if not pinned:
        return False, f"arsitektur VayDNS tidak didukung: {arch}"
    expected, flavor = pinned

    if os.path.exists(binp) and _sha256_of(binp) == expected:
        return True, f"vaydns-server {flavor} (sudah pas)"

    # Atomic fetch supaya binary yang sedang dieksekusi tidak ETXTBSY.
    url = _VAYDNS_MIRROR.format(arch=arch)
    if _fetch_bin_opts("vaydns-server", [url], force=True):
        if _sha256_of(binp) == expected:
            return True, f"vaydns-server {flavor} (HC-compatible)"
        return False, "checksum binary tidak cocok dengan pin HC-compatible"
    return False, "vaydns-server HC-compatible gagal diunduh"

def _arch() -> str:
    m = (os.uname().machine or "").lower()
    return "arm64" if m in ("aarch64", "arm64") else "amd64"

def _install_slowdns_mux() -> bool:
    """Sebar mux dari /opt/tunnel-bot/scripts/slowdns_mux.py ke /usr/local/bin.
    Pola sama dgn binary lain yang di-refer bot lewat path absolut."""
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "scripts", "slowdns_mux.py")
    try:
        with open(src, "rb") as f:
            data = f.read()
    except OSError:
        return os.path.exists(SLOWDNS_MUX)
    os.makedirs("/usr/local/bin", exist_ok=True)
    with open(SLOWDNS_MUX, "wb") as f:
        f.write(data)
    os.chmod(SLOWDNS_MUX, 0o755)
    return True

def install_udp_stack() -> str:
    """Pasang vaydns-server + udpgw + udp-custom, unit systemd, iptables.
    Idempotent: file/unit ditulis ulang, service di-enable."""
    lines = []
    _sh(f"mkdir -p {SLOWDNS_DIR} /etc/udp /etc/iptables")
    arch = _arch()
    ok_v, vaydns_note = install_vaydns_server(arch)
    lines.append(f"vaydns-server: {vaydns_note}")
    ok_g = _fetch_bin("udpgw", [
        f"https://raw.githubusercontent.com/sunekugg/tunelv2/main/bin/udpgw-linux-{arch}",
        "https://raw.githubusercontent.com/Midas-XYZ/tunnel/main/udpgw",
    ])
    lines.append(f"udpgw: {'OK' if ok_g else 'GAGAL unduh'}")
    if arch == "arm64":
        uc_urls = ["https://raw.githubusercontent.com/fisabiliyusri/Mantap/main/udp-custom/udp-custom-linux-arm"]
    else:
        uc_urls = [
            "https://raw.githubusercontent.com/http-custom/udp-custom/main/bin/udp-custom-linux-amd64",
            "https://ghfast.top/https://raw.githubusercontent.com/http-custom/udp-custom/main/bin/udp-custom-linux-amd64",
        ]
    ok_uc = _fetch_bin("udp-custom", uc_urls)
    lines.append(f"udp-custom: {'OK' if ok_uc else 'GAGAL unduh'}")

    # ZiVPN (UDP proxy :5667) — opsional: gagal unduh tidak menggagalkan stack lain.
    ok_z = _fetch_bin("zivpn", [
        f"https://github.com/zahidbd2/udp-zivpn/releases/download/udp-zivpn_1.4.9/udp-zivpn-linux-{arch}",
        f"https://ghfast.top/https://github.com/zahidbd2/udp-zivpn/releases/download/udp-zivpn_1.4.9/udp-zivpn-linux-{arch}",
        f"https://gh-proxy.com/https://github.com/zahidbd2/udp-zivpn/releases/download/udp-zivpn_1.4.9/udp-zivpn-linux-{arch}",
    ])
    lines.append(f"zivpn: {'OK' if ok_z else 'GAGAL unduh'}")

    if ok_v:
        _sh("ln -sf /usr/local/bin/vaydns-server /usr/local/bin/dnstt-server")

    # Mode direct butuh slowdns-server multi-record — pastikan terpasang.
    if SLOWDNS_MODE == "direct":
        ok_m, m_note = install_slowdns_multi_server(arch)
        lines.append(f"slowdns-server (multi-record): {m_note}")
        ok_v = ok_m  # unit direct tidak jalan tanpa binary ini

    # key SlowDNS hanya dibuat sekali — regenerate lewat tombol panel.
    # Mode direct memakai binary multi-record utk -gen-key (interface sama).
    gen_bin = SLOWDNS_BIN_MULTI if SLOWDNS_MODE == "direct" else SLOWDNS_BIN_VAYDNS
    if ok_v and not os.path.exists(SLOWDNS_PUB):
        _sh(f"{gen_bin} -gen-key -privkey-file {SLOWDNS_KEY} "
            f"-pubkey-file {SLOWDNS_PUB}")
        if os.path.exists(SLOWDNS_KEY):
            os.chmod(SLOWDNS_KEY, 0o600)
        lines.append(f"public key: {'dibuat' if os.path.exists(SLOWDNS_PUB) else 'gagal'}")

    _write("/etc/udp/config.json", _UDP_CUSTOM_CONF)
    # ZiVPN: self-signed cert + config + unit systemd (hanya bila binary ada).
    if ok_z:
        _sh("mkdir -p /etc/zivpn")
        if not (os.path.exists("/etc/zivpn/zivpn.crt") and os.path.getsize("/etc/zivpn/zivpn.crt") > 0
                and os.path.exists("/etc/zivpn/zivpn.key") and os.path.getsize("/etc/zivpn/zivpn.key") > 0):
            _sh('openssl req -x509 -nodes -days 3650 -newkey rsa:2048 '
                '-keyout /etc/zivpn/zivpn.key -out /etc/zivpn/zivpn.crt '
                '-subj "/CN=zivpn" >/dev/null 2>&1')
        for _zp, _zm in (("/etc/zivpn/zivpn.key", 0o600), ("/etc/zivpn/zivpn.crt", 0o644)):
            if os.path.exists(_zp):
                os.chmod(_zp, _zm)
        if not os.path.exists(ZIVPN_CONFIG):
            _write(ZIVPN_CONFIG, json.dumps({
                "listen": f":{ZIVPN_LISTEN_PORT}",
                "cert": "/etc/zivpn/zivpn.crt",
                "key": "/etc/zivpn/zivpn.key",
                "obfs": "zivpn",
                "auth": {"mode": "passwords", "config": ["zivpn"]},
            }, indent=2))
        # config sudah ada = sumber kebenaran (password akun) — JANGAN ditimpa.
        _write("/etc/systemd/system/zivpn.service",
               "[Unit]\nDescription=ZiVPN UDP Server (port 5667)\nAfter=network.target\n\n"
               "[Service]\nType=simple\n"
               f"ExecStart={ZIVPN_BIN} server -c {ZIVPN_CONFIG}\n"
               "Restart=always\nRestartSec=3\nLimitNOFILE=65535\n\n"
               "[Install]\nWantedBy=multi-user.target\n")
        lines.append("zivpn config+service: OK")
    # Mux Multi-Protokol: wajib di mode mux/legacy. Mode direct pakai dropbear :90
    # langsung (tanpa mux) — tapi tetap dipasang agar panel kompatibel.
    ok_mux = _install_slowdns_mux()
    lines.append(f"slowdns mux: {'OK' if ok_mux else 'GAGAL'}")
    _write("/etc/systemd/system/vpn-slowdns-mux.service", _slowdns_mux_unit())

    # Mode direct: tentukan IP publik utk bind :53 (SLOWDNS_LISTEN_IP menang).
    global SLOWDNS_LISTEN_IP
    if SLOWDNS_MODE == "direct":
        listen_ip = SLOWDNS_LISTEN_IP
        if not listen_ip:
            rc_ip, ip_out = _sh("ip -4 addr show $(ip route get 1.1.1.1 2>/dev/null "
                                "| awk '{print $5; exit}') 2>/dev/null | "
                                "awk '/inet /{print $2}' | cut -d/ -f1 | head -1")
            cand = ip_out.strip().splitlines()[0].strip() if rc_ip == 0 and ip_out.strip() else ""
            if not cand:
                _rc, cand = _sh("hostname -I 2>/dev/null | awk '{print $1}'")
                cand = cand.strip()
            if cand:
                listen_ip = cand
        if listen_ip:
            os.environ["SLOWDNS_LISTEN_IP"] = listen_ip
            SLOWDNS_LISTEN_IP = listen_ip
            lines.append(f"listen IP: {listen_ip}")
        else:
            lines.append("listen IP: TIDAK KETEMU (fallback 0.0.0.0)")

    _write("/etc/systemd/system/slowdns.service", _slowdns_unit(DOMAIN))
    _write("/etc/systemd/system/udp-custom.service", _UDP_CUSTOM_UNIT)
    _write("/etc/systemd/system/udpgw.service", _UDPGW_UNIT)
    _write("/etc/iptables/apply-slowdns-udp.sh", _iptables_script(), 0o755)
    _write("/etc/systemd/system/iptables-restore.service",
           "[Unit]\nDescription=Restore iptables NAT rules\nAfter=network.target\n\n"
           "[Service]\nType=oneshot\nRemainAfterExit=yes\n"
           "ExecStart=/etc/iptables/apply-slowdns-udp.sh\n\n"
           "[Install]\nWantedBy=multi-user.target\n")

    # :53 hanya perlu dibebaskan bila ada yang memegangnya di alamat PUBLIK.
    # systemd-resolved default cuma 127.0.0.53:53 (loopback) — tak bentrok dgn
    # slowdns :5300 dan tak menghalangi REDIRECT 53->5300 dari IFACE eksternal.
    # Mematikannya tanpa alasan = risiko DNS VPS mati.
    rc53, pub53 = _sh("ss -ulnp 2>/dev/null | awk '$5 ~ /:53$/ && $5 !~ /^127\\.0\\.0\\.53/ {print $5}'")
    if pub53.strip():
        _sh("systemctl stop systemd-resolved 2>/dev/null; systemctl disable systemd-resolved 2>/dev/null; "
            "printf 'nameserver 1.1.1.1\\nnameserver 8.8.8.8\\n' > /etc/resolv.conf")
        lines.append("systemd-resolved dimatikan (:53 publik dipakai)")

    _sh("systemctl daemon-reload")
    _sh("/etc/iptables/apply-slowdns-udp.sh")
    svcs = []
    if ok_mux and SLOWDNS_MODE != "direct":
        # mode mux/legacy: mux duluan — slowdns.service After/Wants-nya.
        # mode direct: mux tak dipakai (slowdns langsung ke dropbear :90).
        svcs.append("vpn-slowdns-mux")
    if ok_v:
        svcs.append("slowdns")
    if ok_g:
        svcs.append("udpgw")
    if ok_uc:
        svcs.append("udp-custom")
    if ok_z:
        svcs.append("zivpn")
    svcs.append("iptables-restore")
    _sh("systemctl enable --now " + " ".join(svcs) + " 2>&1")
    _sh("systemctl restart " + " ".join(svcs) + " 2>&1")
    return " | ".join(lines)

def restart_udp_services(which: str) -> str:
    """which: slowdns | udp-custom | udpgw | all"""
    if which == "all":
        _sh("/etc/iptables/apply-slowdns-udp.sh")
        _svcs = "slowdns udp-custom udpgw iptables-restore"
        if _sh("systemctl cat zivpn >/dev/null 2>&1")[0] == 0:
            _svcs += " zivpn"
        rc, out = _sh(f"systemctl restart {_svcs} 2>&1")
        return "iptables + slowdns + udp-custom + udpgw di-restart." if rc == 0 else f"Gagal: {out[:200]}"
    rc, out = _sh(f"systemctl restart {shlex.quote(which)} 2>&1")
    return f"{which} di-restart." if rc == 0 else f"Gagal restart {which}: {out[:200]}"

def _zivpn_restart() -> bool:
    """Restart service zivpn. Bila unit belum terpasang, anggap sukses
    (config tetap tersimpan; restart terjadi saat service nanti terpasang)."""
    if _sh("systemctl cat zivpn >/dev/null 2>&1")[0] != 0:
        return True
    return _sh("systemctl restart zivpn 2>&1")[0] == 0


def load_zivpn_config() -> dict:
    with open(ZIVPN_CONFIG, encoding="utf-8") as f:
        return json.load(f)


def save_zivpn_config(cfg: dict) -> None:
    """Tulis atomik: proses mati di tengah tak menyisakan config korup."""
    tmp = ZIVPN_CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, ZIVPN_CONFIG)


def add_zivpn_user(password: str, uuid_str: str | None = None) -> tuple[bool, str]:
    """Tambah password plaintext ke auth.config ZiVPN. uuid_str diabaikan
    (uname=secret=password), ada demi kompatibilitas pemanggil lintas-protokol."""
    if not isinstance(password, str) or not _ZIVPN_PASS_RE.match(password):
        return False, "Password ZiVPN harus huruf/angka, minimal 3 karakter."
    if not os.path.exists(ZIVPN_CONFIG):
        return False, "config zivpn belum ada"
    try:
        cfg = load_zivpn_config()
    except Exception as e:
        return False, f"Gagal baca config zivpn: {e}"
    auth = cfg.setdefault("auth", {})
    if auth.get("mode") != "passwords":
        return False, "Config zivpn bukan mode 'passwords'."
    conf = auth.get("config")
    if not isinstance(conf, list):
        return False, "Config zivpn 'auth.config' bukan list."
    if password not in conf:
        conf.append(password)
    try:
        save_zivpn_config(cfg)
    except Exception as e:
        return False, f"Gagal simpan config zivpn: {e}"
    if not _zivpn_restart():
        return False, "Gagal restart service zivpn."
    return True, f"Password ZiVPN {password} berhasil ditambahkan."


def remove_zivpn_user(password: str) -> tuple[bool, str]:
    """Hapus password dari auth.config ZiVPN. Array tak pernah dikosongkan —
    sisakan minimal 1 default 'zivpn' agar service tetap bisa start."""
    if not os.path.exists(ZIVPN_CONFIG):
        return False, "config zivpn belum ada"
    try:
        cfg = load_zivpn_config()
    except Exception as e:
        return False, f"Gagal baca config zivpn: {e}"
    auth = cfg.get("auth") or {}
    conf = auth.get("config")
    if not isinstance(conf, list):
        return True, "OK (auth.config bukan list, tidak ada yang dihapus)."
    new_conf = [p for p in conf if p != password]
    if not new_conf:
        new_conf = ["zivpn"]
    if new_conf == conf:
        return True, "OK (password tidak ditemukan)."
    auth["config"] = new_conf
    cfg["auth"] = auth
    try:
        save_zivpn_config(cfg)
    except Exception as e:
        return False, f"Gagal simpan config zivpn: {e}"
    _zivpn_restart()
    return True, f"Password ZiVPN {password} berhasil dihapus."


def regen_slowdns_key() -> tuple[bool, str]:
    if not os.path.exists("/usr/local/bin/vaydns-server"):
        return False, "vaydns-server belum terpasang — pakai tombol Pasang Stack UDP dulu."
    for p in (SLOWDNS_KEY, SLOWDNS_PUB):
        if os.path.exists(p):
            os.remove(p)
    _sh(f"/usr/local/bin/vaydns-server -gen-key -privkey-file {SLOWDNS_KEY} -pubkey-file {SLOWDNS_PUB}")
    if os.path.exists(SLOWDNS_KEY):
        os.chmod(SLOWDNS_KEY, 0o600)
    if not os.path.exists(SLOWDNS_PUB):
        return False, "Gagal generate public key baru."
    _sh("systemctl restart slowdns 2>&1")
    return True, get_slowdns_pubkey()

def regen_slowdns_ns() -> tuple[bool, str]:
    ns = get_slowdns_ns()
    if ns == "-":
        return False, "DOMAIN belum diset di config.env."
    _write("/etc/systemd/system/slowdns.service", _slowdns_unit(ns[3:] if ns.startswith("ns-") else ns))
    _sh("systemctl daemon-reload; systemctl restart slowdns 2>&1")
    return True, ns


async def _dynamic_restore_table(db, table_name: str, rows: list[dict], clear_first: bool = True) -> int:
    if clear_first:
        await db.execute(f"DELETE FROM {table_name}")
    if not rows:
        return 0
    async with db.execute(f"PRAGMA table_info({table_name})") as cur:
        pragma_rows = await cur.fetchall()
    valid_cols = [r[1] for r in pragma_rows]
    if not valid_cols:
        return 0

    count = 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        cols = [c for c in valid_cols if c in r]
        if not cols:
            continue
        col_names = ", ".join(cols)
        placeholders = ", ".join(["?"] * len(cols))
        vals = [r[c] for c in cols]
        await db.execute(
            f"INSERT OR REPLACE INTO {table_name} ({col_names}) VALUES ({placeholders})",
            vals
        )
        count += 1
    return count


async def restore_from_sh_content(content_text: str) -> tuple[bool, str]:
    m = re.search(r'BACKUP_B64="([A-Za-z0-9+/=\s]+)"', content_text)
    if not m:
        return False, "Format file backup .sh tidak valid (BACKUP_B64 tidak ditemukan)."
    try:
        b64_clean = re.sub(r"\s+", "", m.group(1))
        raw = base64.b64decode(b64_clean).decode("utf-8")
        data = json.loads(raw)
        exported_at = data.get("exported_at_wib", "-")

        async with aiosqlite.connect(DB_PATH, timeout=30) as db:
            # 1. Cek koneksi Server Node tambahan: Jika mati, langsung SKIP (jangan pindah ke Server 1)
            remote_srvs_raw = [s for s in data.get("remote_servers", []) if int(s.get("is_local", 0)) == 0]
            valid_remote_servers = []
            dead_server_ids: set[int] = set()

            for srv in remote_srvs_raw:
                sid = int(srv["id"])
                ok_test, _ = await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, "echo 'ALIVE'", 4)
                if ok_test:
                    srv["is_active"] = 1
                    valid_remote_servers.append(srv)
                else:
                    print(f"[RESTORE] Server Node #{sid} ({srv.get('name')}) mati/tidak terjangkau -> Di-skip.")
                    dead_server_ids.add(sid)

            # 2. Restore hanya Server Node yang hidup
            await db.execute("DELETE FROM servers WHERE is_local = 0")
            srv_restored = await _dynamic_restore_table(db, "servers", valid_remote_servers, clear_first=False)

            # 3. Restore Users & Pastikan Admin Utama tetap admin
            usr_restored = await _dynamic_restore_table(db, "users", data.get("users", []), clear_first=False)
            await db.execute("UPDATE users SET is_admin = 1 WHERE tg_id = ?", (ADMIN_ID,))

            # 4. Restore Creation History, Force Join & Settings
            hist_restored = await _dynamic_restore_table(db, "creation_history", data.get("creation_history", []), clear_first=True)
            await _dynamic_restore_table(db, "force_join_chats", data.get("force_join_chats", []), clear_first=True)
            await _dynamic_restore_table(db, "settings", data.get("settings", []), clear_first=False)

            # 5. Filter akun: Hanya restore akun milik Server 1 dan Server Node yang hidup (Skip akun dari node mati)
            active_server_ids = {1} | {int(s["id"]) for s in valid_remote_servers}
            raw_accounts = data.get("accounts", [])
            valid_accounts = []
            skipped_accounts_count = 0

            for a in raw_accounts:
                orig_sid = int(a.get("server_id") or 1)
                if orig_sid in dead_server_ids or orig_sid not in active_server_ids:
                    skipped_accounts_count += 1
                    continue
                valid_accounts.append(a)

            await _dynamic_restore_table(db, "accounts", valid_accounts, clear_first=True)
            await db.commit()

        # 6. Buat ulang sistem SSH & Xray di Server 1 dan Server Node yang aktif
        ssh_restored, xray_restored = 0, 0
        affected_servers: set[int] = {1}

        for a in valid_accounts:
            sid = int(a.get("server_id") or 1)
            affected_servers.add(sid)
            if a.get("acc_type") == "ssh":
                await create_ssh_on_server(sid, a["username"], a["password_or_uuid"])
                if int(a.get("is_locked", 0)) == 1:
                    await lock_ssh_on_server(sid, a["username"], lock=True)
                ssh_restored += 1
            else:
                xray_restored += 1

        if data.get("ssh_banner"):
            update_ssh_banner(data["ssh_banner"])
            await sync_banner_all_servers()

        await sync_xray_by_server()
        for sid in affected_servers:
            await sync_ssh_bw_rules_on_server(sid)

        await generate_portable_backup_sh()
        summary = (
            f"Backup ({exported_at}) berhasil dipulihkan!\n"
            f"• Akun SSH: {ssh_restored} akun\n"
            f"• Akun Xray (VLESS/VMess/Trojan): {xray_restored} akun\n"
            f"• Data User: {usr_restored} user (Riwayat Kuota: {hist_restored})\n"
            f"• Server Node Aktif: {srv_restored} server\n"
        )
        if dead_server_ids or skipped_accounts_count > 0:
            summary += f"⏭ Dilewati (Server Node Mati): { len(dead_server_ids) } server ({skipped_accounts_count} akun tidak di-restore).\n"
        summary += "• Tanggal Buat, Tanggal Expired, Kuota GB & Preset Bug telah kembali sesuai aslinya."
        return True, summary
    except Exception as e:
        return False, f"Gagal memproses restore: {e}"

_BOT_UNAME_CACHE = ""


NOTIF_CREATE_TITLE_DEFAULT = "♻️ BANSOS BERHASIL CAIR ♻️"
NOTIF_CREATE_BTN_DEFAULT = "🚀 Buat Akun VPN di Bot"


def _create_notif_text(s_dom, isp_disp, acc_type, tg_id, user_disp, display_uname, exp_disp,
                       title: str = "") -> str:
    """Teks notifikasi pembuatan akun (format grup/topic). Nilai sudah di-escape.

    `title` dari setting `notif_create_title` (teks polos, di-escape + ditebalkan).
    """
    ttl = html.escape((title or NOTIF_CREATE_TITLE_DEFAULT).strip())
    return (
        f"<b>{ttl}</b>\n"
        "<b>❀ ━━━━━━━━━━━━━━━ ❀</b>\n"
        f"<code>DOMAIN   : {html.escape(s_dom)}</code>\n"
        f"<code>ISP      : {isp_disp}</code>\n"
        f"<code>PROTO    : {html.escape(acc_type.upper())}</code>\n"
        f"<code>USER     : {tg_id} </code>{user_disp}\n"
        f"<code>USERNAME : {html.escape(display_uname)}</code>\n"
        f"<code>EXPIRED  : {exp_disp}</code>\n"
        "<b>❀ ━━━━━━━━━━━━━━━ ❀</b>"
    )


async def send_account_topic_notification(
    bot,
    tg_id: int,
    full_name: str,
    acc_type: str,
    username: str,
    server_id: int,
    expired_at: str,
    dur_label: str = ""
):
    try:
        from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
        # Toggle notif pembuatan akun ke topic
        if (await get_setting("notif_create_account")) != "1":
            return
        if (await get_setting("notif_topic_enabled")) != "1":
            return
        grp_id_str = (await get_setting("notif_group_id") or "").strip()
        if not grp_id_str:
            return
        topic_id_str = (await get_setting("notif_topic_id") or "0").strip()

        chat_id = int(grp_id_str) if grp_id_str.lstrip("-").isdigit() else grp_id_str
        thread_id = int(topic_id_str) if topic_id_str.isdigit() and int(topic_id_str) > 0 else None

        srv = await get_server_by_id(server_id)
        s_dom = srv["domain"] if srv else DOMAIN

        # Username disensor 2 karakter terakhir (privacy di grup).
        display_uname = (username[:-2] + "**") if len(username) > 5 else username
        # Baris Pengguna: cukup tag @username (klikable), tanpa nama/profil.
        # Bila user tak punya @username, pakai text-mention agar tetap bisa
        # di-tag tanpa menampilkan nama profilnya.
        tg_uname_raw = await get_user_tg_username(tg_id)
        tg_uname = ("@" + tg_uname_raw.lstrip("@")) if tg_uname_raw else ""
        # Plain text mention: tanpa <a href> agar Telegram tidak membuat
        # pratinjau profil (nama + foto user). "@user" tetap jadi tag.
        user_disp = html.escape(tg_uname) if tg_uname else ""
        # ISP = provider VPS node tujuan (cache 24 jam per IP)
        try:
            isp_name = await get_server_isp((srv or {}).get("ip"))
        except Exception:
            isp_name = ""
        # Buang prefix nomor AS (mis. "AS140443 PT Herza ...") di notifikasi.
        isp_clean = re.sub(r"^AS\d+\s+", "", (isp_name or "").strip()) or "-"
        isp_disp = html.escape(isp_clean[:40])
        # Expired: "2026-12-30 23:59:00" -> "2026-12-30 23:59 WIB"
        exp_disp = re.sub(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}):\d{2}$", r"\1 WIB", (expired_at or "").strip())
        if not exp_disp or exp_disp == "Unlimited":
            exp_disp = html.escape(exp_disp or "-")
        else:
            exp_disp = html.escape(exp_disp)

        try:
            c_title = (await get_setting("notif_create_title") or "").strip()
        except Exception:
            c_title = ""
        text = _create_notif_text(
            s_dom, isp_disp, acc_type, tg_id, user_disp, display_uname, exp_disp,
            title=c_title,
        )
        # Tombol ke bot. getMe sekali per proses (di-cache), env BOT_USERNAME opsional.
        global _BOT_UNAME_CACHE
        bot_uname = (os.getenv("BOT_USERNAME") or "").lstrip("@").strip() or _BOT_UNAME_CACHE
        if not bot_uname:
            try:
                bot_uname = _BOT_UNAME_CACHE = (await bot.get_me()).username or ""
            except Exception:
                bot_uname = ""
        try:
            c_btn = (await get_setting("notif_create_btn") or "").strip() or NOTIF_CREATE_BTN_DEFAULT
        except Exception:
            c_btn = NOTIF_CREATE_BTN_DEFAULT
        kb = None
        if bot_uname:
            from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=c_btn[:64], url=f"https://t.me/{bot_uname}")]
            ])
        kwargs = {"chat_id": chat_id, "text": text, "link_preview_options": {"is_disabled": True}}
        if kb:
            kwargs["reply_markup"] = kb
        if thread_id:
            kwargs["message_thread_id"] = thread_id
        await bot.send_message(**kwargs)
    except Exception as e:
        print(f"[TOPIC NOTIF ERROR] {e}")
        # Jangan hilang: kalau topic gagal (chat salah/rate limit), kirim ke admin.
        try:
            await bot.send_message(
                chat_id=ADMIN_ID,
                text=f"⚠️ <i>Notif pembuatan akun gagal dikirim ke topic ({html.escape(str(e))})</i>\n\n{text}",
                link_preview_options={"is_disabled": True},
            )
        except Exception as e2:
            print(f"[TOPIC NOTIF FALLBACK ERROR] {e2}")

# === ENGINE FITUR KOMUNITAS: KICK SESI, BUG CHECKER & AUTO-HEAL ===
import socket
import ssl
from .db import set_setting

_NODE_HEALTH_STATE: dict[int, dict] = {}

async def kick_user_sessions_on_server(server_id: int, acc_type: str, username: str, secret: str = "") -> tuple[bool, str]:
    srv = await get_server_by_id(server_id)
    if acc_type == "ssh":
        u_q = shlex.quote(username)
        cmd = f"usermod -U {u_q} 2>/dev/null || true; pkill -9 -u {u_q} 2>/dev/null || true"
        if not srv or srv.get("is_local", 1) == 1:
            await asyncio.to_thread(
                subprocess.run, ["bash", "-c", cmd],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10
            )
        else:
            await asyncio.to_thread(_run_remote_ssh_sync, srv, cmd)
        _CLUSTER_ONLINE_CACHE.get("ssh_by_srv", {}).get(server_id, {}).pop(username, None)
        return True, "Seluruh sesi SSH yang menggantung berhasil diputus."
    else:
        _CLUSTER_ONLINE_CACHE.get("xray_by_srv", {}).get(server_id, {}).pop(username, None)
        await sync_xray_by_server(server_id)
        return True, "Sesi Xray berhasil di-refresh dan disinkronkan ulang."


async def _send_status_alert_to_topic_and_admin(bot, html_text: str):
    try:
        if (await get_setting("notif_topic_enabled")) == "1":
            grp_id_str = (await get_setting("notif_group_id") or "").strip()
            topic_id_str = (await get_setting("notif_topic_id") or "0").strip()
            if grp_id_str:
                chat_id = int(grp_id_str) if grp_id_str.lstrip("-").isdigit() else grp_id_str
                thread_id = int(topic_id_str) if topic_id_str.isdigit() and int(topic_id_str) > 0 else None
                kwargs = {"chat_id": chat_id, "text": html_text}
                if thread_id:
                    kwargs["message_thread_id"] = thread_id
                await bot.send_message(**kwargs)
    except Exception as e:
        print(f"[AUTO-HEAL TOPIC ERROR] {e}")

    try:
        await bot.send_message(chat_id=ADMIN_ID, text=html_text)
    except Exception:
        pass

async def run_auto_heal_and_monitor(bot, manual_trigger: bool = False) -> list[str]:
    logs_report: list[str] = []
    wib_str = now_wib().strftime("%Y-%m-%d %H:%M:%S WIB")

    srv_local = await get_server_by_id(1)
    s1_name = srv_local["name"] if srv_local else "Server Utama"
    s1_dom = srv_local["domain"] if srv_local else DOMAIN

    core_services = ["xray", "ssh", "dropbear", "haproxy", "nginx"]
    dead_local = []
    healed_local = []

    for svc in core_services:
        if "Mati" in check_service_status(svc):
            dead_local.append(svc)
            await asyncio.to_thread(
                subprocess.run, ["systemctl", "restart", svc],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15
            )
            if svc == "xray":
                await sync_xray_clients()
            await asyncio.sleep(1)
            if "Aktif" in check_service_status(svc):
                healed_local.append(svc)

    if dead_local:
        status_after = "🟢 Semua Service Kembali Normal!" if len(healed_local) == len(dead_local) else f"⚠️ Pulih Sebagian ({', '.join(healed_local) or 'Gagal'})"
        alert_txt = (
            "🩺 <b>LAPORAN AUTO-HEAL SERVICE SERVER</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🖥 <b>Server:</b> <code>{html.escape(s1_name)} ({html.escape(s1_dom)})</code>\n"
            f"⚠️ <b>Service Terhenti:</b> <code>{', '.join(dead_local)}</code>\n"
            "🔧 <b>Tindakan Bot:</b> Otomatis melakukan <i>restart</i> &amp; <i>hot-sync</i> ulang.\n"
            f"✅ <b>Status Saat Ini:</b> <code>{status_after}</code>\n"
            f"🕒 <b>Waktu:</b> <code>{wib_str}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━"
        )
        await _send_status_alert_to_topic_and_admin(bot, alert_txt)
        logs_report.append(f"🖥 <b>{html.escape(s1_name)}:</b> Auto-Heal dijalankan pada <code>{', '.join(dead_local)}</code> ({status_after})")
    else:
        logs_report.append(f"🖥 <b>{html.escape(s1_name)}:</b> 🟢 Semua service (Xray, SSH, Dropbear, HAProxy, Nginx) normal.")

    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM servers WHERE is_local = 0") as cur:
            remote_nodes = [dict(r) for r in await cur.fetchall()]

    hidden_raw = await get_setting("auto_hidden_servers") or ""
    hidden_set = {int(x) for x in hidden_raw.split(",") if x.strip().isdigit()}

    for node in remote_nodes:
        sid = int(node["id"])
        n_name = node["name"]
        n_dom = node["domain"]
        st_mem = _NODE_HEALTH_STATE.setdefault(sid, {"fails": 0, "down_since": None, "is_down": False})

        heal_cmd = (
            "HEALED=''; "
            "for s in xray ssh dropbear haproxy nginx; do "
            "  if ! systemctl is-active --quiet $s 2>/dev/null; then "
            "    systemctl restart $s 2>/dev/null || true; "
            "    if systemctl is-active --quiet $s 2>/dev/null; then HEALED=\"$HEALED $s\"; fi; "
            "  fi; "
            "done; "
            "echo \"ALIVE|${HEALED}\""
        )
        ok_ssh, out_ssh = await asyncio.to_thread(_run_remote_ssh_detail_sync, node, heal_cmd, 15)

        if not ok_ssh:
            st_mem["fails"] += 1
            if st_mem["fails"] >= 2 and not st_mem["is_down"]:
                st_mem["is_down"] = True
                st_mem["down_since"] = time.time()
                if int(node.get("is_active", 1)) == 1:
                    hidden_set.add(sid)
                    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
                        await db.execute("UPDATE servers SET is_active = 0 WHERE id = ?", (sid,))
                        await db.commit()
                    await set_setting("auto_hidden_servers", ",".join(str(x) for x in sorted(hidden_set)))

                down_txt = (
                    "🚨 <b>INFO STATUS SERVER — GANGGUAN (OFFLINE)</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"🖥 <b>Server:</b> <code>{html.escape(n_name)} ({html.escape(n_dom)})</code>\n"
                    "🔴 <b>Status:</b> <code>Tidak Merespons (Connection Timeout)</code>\n"
                    f"🕒 <b>Waktu Terdeteksi:</b> <code>{wib_str}</code>\n"
                    "━━━━━━━━━━━━━━━━━━━━━━\n"
                    "ℹ️ <i>Server ini disembunyikan sementara dari menu pembuatan akun hingga koneksi stabil. Pengguna dapat menggunakan fitur <b>🔀 Pindah Server</b> di menu Akun Saya.</i>"
                )
                await _send_status_alert_to_topic_and_admin(bot, down_txt)
            logs_report.append(f"🖥 <b>{html.escape(n_name)}:</b> 🔴 Offline / Timeout (Gagal #{st_mem['fails']})")
        else:
            if st_mem["is_down"] or sid in hidden_set:
                down_sec = int(time.time() - (st_mem["down_since"] or time.time()))
                down_min = max(1, down_sec // 60)
                st_mem["is_down"] = False
                st_mem["fails"] = 0
                st_mem["down_since"] = None
                if sid in hidden_set:
                    hidden_set.discard(sid)
                    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
                        await db.execute("UPDATE servers SET is_active = 1 WHERE id = ?", (sid,))
                        await db.commit()
                    await set_setting("auto_hidden_servers", ",".join(str(x) for x in sorted(hidden_set)))

                await sync_xray_by_server(sid)
                await sync_ssh_bw_rules_on_server(sid)

                up_txt = (
                    "🟢 <b>INFO STATUS SERVER — KEMBALI NORMAL (ONLINE)</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"🖥 <b>Server:</b> <code>{html.escape(n_name)} ({html.escape(n_dom)})</code>\n"
                    "✅ <b>Status:</b> <code>Online &amp; Seluruh Akun Telah Disinkronkan</code>\n"
                    f"⏱ <b>Durasi Gangguan:</b> <code>~{down_min} Menit</code>\n"
                    f"🕒 <b>Waktu Pulih:</b> <code>{wib_str}</code>\n"
                    "━━━━━━━━━━━━━━━━━━━━━━\n"
                    "🚀 <i>Server kini telah dibuka kembali di menu pembuatan akun!</i>"
                )
                await _send_status_alert_to_topic_and_admin(bot, up_txt)
                logs_report.append(f"🖥 <b>{html.escape(n_name)}:</b> 🟢 Pulih Kembali (Online &amp; Disinkronkan)")
            else:
                st_mem["fails"] = 0
                last_line = out_ssh.splitlines()[-1] if out_ssh else ""
                healed_part = last_line.split("|", 1)[1].strip() if "|" in last_line else ""
                if healed_part:
                    await sync_xray_by_server(sid)
                    heal_node_txt = (
                        "🩺 <b>LAPORAN AUTO-HEAL SERVICE NODE</b>\n"
                        "━━━━━━━━━━━━━━━━━━━━━━\n"
                        f"🖥 <b>Server Node:</b> <code>{html.escape(n_name)} ({html.escape(n_dom)})</code>\n"
                        f"⚠️ <b>Service Di-restart Otomatis:</b> <code>{html.escape(healed_part)}</code>\n"
                        "✅ <b>Status Saat Ini:</b> <code>🟢 Kembali Normal &amp; Tersinkronisasi</code>\n"
                        f"🕒 <b>Waktu:</b> <code>{wib_str}</code>\n"
                        "━━━━━━━━━━━━━━━━━━━━━━"
                    )
                    await _send_status_alert_to_topic_and_admin(bot, heal_node_txt)
                    logs_report.append(f"🖥 <b>{html.escape(n_name)}:</b> 🩺 Auto-Heal merestart <code>{html.escape(healed_part)}</code>")
                else:
                    logs_report.append(f"🖥 <b>{html.escape(n_name)}:</b> 🟢 Online &amp; Semua Service Normal")

    return logs_report

# === ENGINE PRO BUG SCANNER 101 WS & PRESET HEALTH CHECK ===
async def _probe_ws_upgrade_101(target_ip: str, ws_host_header: str, use_tls: bool = False, sni_host: str = "") -> tuple[bool, str]:
    port = 443 if use_tls else 80
    ssl_ctx = None
    if use_tls:
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE

    try:
        conn_coro = asyncio.open_connection(
            target_ip, port,
            ssl=ssl_ctx,
            server_hostname=(sni_host or ws_host_header) if use_tls else None
        )
        reader, writer = await asyncio.wait_for(conn_coro, timeout=3.5)
        req = (
            f"GET /vless HTTP/1.1\r\n"
            f"Host: {ws_host_header}\r\n"
            "User-Agent: Mozilla/5.0 (Linux; Android 14)\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        writer.write(req.encode("utf-8"))
        await asyncio.wait_for(writer.drain(), timeout=2.5)
        first_line_bytes = await asyncio.wait_for(reader.readline(), timeout=3.5)
        writer.close()
        first_line = first_line_bytes.decode("utf-8", errors="ignore").strip()
        if "101" in first_line:
            return True, "🔥 101 Switching Protocols (TEMBUS!)"
        m_code = re.search(r"HTTP/\d\.\d\s+(\d+\s+.*)", first_line)
        code_str = m_code.group(1).strip() if m_code else (first_line[:32] or "No Response")
        return False, f"🔴 {code_str}"
    except Exception as e:
        return False, f"🔴 {type(e).__name__}"

async def check_bug_host_isp(raw_host: str, target_domain: str = "") -> dict:
    clean = (raw_host or "").strip().lower()
    clean = re.sub(r"^https?://", "", clean)
    clean = clean.split("/")[0].split("?")[0].split(":")[0].strip()

    if not clean or not re.match(r"^[a-z0-9.-]{3,120}$", clean):
        return {"ok": False, "host": clean, "error": "Format domain atau IP tidak valid."}

    if not target_domain:
        try:
            srvs = await get_servers_with_usage(only_active=True)
            target_domain = srvs[0]["domain"] if srvs else DOMAIN
        except Exception:
            target_domain = DOMAIN

    ips: list[str] = []
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, clean, None, socket.AF_INET)
        for info in infos:
            ip_addr = info[4][0]
            if ip_addr not in ips:
                ips.append(ip_addr)
    except Exception:
        pass

    if not ips:
        return {"ok": False, "host": clean, "error": f"Host <code>{html.escape(clean)}</code> tidak ditemukan atau tidak memiliki IPv4 aktif."}

    primary_ip = ips[0]

    ping_ms = 0
    t0 = time.perf_counter()
    try:
        _, w_p = await asyncio.wait_for(asyncio.open_connection(primary_ip, 443), timeout=3.0)
        ping_ms = int((time.perf_counter() - t0) * 1000)
        w_p.close()
    except Exception:
        try:
            t0 = time.perf_counter()
            _, w_p = await asyncio.wait_for(asyncio.open_connection(primary_ip, 80), timeout=3.0)
            ping_ms = int((time.perf_counter() - t0) * 1000)
            w_p.close()
        except Exception:
            ping_ms = -1

    asn_str = "Unknown Network"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3.0)) as sess:
            async with sess.get(f"http://ip-api.com/json/{primary_ip}?fields=status,isp,org,as") as resp:
                if resp.status == 200:
                    j_as = await resp.json()
                    if j_as.get("status") == "success":
                        as_code = j_as.get("as") or ""
                        isp_n = j_as.get("isp") or j_as.get("org") or ""
                        asn_str = f"{as_code} ({isp_n})".strip() if as_code else isp_n
    except Exception:
        pass

    http_status = "🔴 Timeout / Tertutup"
    https_status = "🔴 Timeout / Tertutup"
    server_hdr = "-"
    cf_ray = ""
    tls_ok = False
    tls_ver = "-"
    alpn_str = "-"
    sans_list: list[str] = []

    timeout_cfg = aiohttp.ClientTimeout(total=4.5)
    headers_req = {"User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/124.0"}

    try:
        async with aiohttp.ClientSession(timeout=timeout_cfg) as sess:
            async with sess.get(f"http://{clean}/", headers=headers_req, allow_redirects=False) as resp:
                http_status = f"🟢 {resp.status} {resp.reason}"
                if resp.headers.get("Server"):
                    server_hdr = resp.headers.get("Server")
                if resp.headers.get("CF-Ray"):
                    cf_ray = resp.headers.get("CF-Ray")
    except Exception as e:
        http_status = f"🔴 {type(e).__name__}"

    try:
        ctx_cert = ssl.create_default_context()
        ctx_cert.set_alpn_protocols(["h2", "http/1.1"])
        _, w_s = await asyncio.wait_for(
            asyncio.open_connection(primary_ip, 443, ssl=ctx_cert, server_hostname=clean),
            timeout=3.5
        )
        ssl_obj = w_s.get_extra_info("ssl_object")
        if ssl_obj:
            tls_ok = True
            tls_ver = ssl_obj.version() or "TLS"
            alpn_str = ssl_obj.selected_alpn_protocol() or "http/1.1"
            peercert = ssl_obj.getpeercert() or {}
            for k_san, v_san in peercert.get("subjectAltName", ()):
                if k_san == "DNS" and v_san not in sans_list:
                    sans_list.append(v_san)
        w_s.close()
    except Exception:
        try:
            ctx_noverify = ssl.create_default_context()
            ctx_noverify.check_hostname = False
            ctx_noverify.verify_mode = ssl.CERT_NONE
            ctx_noverify.set_alpn_protocols(["h2", "http/1.1"])
            _, w_s = await asyncio.wait_for(
                asyncio.open_connection(primary_ip, 443, ssl=ctx_noverify, server_hostname=clean),
                timeout=3.5
            )
            ssl_obj = w_s.get_extra_info("ssl_object")
            tls_ok = True
            if ssl_obj:
                tls_ver = ssl_obj.version() or "TLS (Self-Signed)"
                alpn_str = ssl_obj.selected_alpn_protocol() or "http/1.1"
            w_s.close()
        except Exception:
            pass

    ssl_ctx_aio = ssl.create_default_context()
    ssl_ctx_aio.check_hostname = False
    ssl_ctx_aio.verify_mode = ssl.CERT_NONE
    try:
        conn = aiohttp.TCPConnector(ssl=ssl_ctx_aio)
        async with aiohttp.ClientSession(connector=conn, timeout=timeout_cfg) as sess:
            async with sess.get(f"https://{clean}/", headers=headers_req, allow_redirects=False) as resp:
                https_status = f"🟢 {resp.status} {resp.reason}"
                tls_ok = True
                if resp.headers.get("Server") and server_hdr == "-":
                    server_hdr = resp.headers.get("Server")
                if resp.headers.get("CF-Ray") and not cf_ray:
                    cf_ray = resp.headers.get("CF-Ray")
    except Exception as e2:
        if tls_ok:
            https_status = f"🟢 Port 443 Terbuka ({tls_ver})"
        else:
            https_status = f"🔴 {type(e2).__name__}"

    wc_host = f"{clean}.{target_domain}" if not clean.endswith(f".{target_domain}") and clean != target_domain else clean
    ws_wc_ok, ws_wc_status = await _probe_ws_upgrade_101(primary_ip, wc_host, use_tls=False)
    if not ws_wc_ok and tls_ok:
        ws_wc_ok, ws_wc_status = await _probe_ws_upgrade_101(primary_ip, wc_host, use_tls=True, sni_host=wc_host)

    ws_cdn_ok, ws_cdn_status = await _probe_ws_upgrade_101(primary_ip, target_domain, use_tls=False)
    if not ws_cdn_ok and tls_ok:
        ws_cdn_ok, ws_cdn_status = await _probe_ws_upgrade_101(primary_ip, target_domain, use_tls=True, sni_host=target_domain)

    cf_prefixes = (
        "104.16.", "104.17.", "104.18.", "104.19.", "104.20.", "104.21.",
        "104.22.", "104.24.", "104.25.", "104.26.", "104.27.", "172.64.",
        "172.67.", "162.159.", "188.114.", "198.41."
    )
    is_cf = (
        "cloudflare" in server_hdr.lower()
        or "cloudflare" in asn_str.lower()
        or bool(cf_ray)
        or any(ip.startswith(cf_prefixes) for ip in ips)
    )

    if ws_wc_ok or is_cf:
        best_mode = "wildcard"
    elif ws_cdn_ok:
        best_mode = "cdn"
    else:
        best_mode = "sni"

    return {
        "ok": True,
        "host": clean,
        "ips": ips[:5],
        "ping_ms": ping_ms,
        "asn": asn_str,
        "server": server_hdr,
        "cf_ray": cf_ray,
        "is_cf": is_cf,
        "http_status": http_status,
        "https_status": https_status,
        "tls_ok": tls_ok,
        "tls_ver": tls_ver,
        "alpn": alpn_str,
        "sans": sans_list[:8],
        "sans_total": len(sans_list),
        "target_domain": target_domain,
        "ws_wc_ok": ws_wc_ok,
        "ws_wc_status": ws_wc_status,
        "ws_cdn_ok": ws_cdn_ok,
        "ws_cdn_status": ws_cdn_status,
        "best_mode": best_mode
    }

async def bulk_check_bug_hosts(raw_text: str, max_hosts: int = 6) -> list[dict]:
    tokens = re.split(r"[\s,;]+", (raw_text or "").strip())
    hosts: list[str] = []
    for t in tokens:
        c = re.sub(r"^https?://", "", t.strip().lower()).split("/")[0].split(":")[0]
        if c and re.match(r"^[a-z0-9.-]{3,120}$", c) and c not in hosts:
            hosts.append(c)
        if len(hosts) >= max_hosts:
            break

    if not hosts:
        return []

    srvs = await get_servers_with_usage(only_active=True)
    t_dom = srvs[0]["domain"] if srvs else DOMAIN
    sem = asyncio.Semaphore(4)

    async def _worker(h: str) -> dict:
        async with sem:
            return await check_bug_host_isp(h, target_domain=t_dom)

    return list(await asyncio.gather(*[_worker(h) for h in hosts]))

async def check_all_presets_health() -> dict:
    srvs = await get_servers_with_usage(only_active=True)
    t_dom = srvs[0]["domain"] if srvs else DOMAIN

    cat_keys = {
        "wildcard": ("🌐 Wildcard", "bug_presets_wildcard"),
        "sni": ("🔒 SNI / SSL", "bug_presets_sni"),
        "cdn": ("☁️ CDN / WS", "bug_presets_cdn"),
    }
    parsed_cats: dict[str, list[tuple[str, str]]] = {}
    unique_domains: set[str] = set()

    for mode, (_, db_key) in cat_keys.items():
        raw = await get_setting(db_key) or ""
        items = []
        for part in re.split(r"[,\n]+", raw):
            part = part.strip()
            if not part:
                continue
            if "=" in part:
                lbl, dom = part.split("=", 1)
                lbl, dom = lbl.strip(), dom.strip().lower()
            else:
                lbl, dom = part.strip(), part.strip().lower()
            if dom:
                items.append((lbl, dom))
                unique_domains.add(dom)
        parsed_cats[mode] = items

    sem = asyncio.Semaphore(5)
    scan_map: dict[str, dict] = {}

    async def _scan_one(d: str):
        async with sem:
            scan_map[d] = await check_bug_host_isp(d, target_domain=t_dom)

    await asyncio.gather(*[_scan_one(d) for d in unique_domains])

    report_lines: list[str] = []
    dead_domains: set[str] = set()
    alive_count = 0
    dead_count = 0

    for mode, (title, _) in cat_keys.items():
        items = parsed_cats.get(mode, [])
        report_lines.append(f"<b>{title} ({len(items)} Preset):</b>")
        if not items:
            report_lines.append("  <i>(Kosong)</i>")
            continue
        for lbl, dom in items:
            res = scan_map.get(dom, {})
            if not res.get("ok"):
                dead_domains.add(dom)
                dead_count += 1
                report_lines.append(f"  🔴 <code>{html.escape(dom)}</code> — <b>Mati / NXDOMAIN</b>")
                continue

            is_alive = (
                res.get("ws_wc_ok")
                or res.get("ws_cdn_ok")
                or res.get("tls_ok")
                or res.get("http_status", "").startswith("🟢")
            )
            if is_alive:
                alive_count += 1
                if res.get("ws_wc_ok") or res.get("ws_cdn_ok"):
                    badge = f"🔥 101 WS OK ({res.get('ping_ms', 0)}ms)"
                elif res.get("is_cf"):
                    badge = f"🟢 CF Aktif ({res.get('ping_ms', 0)}ms)"
                elif res.get("tls_ok"):
                    badge = f"🟢 SSL/SNI OK ({res.get('ping_ms', 0)}ms)"
                else:
                    badge = f"🟢 HTTP Aktif ({res.get('ping_ms', 0)}ms)"
                report_lines.append(f"  ✅ <code>{html.escape(dom)}</code> — {badge}")
            else:
                dead_domains.add(dom)
                dead_count += 1
                report_lines.append(f"  🔴 <code>{html.escape(dom)}</code> — <b>Timeout / Port Tertutup</b>")
        report_lines.append("")

    return {
        "report_html": "\n".join(report_lines).strip(),
        "alive_count": alive_count,
        "dead_count": dead_count,
        "dead_domains": sorted(list(dead_domains))
    }

async def remove_dead_presets_from_db(dead_domains: set[str]) -> int:
    if not dead_domains:
        return 0
    removed = 0
    for db_key in ("bug_presets_wildcard", "bug_presets_sni", "bug_presets_cdn"):
        raw = await get_setting(db_key) or ""
        kept = []
        for part in re.split(r"[,\n]+", raw):
            part = part.strip()
            if not part:
                continue
            dom = part.split("=", 1)[1].strip().lower() if "=" in part else part.lower()
            if dom in dead_domains:
                removed += 1
            else:
                kept.append(part)
        await set_setting(db_key, "\n".join(kept))
    await generate_portable_backup_sh()
    return removed

# === LIVE MULTI-SERVER TRAFFIC, VNSTAT & USAGE SYNC ENGINE ===

_REFRESH_CLUSTER_LOCK = asyncio.Lock()



def get_cluster_node_stats(server_id: int) -> dict:
    cached = _CLUSTER_ONLINE_CACHE.get("node_stats", {}).get(server_id, {})
    if server_id == 1:
        st = get_server_stats()
        return {
            "online": True,
            "ram": st["ram"],
            "cpu": st["cpu"],
            "disk": st["disk"],
            "tx": st["tx"],
            "rx": st["rx"],
            "in_mbps": cached.get("in_mbps", "0.00 Mbps"),
            "out_mbps": cached.get("out_mbps", "0.00 Mbps"),
            "vnstat_day": cached.get("vnstat_day", "0.00 MiB"),
            "vnstat_mth": cached.get("vnstat_mth", st["rx"]),
        }
    if not cached:
        return {
            "online": True,
            "ram": "Siap",
            "cpu": "-",
            "disk": "-",
            "tx": "0.00 GB",
            "rx": "0.00 GB",
            "in_mbps": "0.00 Mbps",
            "out_mbps": "0.00 Mbps",
            "vnstat_day": "0.00 MiB",
            "vnstat_mth": "0.00 MiB"
        }
    return {
        "online": bool(cached.get("online", True)),
        "ram": cached.get("ram", "-"),
        "cpu": "-",
        "disk": cached.get("disk", "-"),
        "tx": f"{cached.get('tx_gb', 0.0):.2f} GB",
        "rx": f"{cached.get('rx_gb', 0.0):.2f} GB",
        "in_mbps": cached.get("in_mbps", "0.00 Mbps"),
        "out_mbps": cached.get("out_mbps", "0.00 Mbps"),
        "vnstat_day": cached.get("vnstat_day", "0.00 MiB"),
        "vnstat_mth": cached.get("vnstat_mth", "0.00 MiB"),
    }

_SYS_USERS = {"root", "sshd", "dropbear", "nobody", "daemon", "www-data"}

def _read_ipmap() -> dict[str, dict]:
    """Baca /run/ws_ssh_ipmap.json → {port_ws_lokal: {ip, ts}} (IP asli klien)."""
    try:
        with open("/run/ws_ssh_ipmap.json") as f:
            return json.load(f)
    except Exception:
        return {}


def _read_dropbear_auth_map(pids: set[str] | None = None) -> dict[str, tuple[str, str]]:
    """Baca log dropbear (file log + journal + auth.log/syslog) → {pid_dropbear: (user, remote_ip)}.

    Format: '[1379996] Dec 09 09:22:04 Password auth succeeded for 'user' from 1.2.3.4:5678'
    Kalau `pids` diisi, hanya PID kandidat yang dicari (grep) supaya tetap cepat.
    """
    pid_map: dict[str, tuple[str, str]] = {}
    ipmap = _read_ipmap()  # {port_ws_lokal: {ip, ts}} — sumber IP asli klien

    def resolve_ip(raw_ip: str, raw_port: str | None) -> str:
        # Journal mencatat peer dropbear = 127.0.0.1:<port_ws>. <port_ws> adalah
        # key di ipmap yang menyimpan IP asli klien (di-set ws-ssh saat meneruskan).
        ip = raw_ip.strip("[]")
        if ip in ("127.0.0.1", "::1") and raw_port and raw_port in ipmap:
            real = ipmap[raw_port].get("ip")
            if real:
                return real
        return ip

    pat = re.compile(
        r"(?:dropbear)?\[(\d+)\].*?(?:Password|Pubkey) auth succeeded for '([^']+)' from (\S+?)(?::(\d+))?\s*$"
    )

    # Sumber 0: file log dropbear. Di sini unit dropbear jalan -EF dengan
    # stdout/stderr ke /var/log/dropbear.log — journal-nya KOSONG, tanpa sumber
    # ini peta PID→user selalu kosong dan panel "User Online" melaporkan 0.
    # Kalau `pids` diberikan, grep hanya PID kandidat (log bisa puluhan MB).
    db_log = os.environ.get("DROPBEAR_LOG", "/var/log/dropbear.log")
    if os.path.exists(db_log):
        try:
            if pids:
                alt = "|".join(re.escape(p) for p in pids)
                cmd = ["grep", "-a", "-E", rf"\[({alt})\].*auth succeeded for", db_log]
            else:
                cmd = ["tail", "-n", "2000", db_log]
            out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=8)
            for ln in out.splitlines():
                m = pat.search(ln)
                if m:
                    pid_map[m.group(1)] = (m.group(2), resolve_ip(m.group(3), m.group(4)))
        except Exception:
            pass

    # Sumber 1: journalctl -u dropbear (dropbear unit log ke journal, bukan auth.log)
    # Format -o cat: "[290053] Nov 09 09:41:03 Password auth succeeded for 'u' from 1.2.3.4:5678"
    #   atau format syslog: "host dropbear[290053]: ..." — tangani keduanya.
    try:
        out = subprocess.check_output(
            ["journalctl", "-u", "dropbear", "-n", "300", "--no-pager", "-o", "cat"],
            text=True, stderr=subprocess.DEVNULL, timeout=5,
        )
        for ln in out.splitlines():
            m = pat.search(ln)
            if m:
                ip = resolve_ip(m.group(3), m.group(4))
                pid_map[m.group(1)] = (m.group(2), ip)
    except Exception:
        pass
    # Sumber 2 (fallback): auth.log / syslog
    for log_p in ("/var/log/auth.log", "/var/log/syslog"):
        if not os.path.exists(log_p):
            continue
        try:
            with open(log_p, "rb") as f:
                f.seek(0, os.SEEK_END)
                fsize = f.tell()
                f.seek(max(0, fsize - 120000), os.SEEK_SET)
                lines = f.read().decode("utf-8", errors="ignore").splitlines()[-1000:]
            for ln in lines:
                if "dropbear[" not in ln:
                    continue
                m = pat.search(ln)
                if m:
                    ip = resolve_ip(m.group(3), m.group(4))
                    pid_map[m.group(1)] = (m.group(2), ip)
        except Exception:
            pass
    return pid_map

def _read_ps_user_maps() -> tuple[dict[str, str], dict[str, list[str]]]:
    """ps -eo sekali → (pid→user VPN, ppid→[user anak]). Meniru installer.

    Menyelesaikan 'sshd: user [priv/net]' (proses milik root) dengan user tujuan."""
    pid_user_map: dict[str, str] = {}
    ppid_children_map: dict[str, list[str]] = {}
    try:
        out = subprocess.check_output(
            ["ps", "-eo", "pid=,ppid=,user:32=,args="], text=True, stderr=subprocess.DEVNULL, timeout=5
        )
        for pline in out.splitlines():
            parts = pline.strip().split(None, 3)
            if len(parts) < 3:
                continue
            p_id, pp_id, p_usr = parts[0], parts[1], parts[2].strip()
            # ps user:32 masih bisa berakhir '+' kalau >32 char (jarang) — tolak
            if p_usr.endswith("+"):
                p_usr = p_usr[:-1]
            p_args = parts[3] if len(parts) > 3 else ""
            resolved = ""
            if p_usr not in _SYS_USERS:
                resolved = p_usr
            else:
                m = re.search(r"sshd:\s*([a-zA-Z0-9_-]+)", p_args)
                if m and m.group(1) not in _SYS_USERS:
                    resolved = m.group(1)
            if resolved:
                pid_user_map[p_id] = resolved
                ppid_children_map.setdefault(pp_id, []).append(resolved)
    except Exception:
        pass
    return pid_user_map, ppid_children_map

_PID_USER_CACHE: dict[str, str] = {}


def get_ssh_active_sessions() -> dict[str, list[tuple[int, str]]]:
    """Sesi SSH/dropbear aktif → {username: [(pid, remote_ip)]}.

    Hanya menghitung PID yang punya koneksi TCP ESTABLISHED (baris ss -tnp),
    dan tiap PID dihitung SEKALI (dedupe) supaya 1 HP = 1 sesi, bukan berkali-
    kali karena PID kebetulan ada di auth-log + ps sekaligus.
    """
    result: dict[str, list[tuple[int, str]]] = {}
    db_map: dict[str, tuple[str, str]] = {}
    pid_user_map, ppid_children_map = _read_ps_user_maps()
    ipmap = _read_ipmap()  # baca sekali, dipakai berulang di loop

    # Cache PID→user antar-panggilan: baris auth bisa tergilas log (log 26MB,
    # rotasi harian) padahal sesinya masih hidup → tanpa cache user hilang dari
    # daftar online. Entri dibuang saat PID-nya sudah tak ada di /proc.
    global _PID_USER_CACHE
    _PID_USER_CACHE = {p: u for p, u in _PID_USER_CACHE.items() if os.path.exists(f"/proc/{p}")}

    def resolve_user(pid_str: str) -> str | None:
        # Prioritas: user VPN non-root > cache > user dari auth-log.
        u = pid_user_map.get(pid_str) or _PID_USER_CACHE.get(pid_str)
        if u and u not in _SYS_USERS:
            return u
        u2, _ip = db_map.get(pid_str, ("", ""))
        if u2 and u2 not in _SYS_USERS:
            return u2
        for child_u in ppid_children_map.get(pid_str, []):
            if child_u and child_u not in _SYS_USERS:
                return child_u
        return None

    try:
        out = subprocess.check_output(["ss", "-tnp"], text=True, stderr=subprocess.DEVNULL, timeout=5)
        # Pass 1: kumpulkan socket login dropbear (LOCAL port 90/109/143 =
        # listener dropbear yang menerima dari slowdns/ws-ssh). Koneksi outbound
        # user (tunnel/socks ke Google/Telegram) punya local port lain.
        cand: list[tuple[str, str, str]] = []
        for line in out.splitlines():
            if "ESTAB" not in line or "dropbear" not in line:
                continue
            parts = line.split()
            if len(parts) < 5:
                continue
            local_addr, peer_addr = parts[3], parts[4]
            m_local = re.search(r":(\d+)$", local_addr)
            if not m_local or m_local.group(1) not in ("90", "109", "143"):
                continue
            peer_ip = peer_addr.rsplit(":", 1)[0].strip("[]")
            peer_port = peer_addr.rsplit(":", 1)[-1]
            for pid_str in re.findall(r"pid=(\d+)", line):
                cand.append((pid_str, peer_ip, peer_port))

        # Pass 2: resolusi PID→user. Sesi tunneling (direct-tcpip, tanpa shell)
        # tak punya proses milik user, jadi log auth dropbear sumber utamanya.
        db_map.update(_read_dropbear_auth_map({p for p, _, _ in cand} or None))
        seen_pid: set[int] = set()
        for pid_str, peer_ip, peer_port in cand:
            u = resolve_user(pid_str)
            if not u:
                continue
            pid = int(pid_str)
            if pid in seen_pid:
                continue
            seen_pid.add(pid)
            # IP asli klien: peer dropbear = 127.0.0.1:<port_ws> → ipmap[<port_ws>]
            real = ipmap.get(peer_port, {}).get("ip")
            use_ip = real if real else peer_ip
            result.setdefault(u, []).append((pid, use_ip))
            _PID_USER_CACHE[pid_str] = u
    except Exception:
        pass

    for sid, node_map in _CLUSTER_ONLINE_CACHE.get("ssh_by_srv", {}).items():
        if not isinstance(node_map, dict):
            continue
        for uname, ip_list in node_map.items():
            existing_ips = {ip for _, ip in result.get(uname, [])}
            for ip in ip_list:
                if ip not in existing_ips:
                    result.setdefault(uname, []).append((0, ip))
    return result

# === FAST NON-BLOCKING LOG READER & MULTI-NODE COLLECTOR ===
_REFRESH_CLUSTER_LOCK = asyncio.Lock()
_REMOTE_MGR_UPLOADED: set[int] = set()

def get_xray_active_ips(window_seconds: int = 120) -> dict[str, set[str]]:
    active: dict[str, set[str]] = {}
    if os.path.exists(XRAY_ACCESS_LOG):
        now = datetime.datetime.now()
        try:
            with open(XRAY_ACCESS_LOG, "rb") as f:
                f.seek(0, os.SEEK_END)
                fsize = f.tell()
                # Jika file log > 15MB, pangkas otomatis agar tidak membebani RAM/Disk
                if fsize > 15 * 1024 * 1024:
                    f.seek(max(0, fsize - 200000), os.SEEK_SET)
                    tail_bytes = f.read()
                    try:
                        with open(XRAY_ACCESS_LOG, "wb") as wf:
                            wf.write(tail_bytes)
                    except Exception:
                        pass
                    lines = tail_bytes.decode("utf-8", errors="ignore").splitlines()[-1500:]
                else:
                    f.seek(max(0, fsize - 150000), os.SEEK_SET)
                    lines = f.read().decode("utf-8", errors="ignore").splitlines()[-1500:]

            for line in lines:
                if "email:" not in line:
                    continue
                m_time = re.match(r"^(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2})", line)
                # FAIL-CLOSED: baris access.log Xray itu multi-baris (timestamp hanya
                # di baris pertama request; baris lanjutan 'accepted' tak ber-timestamp).
                # Kalau baris tak ber-timestamp dan kita tetap menghitung, baris basi
                # ikut dihitung online → Xray 'notifikasi padahal offline'. Jadi wajib
                # ber-timestamp dan dalam window.
                if not m_time:
                    continue
                try:
                    log_dt = datetime.datetime.strptime(m_time.group(1), "%Y/%m/%d %H:%M:%S")
                    if abs((now - log_dt).total_seconds()) > window_seconds:
                        continue
                except Exception:
                    continue
                m_email = re.search(r"email:\s*([a-zA-Z0-9_-]+)", line)
                # IP client di 'accepted tcp:IP:port' / 'accepted udp:IP:port'.
                # 'from 127.0.0.1' selalu internal (haproxy/nginx), jangan dipakai.
                m_ip = re.search(r"accepted\s+tcp:([0-9a-fA-F\.:]+):\d+", line) or \
                       re.search(r"accepted\s+udp:([0-9a-fA-F\.:]+):\d+", line)
                if m_email and m_ip:
                    ip = m_ip.group(1).strip("[]")
                    if ip not in ("127.0.0.1", "::1", "0.0.0.0"):
                        active.setdefault(m_email.group(1), set()).add(ip)
        except Exception:
            pass

    for sid, node_map in _CLUSTER_ONLINE_CACHE.get("xray_by_srv", {}).items():
        if int(sid) == 1 or not isinstance(node_map, dict):
            continue
        for uname, ip_list in node_map.items():
            for ip in ip_list:
                active.setdefault(uname, set()).add(ip)
    return active


def get_xray_conn_counts(window_seconds: int = 120) -> dict[str, int]:
    """Jumlah koneksi nyata per username dari access.log dalam window.

    Xray single-process (tanpa PID per koneksi); jumlah koneksi accepted adalah
    proxy paling dekat untuk "jumlah sesi/PID" yang bisa diverifikasi dari log.
    """
    counts: dict[str, int] = {}
    if not os.path.exists(XRAY_ACCESS_LOG):
        return counts
    now = datetime.datetime.now()
    try:
        with open(XRAY_ACCESS_LOG, "rb") as f:
            f.seek(0, os.SEEK_END)
            fsize = f.tell()
            f.seek(max(0, fsize - 150000), os.SEEK_SET)
            lines = f.read().decode("utf-8", errors="ignore").splitlines()[-1500:]
    except Exception:
        return counts
    for line in lines:
        if "email:" not in line or "accepted" not in line:
            continue
        # FAIL-CLOSED (sama dgn get_xray_active_ips): baris multi-baris tanpa
        # timestamp wajib di-skip agar baris basi tidak terhitung sebagai
        # koneksi aktif → cegah notif Xray padahal offline.
        m_time = re.match(r"^(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2})", line)
        if not m_time:
            continue
        try:
            log_dt = datetime.datetime.strptime(m_time.group(1), "%Y/%m/%d %H:%M:%S")
            if abs((now - log_dt).total_seconds()) > window_seconds:
                continue
        except Exception:
            continue
        m_email = re.search(r"email:\s*([a-zA-Z0-9_-]+)", line)
        if m_email:
            counts[m_email.group(1)] = counts.get(m_email.group(1), 0) + 1
    return counts


XRAY_INBOUND_PORTS = {"10001", "10002", "10003", "10004", "10005", "10006", "10007", "10008", "10009"}


def _ip_prefix(ip: str) -> str:
    """Kunci identitas jaringan: IPv4 /16, IPv6 /64.

    Operator seluler memberi IP baru tiap reconnect (mis. 140.213.0.130 →
    140.213.20.109) — dihitung sebagai SATU perangkat supaya "1 HP" tidak
    tampil 17 IP. Trade-off: dua user beda HP di prefix operator sama dihitung
    satu; lebih baik kurang dari pada salah kunci akun.
    """
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    bits = 16 if addr.version == 4 else 64
    return str(ipaddress.ip_network(f"{ip}/{bits}", strict=False))


XRAY_API_ADDR = os.environ.get("XRAY_API_ADDR", "127.0.0.1:10085")
XRAY_ONLINE_WINDOW = 120  # detik: IP dianggap online bila lastSeen <= ini

_CLOUDFLARE_NETS = tuple(
    ipaddress.ip_network(n)
    for n in (
        "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22",
        "141.101.64.0/18", "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20",
        "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
        "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22", "2400:cb00::/32",
        "2606:4700::/32", "2803:f800::/32", "2405:b500::/32", "2405:8100::/32",
        "2a06:98c0::/29", "2c0f:f248::/32",
    )
)


def _decode_ip(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse IP, buka IPv4-mapped IPv6 (::ffff:1.2.3.4) dan buang %zone."""
    try:
        addr = ipaddress.ip_address(str(raw).split("%", 1)[0].strip("[]"))
    except ValueError:
        return None
    if addr.version == 6 and addr.ipv4_mapped:
        return addr.ipv4_mapped
    return addr


def normalize_client_ip(raw: str) -> tuple[str, str] | None:
    """(kunci_perangkat, ip_apa_adanya) dari IP klien, atau None kalau diabaikan.

    - loopback / unspecified → None
    - rentang Cloudflare (edge, bukan HP) → None
    - IPv4 → kunci /16 (operator seluler mengganti IP tiap koneksi, mis.
      175.158.221.177 → 175.158.221.194, tapi pool tetap sama)
    - IPv6 → kunci /64, dan IPv4-mapped dibuka jadi IPv4
    """
    addr = _decode_ip(raw)
    if addr is None or addr.is_loopback or addr.is_unspecified:
        return None
    for net in _CLOUDFLARE_NETS:
        if addr.version == net.version and addr in net:
            return None
    bits = 16 if addr.version == 4 else 64
    return str(ipaddress.ip_network(f"{addr}/{bits}", strict=False)), str(addr)


def get_xray_online_ips(window_seconds: int = XRAY_ONLINE_WINDOW) -> dict[str, dict] | None:
    """IP online per akun dari Xray Stats API (`statsonlineiplist -all`).

    Butuh `policy.levels."0".statsUserOnline: true` + api StatsService.
    Return {email: {"ips": set[str], "last": detik_sejak_terakhir}} atau None
    bila API tak bisa dipakai (pemanggil lalu fallback ke access.log).
    """
    try:
        out = subprocess.run(
            ["xray", "api", "statsonlineiplist", "-s", XRAY_API_ADDR, "-all"],
            capture_output=True, text=True, timeout=6,
        ).stdout
    except Exception:
        return None
    start = out.find("{")
    if start < 0:
        return None
    try:
        data = json.loads(out[start:])
    except Exception:
        return None
    now = int(time.time())
    result: dict[str, dict] = {}
    for user in data.get("users", []) or []:
        email = user.get("email")
        if not email:
            continue
        # key perangkat -> (age, ip_terbaru)
        per_dev: dict[str, tuple[int, str]] = {}
        entries: list[tuple[str, int]] = []
        last = None
        for item in user.get("ips", []) or []:
            seen = int(item.get("lastSeen", 0))
            age = now - seen
            if age < 0 or age > window_seconds:
                continue
            if last is None or age < last:
                last = age
            raw_ip = str(item.get("ip", ""))
            if raw_ip and raw_ip not in ("127.0.0.1", "::1"):
                entries.append((raw_ip, seen))
            norm = normalize_client_ip(raw_ip)
            if not norm:
                continue
            key, ip = norm
            cur = per_dev.get(key)
            if cur is None or age < cur[0]:
                per_dev[key] = (age, ip)
        if last is not None:
            result[email] = {
                "ips": {ip for _, ip in per_dev.values()},
                "count": len(per_dev),
                "last": last,
                "entries": sorted(entries, key=lambda x: x[1]),
            }
    return result


def get_xray_devices(window_seconds: int = 120) -> dict[str, dict]:
    """{email: {"ips": set[str], "count": int, "last": int}} — sumber tunggal
    untuk panel admin maupun menu user.

    Utama: Stats API (`statsonlineiplist`). Fallback: access.log jendela pendek.
    `count` = jumlah prefix jaringan unik (IPv4 /16, IPv6 /64) = jumlah perangkat.
    """
    api = get_xray_online_ips(window_seconds)
    if api is not None:
        return api
    out: dict[str, dict] = {}
    for email, data in get_xray_sessions(window_seconds).items():
        ips = data.get("ips_now") or data.get("ips") or set()
        out[email] = {
            "ips": set(ips),
            "count": len({_ip_prefix(ip) for ip in ips}),
            "last": data.get("last", 0),
        }
    return out


_ZIVPN_IPS_CACHE: dict = {"ts": 0.0, "ips": set()}


def get_zivpn_online_ips(ttl: int = 30) -> set[str]:
    """IP klien ZiVPN (UDP :5667) dari tabel conntrack — di-cache `ttl` detik.

    Tabel conntrack bisa puluhan ribu baris; parsing tiap render panel membuat
    bot terasa berat (dulu ~26s/cek). Sekarang dibaca sebagai bytes dengan
    pengecekan substring sederhana + cache.
    """
    now = time.time()
    if now - _ZIVPN_IPS_CACHE["ts"] < ttl:
        return set(_ZIVPN_IPS_CACHE["ips"])
    ips: set[str] = set()
    try:
        with open("/proc/net/nf_conntrack", "rb") as f:
            data = f.read()
        for line in data.splitlines():
            if b"dport=5667" not in line or b" udp " not in line:
                continue
            src = dst = None
            for tok in line.split():
                if tok.startswith(b"src="):
                    src = tok[4:]
                elif tok.startswith(b"dst="):
                    dst = tok[4:]
            if src and dst and src != dst and b" dport=5667" in line:
                try:
                    ips.add(src.decode())
                except Exception:
                    pass
    except Exception:
        return set()
    _ZIVPN_IPS_CACHE.update({"ts": now, "ips": ips})
    return set(ips)


def get_xray_sessions(window_seconds: int = 600, ip_window_seconds: int | None = None) -> dict[str, dict]:
    """{email: {"conns": int, "ips": set[str], "last": int}} untuk akun Xray.

    IP asli klien tak terlihat: nginx di depan xray, jadi access.log selalu
    `from 127.0.0.1:<port_nginx>`. Karena itu `conns` = jumlah koneksi yang
    MASIH hidup, dihitung dengan join `ss` (peer port nginx) ↔ port di
    access.log. `ips` hanya terisi kalau suatu saat xray menerima IP non-loopback.

    `ips` dikelompokkan per prefix jaringan (IPv4 /16, IPv6 /64) supaya IP
    seluler yang berganti tiap reconnect tetap dihitung 1 perangkat, dan
    default jendelanya sama dengan `window_seconds` agar IP user yang sedang
    idle tetap tampil.
    """
    if ip_window_seconds is None:
        ip_window_seconds = window_seconds
    port_email: dict[str, str] = {}
    # email -> {prefix_jaringan: (umur_detik, ip_terakhir)} — 10 menit (tampilan)
    groups: dict[str, dict[str, tuple[int, str]]] = {}
    # Sama, tapi hanya aktivitas 90 detik terakhir (dasar penegakan limit).
    groups_now: dict[str, dict[str, tuple[int, str]]] = {}
    seen: dict[str, int] = {}
    if not os.path.exists(XRAY_ACCESS_LOG):
        return {}
    now = datetime.datetime.now()
    try:
        with open(XRAY_ACCESS_LOG, "rb") as f:
            f.seek(0, os.SEEK_END)
            fsize = f.tell()
            f.seek(max(0, fsize - 2_000_000), os.SEEK_SET)
            lines = f.read().decode("utf-8", errors="ignore").splitlines()
    except Exception:
        return {}
    for line in lines:
        if "email:" not in line:
            continue
        m_time = re.match(r"^(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2})", line)
        if not m_time:
            continue
        try:
            log_dt = datetime.datetime.strptime(m_time.group(1), "%Y/%m/%d %H:%M:%S")
        except Exception:
            continue
        age = int((now - log_dt).total_seconds())
        if age < 0 or age > window_seconds:
            continue
        m_email = re.search(r"email:\s*([a-zA-Z0-9_-]+)", line)
        if not m_email:
            continue
        e = m_email.group(1)
        m_from = re.search(r"from\s+([0-9a-fA-F\.:]+):(\d+)", line)
        if m_from:
            port_email[m_from.group(2)] = e
            ip = m_from.group(1).strip("[]")
            if ip not in ("127.0.0.1", "::1", "0.0.0.0") and age <= ip_window_seconds:
                key = _ip_prefix(ip)
                cur = groups.setdefault(e, {}).get(key)
                if cur is None or age < cur[0]:
                    groups[e][key] = (age, ip)
                if age <= 90:
                    cur = groups_now.setdefault(e, {}).get(key)
                    if cur is None or age < cur[0]:
                        groups_now[e][key] = (age, ip)
        if age < seen.get(e, 10**9):
            seen[e] = age

    conns: dict[str, set[str]] = {}
    try:
        out = subprocess.check_output(["ss", "-tnp"], text=True, stderr=subprocess.DEVNULL, timeout=5)
        for line in out.splitlines():
            if "ESTAB" not in line:
                continue
            parts = line.split()
            if len(parts) < 5:
                continue
            m_local = re.search(r":(\d+)$", parts[3])
            m_peer = re.search(r":(\d+)$", parts[4])
            if not m_local or not m_peer or m_local.group(1) not in XRAY_INBOUND_PORTS:
                continue
            e = port_email.get(m_peer.group(1))
            if e:
                conns.setdefault(e, set()).add(m_peer.group(1))
    except Exception:
        pass

    return {
        e: {
            "conns": len(conns.get(e, ())),
            "ips": {ip for _, ip in groups.get(e, {}).values()},
            "ips_now": {ip for _, ip in groups_now.get(e, {}).values()},
            "last": seen.get(e, 0),
        }
        for e in seen
    }


def get_haproxy_client_ips(window_seconds: int = 120) -> dict[str, set[str]]:
    """IP HP asli user dari /var/log/nginx/realip.log.

    Jalur: HP → Cloudflare (meneruskan CF-Connecting-IP) → haproxy (TLS offload,
    L4) → nginx (real_ip_header CF-Connecting-IP → $remote_addr = IP asli).
    Format baris realip.log: '<ip> [<time_local>] "GET /path HTTP/1.1" <status> <UA>'
    """
    ips: set[str] = set()
    log_p = "/var/log/nginx/realip.log"
    if not os.path.exists(log_p):
        return {}
    try:
        from datetime import timedelta, timezone
        now_dt = datetime.datetime.now(timezone(timedelta(hours=7)))
        cutoff = now_dt - timedelta(seconds=window_seconds)
        with open(log_p, "rb") as f:
            f.seek(0, os.SEEK_END)
            fsize = f.tell()
            f.seek(max(0, fsize - 300000), os.SEEK_SET)
            lines = f.read().decode("utf-8", errors="ignore").splitlines()[-3000:]
        for ln in lines:
            # '<ip> [08/Nov/2026:22:12:13 +0700] "GET /trojan HTTP/1.1" 404 UA'
            # Ambil request endpoint VPN (/trojan|/vless|/vmess) — status apa pun.
            # WebSocket connect 101 cuma sekali; request berikutnya (health-check,
            # latency probe) tetap nulis log → IP asli user selalu terlihat.
            m_req = re.search(r'"(?:GET|POST|PUT|ACL) ([^ "]+) HTTP', ln)
            if not m_req:
                continue
            # Endpoint VPN = path "/" (ws-ssh). Scanner pakai /robots.txt,
            # /actuator/env, /.env, /.git/config dll.
            path = m_req.group(1)
            if path != "/":
                continue
            # Status 101 = WebSocket handshake sukses (koneksi VPN nyata).
            # Scanner datang dgn 400/499/404 (di-reject). Ini saringan utama.
            if '" 101 ' not in ln:
                continue
            ua = ""
            m_ua = re.search(r'HTTP/\d+\.\d+" \d{3} (.*)$', ln)
            if m_ua:
                ua = m_ua.group(1)
            if re.search(r"(Go-http-client|Infrawatch|SearchBot|scanner|bot|crawler|Spider|curl)", ua, re.I):
                continue
            m_time = re.search(r"\[(\d{2})/(\w{3})/(\d{4}):(\d{2}):(\d{2}):(\d{2}) [+-]\d{4}\]", ln)
            if m_time:
                try:
                    log_dt = datetime.datetime.strptime(
                        f"{m_time.group(1)} {m_time.group(2)} {m_time.group(3)} {m_time.group(4)}:{m_time.group(5)}:{m_time.group(6)}",
                        "%d %b %Y %H:%M:%S"
                    ).replace(tzinfo=timezone(timedelta(hours=7)))
                    if log_dt < cutoff or log_dt > now_dt:
                        continue
                except Exception:
                    pass
            # IP asli = kolom pertama
            m_ip = re.match(r"^([0-9a-fA-F\.:]+)\s+", ln)
            if m_ip:
                ip = m_ip.group(1)
                if ip not in ("127.0.0.1", "::1", "0.0.0.0"):
                    ips.add(ip)
    except Exception:
        pass
    return {"clients": ips}

async def collect_bandwidth_from_server(srv: dict) -> dict[str, int]:
    sid = int(srv["id"])
    if srv.get("is_local", 1) == 1:
        res = await asyncio.to_thread(
            subprocess.run,
            ["/usr/bin/python3", "/usr/local/bin/vpn-bw-manager.py", "collect"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=8
        )
        try:
            payload = json.loads(res.stdout.strip().splitlines()[-1])
            _CLUSTER_ONLINE_CACHE["ssh_by_srv"][sid] = payload.get("ssh_online", {})
            _CLUSTER_ONLINE_CACHE["xray_by_srv"][sid] = payload.get("xray_online", {})
            st = payload.get("sys_stats", {})
            st["online"] = True
            _CLUSTER_ONLINE_CACHE["node_stats"][sid] = st
            _CLUSTER_ONLINE_CACHE["ts"] = time.time()
            return payload.get("accounts", {})
        except Exception:
            return {}
    else:
        # Upload vpn-bw-manager.py hanya sekali saat pertama kali konek (hemat waktu SSH)
        upload_prefix = ""
        if sid not in _REMOTE_MGR_UPLOADED and os.path.exists("/usr/local/bin/vpn-bw-manager.py"):
            with open("/usr/local/bin/vpn-bw-manager.py", "rb") as f:
                b64_mgr = base64.b64encode(f.read()).decode("ascii")
            upload_prefix = (
                f"echo '{b64_mgr}' | base64 -d > /usr/local/bin/vpn-bw-manager.py && "
                "chmod +x /usr/local/bin/vpn-bw-manager.py; "
            )

        remote_cmd = upload_prefix + "python3 /usr/local/bin/vpn-bw-manager.py collect"
        ok, out = await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, remote_cmd, 8)
        if not ok or not out:
            _REMOTE_MGR_UPLOADED.discard(sid)
            prev_st = _CLUSTER_ONLINE_CACHE.get("node_stats", {}).get(sid, {})
            prev_st["online"] = False
            prev_st["in_mbps"] = "0.00 Mbps"
            prev_st["out_mbps"] = "0.00 Mbps"
            _CLUSTER_ONLINE_CACHE["node_stats"][sid] = prev_st
            return {}
        try:
            _REMOTE_MGR_UPLOADED.add(sid)
            payload = json.loads(out.strip().splitlines()[-1])
            _CLUSTER_ONLINE_CACHE["ssh_by_srv"][sid] = payload.get("ssh_online", {})
            _CLUSTER_ONLINE_CACHE["xray_by_srv"][sid] = payload.get("xray_online", {})
            st = payload.get("sys_stats", {})
            st["online"] = True
            _CLUSTER_ONLINE_CACHE["node_stats"][sid] = st
            _CLUSTER_ONLINE_CACHE["ts"] = time.time()
            return payload.get("accounts", {})
        except Exception:
            _REMOTE_MGR_UPLOADED.discard(sid)
            return {}

async def refresh_all_servers_live_stats(force: bool = False):
    if _REFRESH_CLUSTER_LOCK.locked():
        return
    now_t = time.time()
    if not force and (now_t - float(_CLUSTER_ONLINE_CACHE.get("ts", 0))) < 10.0 and _CLUSTER_ONLINE_CACHE.get("node_stats"):
        return

    async with _REFRESH_CLUSTER_LOCK:
        servers = await get_servers_with_usage(only_active=False)
        if not servers:
            return

        async def _poll_one(s: dict):
            sid = int(s["id"])
            deltas = await collect_bandwidth_from_server(s)
            if deltas:
                try:
                    async with aiosqlite.connect(DB_PATH, timeout=10) as db:
                        for uname, add_b in deltas.items():
                            if int(add_b or 0) > 0:
                                await db.execute(
                                    "UPDATE accounts SET used_bytes = COALESCE(used_bytes, 0) + ? WHERE username = ? AND COALESCE(server_id, 1) = ?",
                                    (int(add_b), uname, sid)
                                )
                        await db.commit()
                except Exception as e:
                    print(f"[BW DB UPDATE ERROR] {e}")

        await asyncio.gather(*[_poll_one(s) for s in servers if int(s.get("is_active", 1)) == 1 or int(s.get("is_local", 0)) == 1])
        _CLUSTER_ONLINE_CACHE["ts"] = time.time()

# === SMART LOAD-BALANCER ENGINE ===
def rank_servers_by_health(servers: list[dict], sort_list: bool = False) -> list[dict]:
    if not servers:
        return []
    enriched = []
    best_sid = None
    best_score = -1

    for s in servers:
        sc = dict(s)
        sid = int(sc.get("id") or 1)
        nstat = get_cluster_node_stats(sid)
        is_online = bool(nstat.get("online", True))
        used_u = int(sc.get("used_users") or 0)
        max_u = int(sc.get("max_users") or 0)

        if not is_online:
            score = 0
            has_slot = False
        elif max_u > 0 and used_u >= max_u:
            score = 5
            has_slot = False
        else:
            has_slot = True
            cap_ratio = (used_u / max_u) if max_u > 0 else min(1.0, used_u / 80.0)
            ram_ratio = 0.25
            m_ram = re.search(r"\((\d+(?:\.\d+)?)%\)", str(nstat.get("ram") or ""))
            if m_ram:
                try:
                    ram_ratio = float(m_ram.group(1)) / 100.0
                except Exception:
                    pass
            score = max(10, min(100, int(100 - (cap_ratio * 65.0) - (ram_ratio * 25.0))))

        sc["health_score"] = score
        sc["has_slot"] = has_slot
        sc["is_recommended"] = False
        enriched.append(sc)

        if has_slot and score > best_score:
            best_score = score
            best_sid = sid

    for sc in enriched:
        if best_sid is not None and int(sc["id"]) == best_sid:
            sc["is_recommended"] = True

    if sort_list:
        enriched.sort(key=lambda x: (1 if x.get("has_slot") else 0, x.get("health_score", 0)), reverse=True)
    return enriched

# === ENGINE PORTABLE BACKUP & RESTORE (WAL-SAFE, SUPPORT .SH & .DB, AUTO-RESYNC) ===
def _create_clean_sqlite_snapshot_bytes() -> bytes:
    import sqlite3
    snap_path = "/tmp/vpn_bot_snap_clean.db"
    for ext in ("", "-wal", "-shm"):
        if os.path.exists(snap_path + ext):
            try:
                os.remove(snap_path + ext)
            except Exception:
                pass

    src = sqlite3.connect(DB_PATH, timeout=30)
    try:
        src.execute("PRAGMA wal_checkpoint(PASSIVE);")
    except Exception:
        pass
    dst = sqlite3.connect(snap_path, timeout=30)
    src.backup(dst)
    dst.execute("PRAGMA journal_mode=DELETE;")
    dst.commit()
    dst.close()
    src.close()

    with open(snap_path, "rb") as f:
        data = f.read()
    for ext in ("", "-wal", "-shm"):
        if os.path.exists(snap_path + ext):
            try:
                os.remove(snap_path + ext)
            except Exception:
                pass
    return data

def _generate_portable_backup_sh_sync() -> str:
    import sqlite3
    out_sh = "/root/backup-data-vpn.sh"
    db_bytes = _create_clean_sqlite_snapshot_bytes()
    db_b64 = base64.b64encode(db_bytes).decode("ascii")

    env_path = "/root/tgbot-vpn/.env"
    env_b64 = ""
    if os.path.exists(env_path):
        try:
            with open(env_path, "rb") as ef:
                env_b64 = base64.b64encode(ef.read()).decode("ascii")
        except Exception:
            pass

    banner_path = "/root/tgbot-vpn/welcome_banner.jpg"
    banner_b64 = ""
    if os.path.exists(banner_path) and os.path.getsize(banner_path) > 0:
        try:
            with open(banner_path, "rb") as bf:
                banner_b64 = base64.b64encode(bf.read()).decode("ascii")
        except Exception:
            pass

    conn = sqlite3.connect(DB_PATH, timeout=15)
    cur = conn.cursor()
    try:
        u_cnt = cur.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        ssh_cnt = cur.execute("SELECT COUNT(*) FROM accounts WHERE acc_type = 'ssh'").fetchone()[0]
        xray_cnt = cur.execute("SELECT COUNT(*) FROM accounts WHERE acc_type != 'ssh'").fetchone()[0]
        srv_cnt = cur.execute("SELECT COUNT(*) FROM servers").fetchone()[0]
    except Exception:
        u_cnt, ssh_cnt, xray_cnt, srv_cnt = 0, 0, 0, 1
    conn.close()

    ts_str = now_wib().strftime("%Y-%m-%d %H:%M:%S WIB")

    lines = [
        "#!/usr/bin/env bash",
        "# ======================================================================",
        "# PORTABLE BACKUP & AUTO-RESTORE DATA VPN BOT",
        f"# Waktu Backup : {ts_str}",
        f"# Statistik    : {u_cnt} Users | {ssh_cnt} SSH | {xray_cnt} Xray | {srv_cnt} Server",
        "# Cara Pakai   : bash /root/backup-data-vpn.sh (atau upload ke Bot)",
        "# ======================================================================",
        "set -e",
        "",
        "mkdir -p /root/tgbot-vpn",
        "systemctl stop tgbot-vpn 2>/dev/null || true",
        "rm -f /root/tgbot-vpn/vpn_bot.db-wal /root/tgbot-vpn/vpn_bot.db-shm",
        "",
        "# === BEGIN_SQLITE_DB_B64 ===",
        f'DB_B64="{db_b64}"',
        "# === END_SQLITE_DB_B64 ===",
        f'ENV_B64="{env_b64}"',
        f'BANNER_B64="{banner_b64}"',
        "",
        'echo "$DB_B64" | base64 -d > /root/tgbot-vpn/vpn_bot.db',
        'if [[ -n "$ENV_B64" && ! -f /root/tgbot-vpn/.env ]]; then',
        '    echo "$ENV_B64" | base64 -d > /root/tgbot-vpn/.env',
        "fi",
        'if [[ -n "$BANNER_B64" ]]; then',
        '    echo "$BANNER_B64" | base64 -d > /root/tgbot-vpn/welcome_banner.jpg',
        "fi",
        "",
        "PY_BIN=\"/root/tgbot-vpn/venv/bin/python\"",
        "if [[ ! -x \"$PY_BIN\" ]]; then PY_BIN=\"python3\"; fi",
        "",
        "\"$PY_BIN\" - << 'EOF_RESTORE_RUNNER'",
        "import asyncio, os, sqlite3, subprocess, sys",
        "sys.path.insert(0, '/root/tgbot-vpn')",
        "conn = sqlite3.connect('/root/tgbot-vpn/vpn_bot.db', timeout=20)",
        "conn.execute('PRAGMA journal_mode=WAL;')",
        "conn.commit()",
        "conn.close()",
        "try:",
        "    from .db import init_db",
        "    from .system_manager import sync_all_accounts_after_restore",
        "    async def _run():",
        "        await init_db()",
        "        await sync_all_accounts_after_restore()",
        "    asyncio.run(_run())",
        "except Exception as e:",
        "    print(f'[RESTORE SYNC INFO] {e}')",
        "EOF_RESTORE_RUNNER",
        "",
        "systemctl restart xray 2>/dev/null || true",
        "systemctl restart tgbot-vpn 2>/dev/null || true",
        f'echo "✅ Restore Data VPN Selesai! ({u_cnt} User, {ssh_cnt} SSH, {xray_cnt} Xray)"',
        ""
    ]
    with open(out_sh, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    os.chmod(out_sh, 0o755)
    return out_sh

async def generate_portable_backup_sh() -> str:
    return await asyncio.to_thread(_generate_portable_backup_sh_sync)

async def sync_all_accounts_after_restore() -> dict:
    async with aiosqlite.connect(DB_PATH, timeout=20) as db:
        async with db.execute(
            "SELECT username, password_or_uuid, COALESCE(is_locked, 0), COALESCE(server_id, 1), COALESCE(speed_mbps, 0) FROM accounts WHERE acc_type = 'ssh'"
        ) as cur:
            ssh_rows = await cur.fetchall()

    servers = await get_servers_with_usage(only_active=False)
    srv_map = {int(s["id"]): s for s in servers}

    # 1. Buat ulang akun SSH di Server Utama & Node
    ssh_by_srv: dict[int, list] = {}
    for uname, pwd_str, is_locked, sid, spd in ssh_rows:
        ssh_by_srv.setdefault(int(sid or 1), []).append((uname, pwd_str, int(is_locked or 0), int(spd or 0)))

    for sid, acc_list in ssh_by_srv.items():
        srv = srv_map.get(sid)
        is_local = (not srv) or int(srv.get("is_local", 0)) == 1 or sid == 1
        cmds = []
        for uname, pwd_str, is_locked, _ in acc_list:
            safe_u = re.sub(r"[^a-zA-Z0-9_-]", "", str(uname))
            if not safe_u:
                continue
            p_b64 = base64.b64encode(f"{safe_u}:{pwd_str}".encode("utf-8")).decode("ascii")
            cmds.append(
                f"id -u {safe_u} >/dev/null 2>&1 || useradd -M -N -s /bin/false {safe_u}; "
                f"echo '{p_b64}' | base64 -d | chpasswd; "
                + (f"usermod -L {safe_u} 2>/dev/null || true" if is_locked == 1 else f"usermod -U {safe_u} 2>/dev/null || true")
            )
        if not cmds:
            continue
        full_sh = " ; ".join(cmds)
        if is_local:
            await asyncio.to_thread(subprocess.run, ["bash", "-c", full_sh], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            await sync_ssh_bw_rules_on_server(1)
        elif srv and int(srv.get("is_active", 1)) == 1:
            await asyncio.to_thread(_run_remote_ssh_detail_sync, srv, full_sh, 30)
            await sync_ssh_bw_rules_on_server(sid)

    # 2. Sinkronkan ulang seluruh akun Xray (VLESS, VMess, Trojan) ke semua server
    await sync_xray_clients()
    return {"ssh_synced": len(ssh_rows)}

def _extract_sqlite_bytes_from_file(file_path: str) -> tuple[bytes | None, bytes | None, str]:
    with open(file_path, "rb") as f:
        raw = f.read()

    if not raw:
        return None, None, "File kosong (0 bytes)."

    # 1. Jika file yang diupload adalah file SQLite mentah (.db / .sqlite)
    if raw.startswith(b"SQLite format 3\x00"):
        return raw, None, ""

    text = raw.decode("utf-8", errors="ignore")
    banner_bytes = None

    m_ban = re.search(r'BANNER_B64=["\']([A-Za-z0-9+/=\s]+)["\']', text)
    if m_ban:
        b_clean = re.sub(r"\s+", "", m_ban.group(1))
        if b_clean:
            try:
                banner_bytes = base64.b64decode(b_clean)
            except Exception:
                banner_bytes = None

    # 2. Cari variabel DB_B64="..." atau heredoc base64 di dalam backup-data-vpn.sh
    candidates: list[str] = []
    for pat in (
        r'DB_B64=["\']([A-Za-z0-9+/=\s]{60,})["\']',
        r'SQLITE_B64=["\']([A-Za-z0-9+/=\s]{60,})["\']',
        r'BACKUP_DB_B64=["\']([A-Za-z0-9+/=\s]{60,})["\']',
        r'(U1FMaXRlIGZvcm1hdCAz[A-Za-z0-9+/=\s]{60,})',
    ):
        for m in re.finditer(pat, text):
            candidates.append(m.group(1))

    for cand in candidates:
        c_clean = re.sub(r"\s+", "", cand)
        try:
            decoded = base64.b64decode(c_clean)
            if decoded.startswith(b"SQLite format 3\x00"):
                return decoded, banner_bytes, ""
        except Exception:
            continue

    # 3. Fallback jika file .sh menggunakan perintah bash/sqlite3 langsung tanpa variabel DB_B64
    if "sqlite3" in text or "vpn_bot.db" in text or "INSERT" in text:
        return b"__LEGACY_SH__", banner_bytes, ""

    return None, None, "Format file tidak dikenali. Pastikan Anda mengirim file backup-data-vpn.sh atau vpn_bot.db yang valid."

def _apply_sqlite_restore_sync(db_bytes: bytes, uploaded_sh_path: str = "", banner_bytes: bytes | None = None) -> dict:
    import sqlite3
    import shutil

    if banner_bytes:
        try:
            with open("/root/tgbot-vpn/welcome_banner.jpg", "wb") as bf:
                bf.write(banner_bytes)
        except Exception:
            pass

    if db_bytes == b"__LEGACY_SH__" and uploaded_sh_path:
        # Eksekusi bagian restore dari script lama tanpa mematikan proses bot yang sedang berjalan
        with open(uploaded_sh_path, "r", encoding="utf-8", errors="ignore") as sf:
            sh_lines = sf.readlines()
        safe_lines = [
            ln for ln in sh_lines
            if "systemctl" not in ln and "pkill" not in ln and "EOF_RESTORE_RUNNER" not in ln
        ]
        tmp_sh = "/tmp/run_legacy_restore.sh"
        with open(tmp_sh, "w", encoding="utf-8") as wf:
            wf.write("".join(safe_lines))
        for ext in ("-wal", "-shm"):
            if os.path.exists(DB_PATH + ext):
                try:
                    os.remove(DB_PATH + ext)
                except Exception:
                    pass
        subprocess.run(["bash", tmp_sh], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        try:
            os.remove(tmp_sh)
        except Exception:
            pass
    else:
        tmp_restore = "/tmp/vpn_restore_incoming.db"
        for ext in ("", "-wal", "-shm"):
            if os.path.exists(tmp_restore + ext):
                try:
                    os.remove(tmp_restore + ext)
                except Exception:
                    pass
        with open(tmp_restore, "wb") as f:
            f.write(db_bytes)

        # Validasi keutuhan file SQLite sebelum ditimpakan
        chk_conn = sqlite3.connect(tmp_restore, timeout=15)
        res_chk = chk_conn.execute("PRAGMA integrity_check;").fetchone()
        if not res_chk or str(res_chk[0]).lower() != "ok":
            chk_conn.close()
            raise ValueError(f"File database rusak (integrity_check: {res_chk})")

        # Salin secara aman menggunakan SQLite Online Backup API ke DB_PATH (100% aman untuk mode WAL)
        try:
            dst_conn = sqlite3.connect(DB_PATH, timeout=30)
            chk_conn.backup(dst_conn)
            dst_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            dst_conn.commit()
            dst_conn.close()
            chk_conn.close()
        except Exception:
            chk_conn.close()
            for ext in ("-wal", "-shm"):
                if os.path.exists(DB_PATH + ext):
                    try:
                        os.remove(DB_PATH + ext)
                    except Exception:
                        pass
            shutil.copy2(tmp_restore, DB_PATH)

        for ext in ("", "-wal", "-shm"):
            if os.path.exists(tmp_restore + ext):
                try:
                    os.remove(tmp_restore + ext)
                except Exception:
                    pass

    # Hitung statistik hasil restore
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("UPDATE users SET custom_quota = -1 WHERE custom_quota IS NULL;")
    conn.commit()
    cur = conn.cursor()
    u_cnt = cur.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    ssh_cnt = cur.execute("SELECT COUNT(*) FROM accounts WHERE acc_type = 'ssh'").fetchone()[0]
    xray_cnt = cur.execute("SELECT COUNT(*) FROM accounts WHERE acc_type != 'ssh'").fetchone()[0]
    srv_cnt = cur.execute("SELECT COUNT(*) FROM servers").fetchone()[0]
    conn.close()

    return {
        "users": u_cnt,
        "ssh": ssh_cnt,
        "xray": xray_cnt,
        "servers": srv_cnt,
    }

async def restore_from_backup_file(file_path: str) -> dict:
    db_bytes, banner_bytes, err_msg = await asyncio.to_thread(_extract_sqlite_bytes_from_file, file_path)
    if not db_bytes:
        return {"ok": False, "error": err_msg}

    try:
        from .db import init_db
        stats = await asyncio.to_thread(_apply_sqlite_restore_sync, db_bytes, file_path, banner_bytes)
        await init_db()
        await sync_all_accounts_after_restore()
        await generate_portable_backup_sh()
        return {"ok": True, **stats}
    except Exception as e:
        return {"ok": False, "error": str(e)}