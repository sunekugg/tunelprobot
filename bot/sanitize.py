"""Sanitizer teks kustom admin untuk parse_mode=HTML Telegram.

Teks yang diketik admin bebas (kutipan, <, >, &, tag tak seimbang) tidak
boleh membuat "can't parse entities". Tag Telegram yang valid dibiarkan,
sisanya di-escape supaya tampil apa adanya.
"""
from __future__ import annotations

import re

ALLOWED_TAGS = {
    "b", "strong", "i", "em", "u", "ins", "s", "strike", "del",
    "code", "pre", "blockquote", "tg-spoiler",
}

_TAG_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9-]*)((?:\"[^\"]*\"|[^<>])*)>")
_AMP_RE = re.compile(r"&(?!(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]{1,31});)")
_LINK_RE = re.compile(r"^\s*href\s*=\s*\"(?:https?://|tg://|mailto:)", re.I)
_QUOTE_LINE_RE = re.compile(r"^[ \t]*(?:>|&gt;)[ \t]?(.*)$")


def _md_blockquote(text: str) -> str:
    """Ubah penanda kutip ala Markdown (baris diawali ">") jadi <blockquote>."""
    out: list[str] = []
    buf: list[str] = []

    def _flush() -> None:
        if buf:
            out.append("<blockquote>" + "\n".join(buf) + "</blockquote>")
            buf.clear()

    for line in text.split("\n"):
        m = _QUOTE_LINE_RE.match(line)
        if m:
            buf.append(m.group(1))
        else:
            if buf and not line.strip():
                buf.append("")  # baris kosong di dalam kutipan
                continue
            _flush()
            out.append(line)
    _flush()
    return "\n".join(out)



def sanitize_html(text: str) -> str:
    if not text:
        return text
    text = _md_blockquote(text)
    kept: list[str] = []
    stack: list[str] = []

    def _keep(m: re.Match) -> str:
        closing, name, attrs = m.group(1), m.group(2).lower(), m.group(3)
        if name not in ALLOWED_TAGS and not (name == "a" and "a" not in ALLOWED_TAGS):
            return m.group(0)
        if name == "a":
            if closing:
                attrs = ""
            elif _LINK_RE.match(attrs or ""):
                attrs = " href=" + re.match(r"^\s*href\s*=\s*(\"[^\"]*\")", attrs, re.I).group(1)
            else:
                return m.group(0)
        else:
            attrs = ""
        if not closing:
            stack.append(name)
        else:
            if stack and stack[-1] == name:
                stack.pop()
            else:
                return m.group(0)  # penutup yatim -> escape
        kept.append(f"<{closing}{name}{attrs}>")
        return f"\x00{len(kept) - 1}\x00"

    out = _TAG_RE.sub(_keep, text)
    out = _AMP_RE.sub("&amp;", out)
    out = out.replace("<", "&lt;").replace(">", "&gt;")
    for i, tag in enumerate(kept):
        out = out.replace(f"\x00{i}\x00", tag)
    # tutup tag yang belum ditutup supaya tetap valid
    for name in reversed(stack):
        out += f"</{name}>"
    return out
