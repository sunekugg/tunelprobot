import os
import stat
import sys
import tempfile

os.environ.setdefault("BOT_TOKEN", "123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
os.environ.setdefault("ADMIN_ID", "1")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot.config import TOKEN_RE, upsert_env  # noqa: E402


def test_upsert_env_rewrite_append_keep():
    d = tempfile.mkdtemp()
    p = os.path.join(d, "config.env")
    with open(p, "w") as f:
        f.write("# komentar\nDOMAIN=contoh.com\nBOT_TOKEN=lama\nADMIN_ID=1")
    bak = upsert_env({"BOT_TOKEN": "baru", "TOKEN": "baru", "ADMIN_ID": "42", "ADMIN_IDS": "42"}, p)
    txt = open(p).read()
    assert "DOMAIN=contoh.com" in txt and "# komentar" in txt, txt
    assert txt.count("BOT_TOKEN=") == 1 and "BOT_TOKEN=baru" in txt, txt
    assert "ADMIN_ID=42" in txt and "TOKEN=baru" in txt and "ADMIN_IDS=42" in txt, txt
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert bak and open(bak).read().startswith("# komentar")


def test_upsert_env_new_file():
    d = tempfile.mkdtemp()
    p = os.path.join(d, "config.env")
    assert upsert_env({"A": "1"}, p) is None
    assert open(p).read() == "A=1\n"


def test_token_re():
    assert TOKEN_RE.match("123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw")
    assert not TOKEN_RE.match("123456789")
    assert not TOKEN_RE.match("abc:def")
    assert not TOKEN_RE.match("123456789:short")


def test_handlers_registered():
    from bot import handlers_admin as h
    from bot.states import BotSwitchFSM
    names = {getattr(getattr(x, "callback", None), "__name__", "") for x in h.router.callback_query.handlers}
    for fn in ("cb_adm_switch_bot", "cb_adm_switch_keep_id", "cb_adm_switch_confirm"):
        assert fn in names, fn
    msgs = {getattr(getattr(x, "callback", None), "__name__", "") for x in h.router.message.handlers}
    assert {"fsm_switch_token", "fsm_switch_admin_id"} <= msgs, msgs
    assert BotSwitchFSM.token.state and BotSwitchFSM.admin_id.state


if __name__ == "__main__":
    for n, fn in list(globals().items()):
        if n.startswith("test_"):
            fn()
            print("ok", n)
