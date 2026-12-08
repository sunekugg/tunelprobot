"""Warna tombol inline bot (Telegram ButtonStyle).

Satu tempat untuk semua keyboard: style ditempel otomatis saat
InlineKeyboardMarkup dibuat, jadi tidak perlu mengubah ratusan tombol.

Import modul ini sekali di awal bot/main.py:
    import bot.button_style  # noqa: F401  (mengaktifkan warna tombol)

Aturan konsisten untuk seluruh bot:
  primary (biru)  : aksi utama / lanjut — Buat akun (SSH/ZiVPN/Trojan/VLESS/
                    VMess), pilih server, pilih durasi, pilih limit IP,
                    konfirmasi, simpan, kelola & pengaturan admin
  success (hijau) : info & positif — Akun Saya, Info Server, Referral,
                    Wildcard, Sub Convert, Cek Status Bug, Cek Online,
                    Statistik, Log, Unlock/Reset limit
  danger  (merah) : hapus & admin — Hapus Akun, Panel Administrator,
                    purge, kick, blokir
  default         : navigasi netral — Kembali, Batal, Tutup
"""
from __future__ import annotations

import re

from aiogram.enums import ButtonStyle
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

# navigasi netral: biarkan warna default Telegram
_NEUTRAL_CB = re.compile(
    r"^(menu_main|menu_admin|close_|cancel_fsm|back$|.*_back$|back_)", re.I
)
_DANGER_CB = re.compile(
    r"(^|_)(del|delete|purge|remove|kick|ban|blokir)(_|$)|^delete_menu$|^admin_panel$|hapus",
    re.I,
)
_SUCCESS_CB = re.compile(
    r"stat|online|log|unlock|reset_all_limits|server_info|health|check|info", re.I
)

# pengecualian eksplisit (callback yang tak cocok pola umum)
_FORCE_SUCCESS_CB = {
    "my_accounts", "ref_menu", "user_wildcard_list", "ext_bug_start",
    "bug_checker_start", "server_info", "sub_menu", "adm_online",
}
_FORCE_DANGER_CB = {"delete_menu", "admin_panel", "adm_purge_menu", "adm_del_all_ask"}

_NEUTRAL_TEXT = re.compile(r"^\s*(⬅️|❌)?\s*(Kembali|Batal|Tutup|Cancel|Back)\b", re.I)
_DANGER_TEXT = re.compile(r"Hapus|Panel Administrator|Blokir|Ban\b|Kick", re.I)
_SUCCESS_TEXT = re.compile(
    r"Akun Saya|Data Pemakaian|Info Server|Referral|Wildcard|Sub Convert|"
    r"Cek Status Bug|Cek User Online|Statistik|Log|Unlock|Reset Limit",
    re.I,
)


def _style_from_cb(cb: str) -> ButtonStyle | None:
    if cb in _FORCE_DANGER_CB:
        return ButtonStyle.DANGER
    if _NEUTRAL_CB.search(cb):
        return None
    if cb in _FORCE_SUCCESS_CB or _SUCCESS_CB.search(cb):
        return ButtonStyle.SUCCESS
    if _DANGER_CB.search(cb):
        return ButtonStyle.DANGER
    # default: aksi utama / lanjut (buat akun, pilih server, durasi, konfirmasi…)
    return ButtonStyle.PRIMARY


def style_for_button(btn: InlineKeyboardButton) -> ButtonStyle | None:
    """Tentukan warna tombol; None = biarkan default Telegram."""
    if btn.style:  # sudah di-set manual oleh pemanggil
        return btn.style
    cb = (btn.callback_data or "").strip()
    if cb:
        return _style_from_cb(cb)
    text = btn.text or ""
    if _NEUTRAL_TEXT.match(text):
        return None
    if _DANGER_TEXT.search(text):
        return ButtonStyle.DANGER
    if _SUCCESS_TEXT.search(text):
        return ButtonStyle.SUCCESS
    return ButtonStyle.PRIMARY


def _apply_styles(self: InlineKeyboardMarkup) -> None:
    for row in self.inline_keyboard:
        for btn in row:
            style = style_for_button(btn)
            if style:
                btn.style = style


def install() -> None:
    """Pasang hook ke InlineKeyboardMarkup (idempoten)."""
    if getattr(InlineKeyboardMarkup, "_btn_style_installed", False):
        return
    _prev = getattr(InlineKeyboardMarkup, "model_post_init", None)

    def model_post_init(self, __context) -> None:  # type: ignore[override]
        if _prev:
            _prev(self, __context)
        _apply_styles(self)

    InlineKeyboardMarkup.model_post_init = model_post_init
    InlineKeyboardMarkup._btn_style_installed = True


install()
