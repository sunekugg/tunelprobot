import os
import re
import shutil
import datetime
from dotenv import load_dotenv

load_dotenv()  # cwd .env (dev)
# Lokasi config produksi tunnel-bot (/etc/tunnel-bot/config.env)
_ENV_PATHS = ["/etc/tunnel-bot/config.env", os.path.expanduser("~/.tunnel-bot.env")]
for _p in _ENV_PATHS:
    if os.path.exists(_p):
        load_dotenv(_p, override=False)
        break

BOT_TOKEN = os.getenv("BOT_TOKEN", os.getenv("TOKEN", "")).strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0").strip() or 0)
# Daftar admin tambahan (dipisah koma) selain ADMIN_ID master
ADMIN_IDS = [int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()]
# File config yang dipakai proses ini (untuk panel ganti bot)
ENV_PATH = next((p for p in _ENV_PATHS if os.path.exists(p)), _ENV_PATHS[0])
# Format token BotFather: <bot_id>:<secret>
TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{20,}$")


def upsert_env(updates: dict, path: str | None = None) -> str | None:
    """Tulis/perbarui KEY=VALUE di file env. Backup dulu, tulis atomik (chmod 600).

    Return path backup (None bila file belum ada).
    """
    path = path or ENV_PATH
    bak = None
    lines: list[str] = []
    if os.path.exists(path):
        bak = f"{path}.bak-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(path, bak)
        with open(path, encoding="utf-8", errors="ignore") as f:
            lines = f.read().splitlines()
    out, seen = [], set()
    for ln in lines:
        k = ln.split("=", 1)[0].strip()
        if "=" in ln and not ln.lstrip().startswith("#") and k in updates:
            out.append(f"{k}={updates[k]}")
            seen.add(k)
        else:
            out.append(ln)
    out += [f"{k}={v}" for k, v in updates.items() if k not in seen]
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(out).rstrip("\n") + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return bak


DOMAIN = os.getenv("DOMAIN", "localhost").strip()
# Prefix otomatis username akun (misal "sunek-"); kosongkan untuk nonaktif
USERNAME_PREFIX = os.getenv("PREFIKS_USERNAME", "sunek-").strip()

def apply_prefix(name: str) -> str:
    """Tambahkan USERNAME_PREFIX bila belum ada. Contoh: user -> sunek-user."""
    if not USERNAME_PREFIX or name.startswith(USERNAME_PREFIX):
        return name
    return USERNAME_PREFIX + name
DB_PATH = os.getenv("DB_PATH", "/root/tgbot-vpn/vpn_bot.db")
XRAY_CONFIG = os.getenv("XRAY_CONFIG", "/usr/local/etc/xray/config.json")
XRAY_ACCESS_LOG = os.getenv("XRAY_ACCESS_LOG", "/var/log/xray/access.log")
AUTO_BACKUP_SH = "/root/backup-data-vpn.sh"

WIB_TZ = datetime.timezone(datetime.timedelta(hours=7))

def now_wib() -> datetime.datetime:
    return datetime.datetime.now(WIB_TZ).replace(tzinfo=None)

RESERVED_USERNAMES = {
    "root", "admin", "ubuntu", "debian", "daemon", "bin", "sys", "sync",
    "games", "man", "lp", "mail", "news", "uucp", "proxy", "www-data",
    "backup", "list", "irc", "gnats", "nobody", "systemd-network",
    "systemd-resolve", "syslog", "messagebus", "uuidd", "sshd", "haproxy",
    "dropbear", "squid", "xray", "postgres", "mysql", "test"
}