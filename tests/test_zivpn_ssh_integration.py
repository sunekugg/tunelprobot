"""Uji integrasi: akun SSH otomatis jadi password ZiVPN (add saat buat, hapus saat delete)."""
import asyncio
import json
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from bot.system_manager import create_ssh_on_server, delete_ssh_on_server

CFG = "/etc/zivpn/config.json"
USER1 = "sunek-vztest1"   # pakai tanda hubung seperti username asli
PASS = "Pass12345"


def cfg_list():
    return json.load(open(CFG))["auth"]["config"]


async def main():
    # bersihkan sisa
    await delete_ssh_on_server(1, USER1)
    assert USER1 not in cfg_list(), "sisa password belum bersih"

    ok = await create_ssh_on_server(1, USER1, PASS)
    assert ok, "gagal membuat user SSH"
    lst = cfg_list()
    print("setelah create:", lst)
    assert USER1 in lst, lst
    assert "zivpn" in lst

    await delete_ssh_on_server(1, USER1)
    lst = cfg_list()
    print("setelah delete:", lst)
    assert USER1 not in lst, lst
    assert "zivpn" in lst, "array tidak boleh kosong"

    # hapus semua password sampai kosong -> harus tetap ada 'zivpn'
    tmp = {"listen": ":5667", "cert": "/etc/zivpn/zivpn.crt",
           "key": "/etc/zivpn/zivpn.key", "obfs": "zivpn",
           "auth": {"mode": "passwords", "config": [USER1]}}
    json.dump(tmp, open(CFG, "w"), indent=2)
    await delete_ssh_on_server(1, USER1)
    lst = cfg_list()
    print("array kosong dipaksa:", lst)
    assert lst == ["zivpn"], lst

    # kembalikan entry default yang sudah ada sebelumnya
    cur = json.load(open(CFG))
    for extra in ("sunek1234",):
        if extra not in cur["auth"]["config"]:
            cur["auth"]["config"].append(extra)
    json.dump(cur, open(CFG, "w"), indent=2)
    subprocess.run(["systemctl", "restart", "zivpn"], stdout=subprocess.DEVNULL)
    print("OK: integrasi ZiVPN ↔ akun SSH (add/hapus, minimal 'zivpn')")


asyncio.run(main())
