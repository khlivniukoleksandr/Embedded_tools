"""Сторінка «Журнали»: розбір journalctl/logread/dmesg, команди, фільтри, стеження й кілька плат (без SSH)."""

import itertools
import json
import re
import time

import pytest

from ssh import system_logs as sl

SUDO_PW = "s3cret-sudo"
T0 = 1_766_570_400  # 2025-12-24 10:00:00 UTC


def jline(
    ts,
    msg,
    prio=6,
    unit="ssh.service",
    ident="sshd",
    pid="812",
    host="rpi-lab",
    cursor=None,
    **extra,
):
    d = {
        "__REALTIME_TIMESTAMP": str(int(ts * 1e6)),
        "__CURSOR": cursor or f"s=1;i={int(ts * 1000)}",
        "PRIORITY": str(prio),
        "_SYSTEMD_UNIT": unit,
        "SYSLOG_IDENTIFIER": ident,
        "_PID": pid,
        "_HOSTNAME": host,
        "MESSAGE": msg,
        "_TRANSPORT": "syslog",
    }
    d.update(extra)
    return json.dumps(d)


SAMPLE = [
    (
        0,
        "Accepted publickey for pi from 192.168.1.2 port 51022 ssh2: ED25519 SHA256:q1w2e3",
        6,
        "ssh.service",
        "sshd",
    ),
    (
        3,
        "wlan0: CTRL-EVENT-CONNECTED - Connection to aa:bb:cc:dd:ee:01 completed",
        5,
        "wpa_supplicant.service",
        "wpa_supplicant",
    ),
    (
        5,
        "Failed to start robot-bridge.service - ROS 2 bridge.",
        3,
        "init.scope",
        "systemd",
    ),
    (
        6,
        "robot-bridge.service: Main process exited, code=exited, status=1/FAILURE",
        4,
        "init.scope",
        "systemd",
    ),
    (
        9,
        "[INFO] [bridge]: waiting for /dev/ttyACM0",
        6,
        "robot-bridge.service",
        "python3",
    ),
    (12, "under-voltage detected! (0x00050005)", 2, "kernel", "kernel"),
    (
        15,
        "Temperature: 61.2 C, throttling soon",
        4,
        "thermal-watch.service",
        "thermal-watch",
    ),
    (
        20,
        "Started docker-compose@telemetry.service - telemetry stack.",
        6,
        "init.scope",
        "systemd",
    ),
]


def journal_out(base=T0, extra_notes=""):
    lines = []
    for dt, msg, prio, unit, ident in SAMPLE:
        kw = {"_TRANSPORT": "kernel"} if unit == "kernel" else {}
        lines.append(jline(base + dt, msg, prio, unit, ident, **kw))
    # багаторядковий MESSAGE масивом байтів (не-UTF-8 / з керівними символами)
    raw = 'Traceback (most recent call last):\n  File "bridge.py", line 12\nOSError: [Errno 5] Input/output error'
    lines.append(
        jline(
            base + 25,
            None,
            3,
            "robot-bridge.service",
            "python3",
            MESSAGE=list(raw.encode()),
        )
    )
    return extra_notes + "\n".join(lines) + "\n"


PROBE_SYSTEMD = (
    "uid=1000\ngroups=pi sudo gpio\njournal=systemd 252 (252.22-1~deb12u1)\njdir=1\nsystemd=1\ndmesg=1\n"
    "tz=+0200\nnow=1766570500\nup=3600.25\n"
)
PROBE_BUSYBOX = (
    "uid=0\ngroups=root\nlogread=1\ndmesg=1\ntz=+0800\nnow=1766570500\nup=120.50\n"
)
PROBE_NOTHING = "uid=1000\ngroups=user\ntz=+0000\nnow=1\nup=1\n"
UNITS = (
    "ssh.service\nrobot-bridge.service\nthermal-watch.service\ninit.scope\n"
    "ssh.service loaded active running OpenBSD Secure Shell server\n"
    "NetworkManager.service loaded active running Network Manager\n"
)
BOOTS = (
    "IDX BOOT ID                          FIRST ENTRY                 LAST ENTRY\n"
    " -1 0123456789abcdef0123456789abcdef Tue 2025-12-23 08:00:01 EET Tue 2025-12-23 19:12:44 EET\n"
    "  0 fedcba9876543210fedcba9876543210 Wed 2025-12-24 09:00:02 EET Wed 2025-12-24 12:01:10 EET\n"
)
RESTRICTED = (
    "Hint: You are currently not seeing messages from other users and the system.\n"
    "      Users in groups 'adm', 'systemd-journal' can see all messages.\n"
    "      Pass -q to turn off this notice.\n"
)
LOGREAD = (
    "Jan  1 00:00:05 luckfox kern.info kernel: [    0.000000] Booting Linux on physical CPU 0x0\n"
    "Jan  1 00:00:12 luckfox daemon.err dropbear[211]: Exit before auth: Disconnect received\n"
    "Jan  1 00:00:13 luckfox user.warn app[300]: low battery\n"
    "  continuation of the warning\n"
    "Mon Jan  1 00:00:14 2024 daemon.notice netifd: Interface 'lan' is now up\n"
)
DMESG_RAW = (
    "@@EDT now=1766570500 up=100.0\n"
    "<6>[    0.000000] Booting Linux on physical CPU 0x0\n"
    "<3>[    2.512345] mmc0: error -110 whilst initialising SD card\n"
    "<14>[   10.000001] systemd[1]: Started Journal Service.\n"
    "<4>[   12.250000] rtw88: firmware not found\n"
)


