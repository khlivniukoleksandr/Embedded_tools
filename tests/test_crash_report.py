"""Звіти про збої: знеособлення, URL issue, виявлення аварії минулого запуску (справжній SIGSEGV)."""
import os
import subprocess
import sys
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import crash_report as cr  # noqa: E402


def test_sanitize_removes_personal_data():
    home = os.path.expanduser("~")
    t = (f'File "{home}/proj/x.py", line 3\nconnect 192.168.1.20 password=hunter2 mail me@ex.com\n'
         f'/tmp/_MEIabc123/lib.so')
    s = cr.sanitize(t)
    assert home not in s and "~/proj/x.py" in s
    assert "192.168" not in s and "hunter2" not in s and "me@ex.com" not in s and "_MEIabc123" not in s


def test_issue_url_and_title():
    tb = 'Traceback (most recent call last):\n  File "a.py", line 1\nKeyError: \'port\'\n'
    assert cr.title_for(tb) == "KeyError: 'port'"
    url = cr.issue_url(cr.title_for(tb), tb)
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert url.startswith(cr.ISSUE_URL) and q["title"] == ["KeyError: 'port'"]
    assert "Version:" in q["body"][0] and "KeyError" in q["body"][0]
    long = cr.issue_url("x", "y" * 50000)
    assert len(urllib.parse.parse_qs(urllib.parse.urlparse(long).query)["body"][0]) <= cr.MAX_URL_BODY


def test_last_session_fatal(tmp_path):
    p = str(tmp_path / "crash.log")
    assert cr.last_session_fatal(p) == ""
    cr.mark_session_start(p, "t1")
    with open(p, "a") as f:
        f.write("\n===== t1 [main] =====\nValueError: handled in dialog\n")
    assert cr.last_session_fatal(p) == ""               # звичайний виняток — не аварія
    cr.mark_session_start(p, "t2")
    with open(p, "a") as f:
        f.write("Fatal Python error: Segmentation fault\n\nCurrent thread 0x1 (most recent call first):\n")
    assert "Segmentation fault" in cr.last_session_fatal(p)
    cr.acknowledge(p)
    assert cr.last_session_fatal(p) == ""
    cr.mark_session_start(p, "t3")
    assert cr.last_session_fatal(p) == ""


@pytest.mark.skipif(sys.platform == "win32", reason="SIGSEGV у дочірньому процесі")
def test_real_segfault_is_detected(tmp_path):
    log = tmp_path / "crash.log"
    code = ("import sys, faulthandler; sys.path.insert(0, %r)\n"
            "from core import crash_report as cr\n"
            "cr.mark_session_start(%r, 'x')\n"
            "f = open(%r, 'a'); faulthandler.enable(f)\n"
            "faulthandler._sigsegv()\n") % (os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                             str(log), str(log))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=30)
    assert r.returncode != 0
    assert "Segmentation fault" in cr.last_session_fatal(str(log))
