"""Self-check deteksi user SSH online (tanpa framework, tanpa jaringan).

Jalankan dari /opt/tunnel-bot: python3 tests/test_online_ssh_detect.py
Regresi: panel "User Online" dulu selalu 0 karena peta PID→user dibaca dari
journal (kosong), bukan dari /var/log/dropbear.log.
"""
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

_log = tempfile.mktemp(prefix="dropbear-", suffix=".log")
with open(_log, "w") as f:
    f.write("[111] Dec 09 09:22:04 Password auth succeeded for 'budi' from 127.0.0.1:37770\n")
    f.write("[111] Dec 09 09:23:00 Exit before auth: Exited normally\n")
    f.write("[222] Dec 09 09:24:10 Password auth succeeded for 'siti' from 10.1.2.3:4444\n")
os.environ["DROPBEAR_LOG"] = _log

from bot.system_manager import _read_dropbear_auth_map  # noqa: E402

m = _read_dropbear_auth_map({"111", "222", "999"})
assert m.get("111", ("", ""))[0] == "budi", m
assert m.get("222", ("", ""))[0] == "siti", m
assert "999" not in m, m

# Tanpa daftar PID: fallback tail tetap menghasilkan peta (dipakai notifier).
m2 = _read_dropbear_auth_map()
assert m2["111"][0] == "budi" and m2["222"][0] == "siti", m2

os.unlink(_log)
print("OK: dropbear log → {pid: user} terbaca (filter PID & mode tail)")