class FakeRunner:
    """Підставні відповіді за ключовими фрагментами команд; записує (cmd, sudo, stdin)."""

    def __init__(
        self,
        probe=PROBE_SYSTEMD,
        journal=None,
        restricted=False,
        sudo_ok=True,
        extra=None,
    ):
        self.calls = []
        self.probe = probe
        self.journal = journal or (
            lambda cmd, sudo: journal_out(
                extra_notes=RESTRICTED if restricted and not sudo else ""
            )
        )
        self.sudo_ok = sudo_ok
        self.extra = extra or {}
        self.validated = 0

    def __call__(self, cmd, sudo, stdin=None):
        self.calls.append((cmd, sudo, stdin))
        for key, out in self.extra.items():
            if key in cmd:
                return (0, out(cmd, sudo)) if callable(out) else out
        if "uid=" in cmd:
            return 0, self.probe
        if "-F _SYSTEMD_UNIT" in cmd:
            return 0, UNITS
        if "--list-boots" in cmd:
            return 0, BOOTS
        if cmd.startswith("journalctl"):
            return 0, self.journal(cmd, sudo)
        if cmd.startswith("logread") or "| tail" in cmd and "logread" in cmd:
            return 0, LOGREAD
        if "dmesg" in cmd:
            return 0, DMESG_RAW
        return 127, "sh: not found\n"

    def validate_sudo(self):
        self.validated += 1
        return self.sudo_ok

    def commands(self):
        return [c for c, _s, _i in self.calls]


class FakeSignal:
    def __init__(self):
        self.slots = []

    def connect(self, fn):
        self.slots.append(fn)

    def disconnect(self):
        self.slots = []

    def emit(self, *a):
        for s in list(self.slots):
            s(*a)


class FakeStream:
    """Замість LogStream: запам'ятовує команду; feed() кладе рядки у sink так само, як справжній потік."""

    def __init__(self, panel, board, cmd, parser):
        self.panel, self.board, self.cmd, self.parser = panel, board, cmd, parser
        self.ended = FakeSignal()
        self.on_entry = None
        self.running = False
        self.stopped = False

    def start(self):
        self.running = True

    def stop(self):
        self.stopped = True
        self.running = False

    def isRunning(self):
        return self.running

    def wait(self, _ms=0):
        return True

    def feed(self, text):
        for e in self.parser.feed(text):
            e.board, e.board_idx = self.board.label, self.board.idx
            if self.on_entry is None or self.on_entry(e):
                self.panel._pending.append(e)


class FakeTransport:
    def is_active(self):
        return True


class FakeClient:
    def get_transport(self):
        return FakeTransport()


def make_host(qapp, title="pi@rpi-lab", host="192.168.1.10"):
    from PyQt6.QtWidgets import QMainWindow

    class Host(QMainWindow):
        def __init__(self):
            super().__init__()
            self.ssh_client = FakeClient()
            self._tab_title = title
            self.connected_user = "pi"
            self.connection_credentials = {"host": host, "port": 22, "user": "pi"}
            self._sudo_pw_cache = None
            self._connection_loss_handled = False
            self.logs = []
            self.sudo_asked = 0

        def log(self, text):
            self.logs.append(text)

        def _get_sudo_password(self):
            self.sudo_asked += 1
            self._sudo_pw_cache = SUDO_PW
            return SUDO_PW

    return Host()


def make_panel(qapp, runner=None, runners=None, others=()):
    """Сторінка в підставному хості: inline-задачі, FakeRunner на кожну плату, FakeStream замість SSH-каналу."""
    host = make_host(qapp)
    panel = sl.LogsPanel(host)
    host.setCentralWidget(panel)
    host.resize(1100, 560)
    runner = runner or FakeRunner()
    by_host = {id(host): runner}
    for h, r in zip(others, runners or [], strict=False):
        by_host[id(h)] = r
    panel.inline = True
    panel.runner_factory = lambda b: by_host[id(b.host)]
    panel.streams = []

    def stream_factory(board, cmd, parser):
        s = FakeStream(panel, board, cmd, parser)
        panel.streams.append(s)
        return s

    panel.stream_factory = stream_factory
    panel.extra_hosts = lambda: list(others)
    panel._toasts = []
    panel._toast = lambda ok, title, text: panel._toasts.append((ok, title, text))
    return host, panel, runner


# ---------------------------------------------------------------- розбір


def test_parse_journal_json_fields_and_byte_array_message():
    entries, notes = sl.parse_output("journal", journal_out())
    assert not notes
    assert len(entries) == len(SAMPLE) + 1
    first = entries[0]
    assert first.ts == pytest.approx(T0)
    assert (first.unit, first.ident, first.pid, first.host, first.prio) == (
        "ssh.service",
        "sshd",
        "812",
        "rpi-lab",
        6,
    )
    assert first.cursor.startswith("s=1;")
    kern = entries[5]
    assert kern.unit == "kernel" and kern.prio == 2
    tb = entries[-1]
    assert tb.message.startswith("Traceback") and "\n" in tb.message and tb.prio == 3
    assert "MESSAGE" not in tb.fields and tb.fields["_PID"] == "812"


def test_parse_journal_json_odd_values():
    e = sl.parse_journal_json(
        json.dumps(
            {
                "__REALTIME_TIMESTAMP": "1",
                "PRIORITY": "x",
                "MESSAGE": None,
                "_SYSTEMD_UNIT": ["a.service", "b.service"],
                "_COMM": "busy",
            }
        )
    )
    assert (
        e is not None
        and e.prio == 6
        and e.message == ""
        and e.unit == "a.service"
        and e.ident == "busy"
    )
    assert sl.parse_journal_json("{broken") is None
    assert sl.parse_journal_json("[1, 2]") is None
    bad = sl.parse_journal_json(json.dumps({"MESSAGE": [0xFF, 0x41]}))
    assert bad is not None and bad.message.endswith("A")


def test_parse_short_iso_with_continuation_and_markers():
    text = (
        "-- Boot 0123456789abcdef0123456789abcdef --\n"
        "2025-12-24T12:00:03+0200 rpi-lab sshd[812]: error: kex_exchange_identification: Connection closed\n"
        "2025-12-24T12:00:04.123456+02:00 rpi-lab kernel: usb 1-1.3: new high-speed USB device\n"
        "    second line of usb\n"
    )
    entries, notes = sl.parse_output("journal", text)
    assert len(entries) == 2 and notes == [
        "-- Boot 0123456789abcdef0123456789abcdef --"
    ]
    assert (
        entries[0].ts == pytest.approx(1766570403)
        and entries[0].pid == "812"
        and entries[0].prio == 3
    )
    assert entries[1].ts == pytest.approx(1766570404.123456)
    assert entries[1].message.endswith("second line of usb")


def test_parse_logread_variants():
    now = time.mktime((2024, 1, 2, 0, 0, 0, 0, 0, -1))
    a = sl.parse_syslog(
        "Jan  1 00:00:12 luckfox daemon.err dropbear[211]: Exit before auth", 0, now
    )
    assert a is not None and (a.host, a.ident, a.pid, a.prio) == (
        "luckfox",
        "dropbear",
        "211",
        3,
    )
    b = sl.parse_syslog(
        "Mon Jan  1 00:00:14 2024 daemon.notice netifd: Interface 'lan' is now up",
        0,
        now,
    )
    assert (
        b is not None
        and (b.host, b.ident, b.prio) == ("", "netifd", 5)
        and b.message.startswith("Interface")
    )
    c = sl.parse_syslog(
        "Jan  1 00:00:15 rpi app[3]: something failed", 0, now
    )  # /var/log/messages без рівня
    assert c is not None and (c.host, c.ident, c.prio) == ("rpi", "app", 3)
    d = sl.parse_syslog("Jan  1 00:00:16 kern.warn kernel: [ 1.0] hot", 7200, now)
    assert d is not None and d.prio == 4 and d.ident == "kernel"
    assert d.ts == pytest.approx(
        time.mktime((2024, 1, 1, 0, 0, 16, 0, 0, -1)) - 7200 + _local_offset(), abs=1
    )
    assert sl.parse_syslog("garbage") is None


def _local_offset():
    return -time.timezone if not time.localtime().tm_isdst else -time.altzone


def test_parse_logread_output_continuation():
    entries, notes = sl.parse_output("logread", LOGREAD, sl.Caps(tz_offset=28800))
    assert len(entries) == 4 and not notes
    assert entries[2].message == "low battery\ncontinuation of the warning"


def test_parse_dmesg_raw_header_and_formats():
    entries, notes = sl.parse_output("dmesg", DMESG_RAW, sl.Caps())
    assert not notes and len(entries) == 4
    assert [e.prio for e in entries] == [6, 3, 6, 4]  # <14> = user.info → рівень 6
    assert entries[1].ts == pytest.approx(1766570400 + 2.512345)
    t = sl.parse_dmesg(
        "[Wed Dec 24 12:00:03 2025] usb 1-1: device descriptor read error", 0, 7200
    )
    assert t is not None and t.prio == 3 and t.ts == pytest.approx(1766570403)
    plain = sl.parse_dmesg("[    1.500000] random: crng init done", 1000.0)
    assert plain is not None and plain.ts == pytest.approx(1001.5) and plain.prio == 6
    x = sl.parse_dmesg("kern  :warn  : [    3.000000] something odd", 0.0)
    assert x is not None and x.prio == 4 and x.ts == 0.0
    assert sl.parse_dmesg("no timestamp here") is None


def test_permission_and_grep_notes():
    _e, notes = sl.parse_output("journal", RESTRICTED + journal_out())
    assert sl.restricted(notes)
    _e, notes = sl.parse_output(
        "journal", "No journal files were opened due to insufficient permissions.\n"
    )
    assert sl.restricted(notes)
    _e, notes = sl.parse_output(
        "dmesg", "dmesg: read kernel buffer failed: Operation not permitted\n"
    )
    assert sl.restricted(notes)
    _e, notes = sl.parse_output(
        "journal", "Compiled without pattern matching support\n"
    )
    assert sl.grep_unsupported(notes) and not sl.restricted(notes)
    # «permission denied» усередині запису — не ознака обмеженого доступу
    _e, notes = sl.parse_output("journal", jline(T0, "open: Permission denied") + "\n")
    assert not sl.restricted(notes)


def test_probe_units_boots():
    caps = sl.parse_probe(PROBE_SYSTEMD)
    assert (
        caps.journal_ok
        and caps.journal_ver == 252
        and caps.grep_ok
        and not caps.is_root
    )
    assert caps.tz_offset == 7200 and caps.boot_epoch == pytest.approx(
        1766570500 - 3600.25
    )
    assert caps.source("system") == "journal" and caps.source("kernel") == "journal"
    bb = sl.parse_probe(PROBE_BUSYBOX)
    assert (
        bb.is_root
        and not bb.journal_ok
        and bb.source("system") == "logread"
        and bb.source("kernel") == "dmesg"
    )
    none = sl.parse_probe(PROBE_NOTHING)
    assert none.source("system") == "" and none.source("kernel") == ""
    old = sl.parse_probe("uid=1\njournal=systemd 219\nsystemd=1\n")
    assert old.journal_ok and not old.grep_ok
    assert sl.parse_units(UNITS) == [
        "init.scope",
        "NetworkManager.service",
        "robot-bridge.service",
        "ssh.service",
        "thermal-watch.service",
    ]
    boots = sl.parse_boots(BOOTS)
    assert [b[0] for b in boots] == ["0", "-1"] and boots[1][
        1
    ] == "0123456789abcdef0123456789abcdef"
    assert sl._short_span(boots[1][2]) == "12-23 08:00 — 19:12"


# ---------------------------------------------------------------- команди і перевірка введення


def test_journal_cmd_filters():
    caps = sl.parse_probe(PROBE_SYSTEMD)
    f = sl.validate(
        sl.Filters(
            unit="robot-bridge.service",
            max_prio=4,
            range="boot",
            boot="-1",
            text="tty(ACM0",
        )
    )
    cmd = sl.journal_cmd(f, caps)
    assert (
        "-u robot-bridge.service" in cmd
        and "-p 4" in cmd
        and "-b -1" in cmd
        and "-n 2000" in cmd
    )
    assert (
        "--grep='tty\\(ACM0'" in cmd
        and "--case-sensitive=false" in cmd
        and "-o json" in cmd
    )
    k = sl.journal_cmd(
        sl.Filters(source="kernel", unit="x.service", errors_only=True, range="hour"),
        caps,
    )
    assert "-k" in k and "-u" not in k and "-p 4" in k and "--since=-1h" in k
    c = sl.journal_cmd(
        sl.validate(
            sl.Filters(range="custom", since="2025-12-24 08:00", until="2025-12-24")
        ),
        caps,
        before_ts=1766570400.5,
    )
    assert (
        "--since='2025-12-24 08:00'" in c
        and "--until=@1766570400.500000" in c
        and "2025-12-24'" not in c.split("--since")[1].split()[1]
    )
    live = sl.journal_cmd(sl.Filters(), caps, follow=True, after_cursor="s=1;i=5")
    assert (
        "-f" in live.split()
        and "--after-cursor='s=1;i=5'" in live
        and "-n 2000" not in live
    )
    assert "-n 0" in sl.journal_cmd(sl.Filters(), caps, follow=True)
    # старий journalctl: без --grep і --output-fields
    old = sl.parse_probe("uid=1\njournal=systemd 219\nsystemd=1\n")
    o = sl.journal_cmd(sl.Filters(text="x"), old)
    assert "--grep" not in o and "--output-fields" not in o


@pytest.mark.parametrize(
    "bad",
    [
        sl.Filters(unit="a; rm -rf /"),
        sl.Filters(unit="$(id)"),
        sl.Filters(boot="1 2"),
        sl.Filters(boot="-b"),
        sl.Filters(range="custom", since="2025-13-01"),
        sl.Filters(range="custom", since="yesterday; id"),
        sl.Filters(text="a\nb"),
        sl.Filters(text="x" * 300),
        sl.Filters(range="week"),
        sl.Filters(max_prio=9),
    ],
)
def test_validate_rejects_unsafe_input(bad):
    with pytest.raises(ValueError):
        sl.validate(bad)


def test_fallback_cmds_and_stream_script():
    assert sl.fallback_cmd("logread") == "logread | tail -n 2000"
    assert (
        sl.fallback_cmd("logread", skip=2000) == "logread | tail -n 4000 | head -n 2000"
    )
    assert sl.fallback_cmd("logread", follow=True) == "logread -f"
    assert sl.fallback_cmd("messages", follow=True) == "tail -n 0 -F /var/log/messages"
    assert sl.fallback_cmd("dmesg").endswith(
        "dmesg -r | tail -n 2000"
    ) and "@@EDT" in sl.fallback_cmd("dmesg")
    s = sl.stream_script("journalctl -f")
    assert "cat <&3" in s and "kill $p" in s and "wait $p" in s


def test_matches_client_side():
    e = sl.Entry(
        ts=time.time() - 30,
        prio=4,
        unit="dropbear",
        message="Exit before AUTH",
        ident="dropbear",
    )
    f = sl.Filters(text="auth")
    assert sl.matches(e, f, client_text=True, client_rest=True)
    assert not sl.matches(
        e, sl.Filters(text="nope"), client_text=True, client_rest=False
    )
    assert not sl.matches(
        e, sl.Filters(errors_only=True, max_prio=3), client_text=False, client_rest=True
    )
    assert sl.matches(
        e, sl.Filters(unit="dropbear.service"), client_text=False, client_rest=True
    )
    assert not sl.matches(
        e, sl.Filters(unit="other"), client_text=False, client_rest=True
    )
    old = sl.Entry(ts=time.time() - 7200, prio=6, unit="x", message="m")
    assert not sl.matches(
        old, sl.Filters(range="hour"), client_text=False, client_rest=True
    )
    assert sl.matches(old, sl.Filters(range="day"), client_text=False, client_rest=True)


def test_merge_spans_export():
    a = [
        sl.Entry(ts=3, prio=6, unit="a", message="a3"),
        sl.Entry(ts=1, prio=6, unit="a", message="a1"),
    ]
    b = [sl.Entry(ts=2, prio=6, unit="b", message="b2")]
    assert [e.message for e in sl.merge_sorted([a, b])] == ["a1", "b2", "a3"]
    assert sl.find_spans("Error: ERROR again", "error") == [(0, 5), (7, 5)]
    assert sl.find_spans("abc", "") == []
    e = sl.Entry(
        ts=T0,
        prio=3,
        unit="ssh.service",
        message="boom",
        ident="sshd",
        pid="5",
        board="rpi",
        fields={"_PID": "5"},
    )
    line = sl.format_line(e)
    assert "[rpi]" in line and "sshd[5] <err>: boom" in line
    data = json.loads(sl.export_text([e], "json"))
    assert data[0]["priority_name"] == "err" and data[0]["fields"]["_PID"] == "5"
    assert sl.export_text([e], "log").endswith("boom\n")


# ---------------------------------------------------------------- сторінка


def test_panel_disconnected_then_loads(qapp):
    host, panel, runner = make_panel(qapp)
    assert panel.state == "disconnected"
    panel.start()
    assert panel.state == "content"
    assert len(panel.model.rows) == len(SAMPLE) + 1
    assert panel.unit_combo.count() == 6 and panel.boot_combo.count() == 2
    assert panel.boards_row.isHidden(), "одна плата — без рядка плат"
    cmds = runner.commands()
    assert any(c.startswith("journalctl") and "-b" in c.split() for c in cmds)
    assert all(not s for _c, s, _i in runner.calls)
    panel.on_disconnected()
    assert panel.state == "disconnected" and not panel.model.rows
    host.close()


def test_unavailable_state(qapp):
    host, panel, _r = make_panel(qapp, FakeRunner(probe=PROBE_NOTHING))
    panel.start()
    assert panel.state == "unavailable"
    host.close()


def test_filters_rebuild_command_and_client_text_fallback(qapp):
    host, panel, runner = make_panel(qapp)
    panel.start()
    panel.unit_combo.setCurrentIndex(panel.unit_combo.findData("robot-bridge.service"))
    assert "-u robot-bridge.service" in runner.commands()[-1]
    panel.errors_pill.setChecked(True)
    assert "-p 4" in runner.commands()[-1]
    panel.search.setText("ttyACM0")
    panel._apply_search()
    assert "--grep=ttyACM0" in runner.commands()[-1]
    assert panel.delegate.needle == "ttyACM0"
    host.close()


def test_grep_unsupported_falls_back_to_client_filter(qapp):
    def journal(cmd, sudo):
        if "--grep" in cmd:
            return "Compiled without pattern matching support\n"
        return journal_out()

    host, panel, runner = make_panel(qapp, FakeRunner(journal=journal))
    panel.start()
    panel.search.setText("throttling")
    panel._apply_search()
    assert panel.boards[0].caps.grep_broken
    assert "--grep" not in runner.commands()[-1]
    assert [e.message for e in panel.model.rows] == [
        "Temperature: 61.2 C, throttling soon"
    ]
    host.close()


def test_restricted_banner_and_sudo_via_stdin(qapp):
    host, panel, runner = make_panel(qapp, FakeRunner(restricted=True))
    panel.start()
    assert not panel.banner.isHidden()
    panel.enable_sudo()
    assert runner.validated == 1 and host.sudo_asked == 1
    assert panel.banner.isHidden()
    last_cmd, last_sudo, stdin = runner.calls[-1]
    assert last_sudo and SUDO_PW not in last_cmd and stdin is None
    assert all(SUDO_PW not in c for c in runner.commands()) and all(
        SUDO_PW not in t for t in host.logs
    )
    assert "sudo" in panel.src_badge._text
    host.close()


def test_sudo_rejected_keeps_banner(qapp):
    host, panel, _runner = make_panel(qapp, FakeRunner(restricted=True, sudo_ok=False))
    panel.start()
    panel.enable_sudo()
    assert not panel.banner.isHidden() and host._sudo_pw_cache is None
    assert panel._toasts and not panel._toasts[-1][0]
    host.close()


def test_follow_batches_and_caps(qapp, monkeypatch):
    monkeypatch.setattr(sl, "MAX_ENTRIES", 50)
    host, panel, _r = make_panel(qapp)
    panel._pending = sl.deque(maxlen=50)
    panel.start()
    panel.follow_btn.setChecked(True)
    assert len(panel.streams) == 1
    s = panel.streams[0]
    assert "-f" in s.cmd.split() and "--after-cursor=" in s.cmd
    s.feed("\n".join(jline(T0 + 100 + i, f"tick {i}") for i in range(30)) + "\n")
    assert len(panel.model.rows) == len(SAMPLE) + 1, "до тіку таймера GUI не змінюється"
    panel.flush_pending()
    assert panel.model.rows[-1].message == "tick 29"
    panel.pause_btn.setChecked(True)
    s.feed("\n".join(jline(T0 + 200 + i, f"burst {i}") for i in range(60)) + "\n")
    panel.flush_pending()
    assert panel.model.rows[-1].message == "tick 29", (
        "на паузі нові записи чекають у буфері"
    )
    assert len(panel._pending) == 50, "буфер паузи обмежений"
    panel.pause_btn.setChecked(False)
    assert len(panel._all) <= 50 and panel.model.rows[-1].message == "burst 59"
    assert len(panel.model.rows) == len(panel._all)
    panel.follow_btn.setChecked(False)
    assert s.stopped and not panel._streams
    host.close()


def test_stream_end_and_shutdown(qapp):
    host, panel, _r = make_panel(qapp)
    panel.start()
    panel.follow_btn.setChecked(True)
    s = panel.streams[0]
    s.ended.emit("journalctl: Failed to open")
    assert not panel.follow_btn.isChecked() and any("[ЖУРНАЛ]" in t for t in host.logs)
    panel.follow_btn.setChecked(True)
    t0 = time.monotonic()
    panel.shutdown()
    assert panel.streams[-1].stopped and time.monotonic() - t0 < 1.5
    host.close()


def test_busybox_board_logread_and_dmesg(qapp):
    host, panel, _runner = make_panel(qapp, FakeRunner(probe=PROBE_BUSYBOX))
    panel.start()
    assert panel.boards[0].kind == "logread"
    assert len(panel.model.rows) == 4 and "logread" in panel.src_badge._text
    assert panel.unit_combo.findData("dropbear") >= 0, "юніти з тегів logread"
    panel.src_nav.setCurrentItem("kernel")
    panel._set_source("kernel")
    assert panel.boards[0].kind == "dmesg" and len(panel.model.rows) == 4
    panel.follow_btn.setChecked(True)
    s = panel.streams[-1]
    assert s.cmd.endswith("dmesg -r -w")
    s.feed(DMESG_RAW + "<3>[   20.000000] new error\n")
    panel.flush_pending()
    assert [e.message for e in panel.model.rows[-2:]] == [
        "rtw88: firmware not found",
        "new error",
    ]
    # фільтр рівня — на боці клієнта
    panel.follow_btn.setChecked(False)
    panel.prio_combo.setCurrentIndex(panel.prio_combo.findData(3))
    assert all(e.prio <= 3 for e in panel.model.rows) and panel.model.rows
    host.close()


def test_load_more_prepends_older(qapp):
    def journal(cmd, sudo):
        if "--until=@" in cmd:
            return (
                jline(T0 - 50, "older one")
                + "\n"
                + jline(T0, SAMPLE[0][1], cursor=f"s=1;i={T0 * 1000}")
                + "\n"
            )
        return journal_out()

    host, panel, runner = make_panel(qapp, FakeRunner(journal=journal))
    panel.start()
    n = len(panel.model.rows)
    panel.load_more()
    assert "--until=@" in runner.commands()[-1]
    assert len(panel.model.rows) == n + 1 and panel.model.rows[0].message == "older one"
    host.close()


def test_multi_board_merge(qapp):
    other = make_host(qapp, title="luckfox", host="192.168.1.20")
    r2 = FakeRunner(probe=PROBE_BUSYBOX)
    host, panel, _r1 = make_panel(qapp, others=[other], runners=[r2])
    panel.start()
    assert not panel.boards_row.isHidden() and len(panel.board_pills) == 2
    assert panel.view.isColumnHidden(sl.COL_BOARD)
    panel.board_pills[1].setChecked(True)
    assert [b.kind for b in panel.boards] == ["journal", "logread"]
    assert not panel.view.isColumnHidden(sl.COL_BOARD)
    rows = panel.model.rows
    assert {e.board for e in rows} == {"pi@rpi-lab", "luckfox"}
    assert all(a.ts <= b.ts for a, b in itertools.pairwise(rows)), "одна хронологія"
    panel.follow_btn.setChecked(True)
    assert len(panel.streams) == 2
    panel.streams[1].feed("Dec 24 12:30:00 luckfox user.err app[9]: late\n")
    panel.streams[0].feed(jline(T0 + 1000, "early") + "\n")
    panel.flush_pending()
    assert [e.message for e in panel.model.rows[-2:]] == ["early", "late"]
    panel.board_pills[1].setChecked(False)
    assert len(panel.boards) == 1 and panel.view.isColumnHidden(sl.COL_BOARD)
    host.close()
    other.close()


def test_sibling_hosts_discovery(qapp):
    from PyQt6.QtWidgets import QTabWidget, QWidget

    class Workspace(QWidget):
        def __init__(self):
            super().__init__()
            self.tabs = QTabWidget(self)

        def _pages(self):
            return [self.tabs.widget(i) for i in range(self.tabs.count())]

    ws = Workspace()
    a, b, c = make_host(qapp), make_host(qapp, "b"), make_host(qapp, "c")
    c._connection_loss_handled = True
    for h in (a, b, c):
        ws.tabs.addTab(h, "x")
    panel = sl.LogsPanel(a)
    a.setCentralWidget(panel)
    assert sl.sibling_hosts(panel, a) == [b]
    assert sl.host_label(b) == "b"
    ws.close()


def test_details_copy_wrap_export(qapp, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication, QFileDialog

    host, panel, _r = make_panel(qapp)
    panel.start()
    panel.view.selectRow(len(panel.model.rows) - 1)
    assert not panel.details.isHidden()
    assert panel.d_msg.toPlainText().startswith("Traceback")
    assert "_PID=812" in panel.d_fields.toPlainText()
    panel.copy_selection()
    assert "OSError" in QApplication.clipboard().text()
    panel.wrap_btn.setChecked(True)
    assert panel.model.display_message(panel.model.rows[-1]).count("\u2028") == 2
    panel.wrap_btn.setChecked(False)
    out = tmp_path / "j.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    panel.export("json")
    assert len(json.loads(out.read_text(encoding="utf-8"))) == len(panel.model.rows)
    panel.filter_current_unit()
    assert panel.filters.unit == "robot-bridge.service"
    host.close()


def test_no_rows_empty_state_and_reset(qapp):
    def journal(cmd, sudo):
        return "" if "-p 0" in cmd else journal_out()

    host, panel, _r = make_panel(qapp, FakeRunner(journal=journal))
    panel.start()
    panel.prio_combo.setCurrentIndex(panel.prio_combo.findData(2))
    panel.filters = sl.replace(panel.filters, max_prio=0)
    panel.reload()
    assert panel.body.currentIndex() == 1
    panel.reset_filters()
    assert panel.body.currentIndex() == 0 and panel.filters.prio == 7
    host.close()


@pytest.mark.parametrize("theme_name", ["light", "dark"])
def test_renders_in_both_themes(qapp, theme_name):
    from core.app_settings import settings

    prev = settings.get("theme")
    settings.update(theme=theme_name)
    try:
        host, panel, _r = make_panel(qapp)
        panel.start()
        panel.search.setText("bridge")
        panel.view.selectRow(2)
        assert not host.grab().isNull()
        host.close()
    finally:
        settings.update(theme=prev)


def test_no_secret_in_stream_command():
    caps = sl.parse_probe(PROBE_SYSTEMD)
    script = sl.stream_script(sl.journal_cmd(sl.Filters(), caps, follow=True))
    assert not re.search(r"printf .*\| sudo", script)


def test_log_stream_sudo_password_only_on_stdin(qapp):
    from test_service_manager_sudo import FakeChannel, StreamClient

    ch = FakeChannel(
        [
            jline(T0, f"leak {SUDO_PW}").encode() + b"\n",
            jline(T0 + 1, "two").encode() + b"\n",
        ]
    )
    sink = sl.deque()
    s = sl.LogStream(
        StreamClient(ch),
        "journalctl -f",
        True,
        SUDO_PW,
        sl.LineParser("journal"),
        sink,
        "b",
        1,
    )
    ended = []
    s.ended.connect(ended.append)
    s.run()
    assert SUDO_PW not in ch.cmd and ch.cmd.startswith("sudo -S -p '' sh -c ")
    assert ch.sent == f"{SUDO_PW}\n".encode()
    assert [e.message for e in sink] == ["leak ***", "two"] and sink[0].board == "b"
    assert ended and ch.closed


def test_closed_sibling_board_is_forgotten(qapp):
    other = make_host(qapp, title="luckfox", host="192.168.1.20")
    others = [other]
    host, panel, _r = make_panel(
        qapp, others=others, runners=[FakeRunner(probe=PROBE_BUSYBOX)]
    )
    panel.extra_hosts = lambda: list(others)
    panel.start()
    panel.board_pills[1].setChecked(True)
    board = panel._known[id(other)]
    board.pw, board.sudo = SUDO_PW, True
    others.clear()
    panel._poll_boards()
    assert id(other) not in panel._known and id(host) in panel._known
    assert board.pw is None and not board.sudo
    assert len(panel.boards) == 1 and panel.boards_row.isHidden()
    host.close()
    other.close()
