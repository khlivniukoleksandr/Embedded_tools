"""netctl.safe: класифікація ризику та генерація скриптів відкату (без виконання мережевих команд)."""
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

import pytest

from ssh.netctl import detect, nm, safe, wpa
from ssh.netctl.models import Capabilities, Route

# sh з Git for Windows інакше обробляє CRLF/шляхи — тести, що запускають згенеровані скрипти, лише на POSIX.
_NO_SH = sys.platform == "win32" or not shutil.which("sh")


NetctlError = safe.NetctlError
U1 = "11111111-2222-3333-4444-555555555555"
U2 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
OID = "deadbeefcafe0123"


def caps(**kw):
    base = {"via_ssh": True, "session_iface": "eth0", "active_conns": {"eth0": U1, "wlan0": U2}, "has_nmcli": True,
            "nm_running": True, "wifi_devices": ["wlan0"]}
    base.update(kw)
    return Capabilities(**base)


def test_risk_ethernet_session():
    c = caps()
    assert safe.affects_session(safe.Op("disconnect", device="eth0"), c)
    assert not safe.affects_session(safe.Op("disconnect", device="wlan0"), c)
    assert not safe.affects_session(safe.Op("wifi_radio_off"), c)
    assert safe.affects_session(safe.Op("ip_change", uuid=U1), c)
    assert safe.affects_session(safe.Op("ip_change", uuid=U2), c)      # будь-який активний профіль — ризик
    assert not safe.affects_session(safe.Op("ip_change", uuid="x" * 36), c)
    assert safe.affects_session(safe.Op("forget", uuid=U1), c)
    assert safe.affects_session(safe.Op("priority", uuids=(U2, U1)), c)
    assert not safe.affects_session(safe.Op("priority", uuids=(U2,)), c)
    assert not safe.affects_session(safe.Op("hotspot_start", device="wlan0"), c)
    assert not safe.affects_session(safe.Op("bluetooth"), c)


def test_risk_wifi_session_and_wpa_backend():
    c = caps(session_iface="wlan0", session_is_wifi=True)
    assert safe.affects_session(safe.Op("wifi_radio_off"), c)
    assert safe.affects_session(safe.Op("hotspot_start", device="wlan0"), c)
    assert safe.affects_session(safe.Op("wifi_connect"), c)
    assert not safe.affects_session(safe.Op("hotspot_start", device="wlan1"), c)
    # B3a: wpa-бекенд, active_conns порожні, сесія по Wi-Fi — усе ризиковане
    w = Capabilities(via_ssh=True, session_iface="wlan0", session_is_wifi=True, has_wpa_cli=True, wpa_usable=True)
    for kind in ("forget", "ip_change", "disconnect", "wifi_connect", "wifi_radio_off", "priority"):
        assert safe.affects_session(safe.Op(kind), w), kind


def test_risk_virtual_and_routed_and_bnep():
    virt = caps(session_iface="tailscale0", session_virtual=True)
    assert safe.affects_session(safe.Op("wifi_radio_off"), virt) and not safe.affects_session(safe.Op("bluetooth"), virt)
    routed = caps(session_routed=True, default_routes=[Route("eth0", "1.1.1.1", 100), Route("wlan0", "2.2.2.2", 600)])
    assert safe.affects_session(safe.Op("priority", uuids=(U2,)), routed)           # навіть без сесійного профілю
    assert safe.affects_session(safe.Op("disconnect", device="wlan0"), routed)       # має default-маршрут
    assert safe.affects_session(safe.Op("wifi_radio_off"), routed)
    assert not safe.affects_session(safe.Op("disconnect", device="wwan0"), routed)
    assert safe.affects_session(safe.Op("bluetooth"), caps(session_iface="bnep0"))


def test_risk_local_unknown_reboot():
    assert not safe.affects_session(safe.Op("wifi_radio_off"), Capabilities())
    unknown = Capabilities(via_ssh=True)
    assert safe.affects_session(safe.Op("wifi_radio_off"), unknown)
    assert not safe.affects_session(safe.Op("bluetooth"), unknown)
    with pytest.raises(NetctlError):
        safe.risk(safe.Op("nonsense"), unknown)
    assert safe.risk(safe.Op("autoconnect", uuid=U2, enable=False), caps()).reboot
    assert not safe.risk(safe.Op("autoconnect", uuid=U2, enable=True), caps()).reboot
    assert safe.risk(safe.Op("forget", uuid=U2), caps()).reboot
    assert not safe.risk(safe.Op("forget", uuid=U2), Capabilities()).reboot


def _syntax_ok(script):
    # Скрипти виконуються лише на Linux-платах; на Windows Git-bash псує лапки довгого argv — перевірка там хибна.
    if sys.platform == "win32":
        return
    for shell in ("sh", "dash", "busybox"):
        exe = shutil.which(shell)
        if exe:
            argv = [exe, "sh", "-n", "-c", script] if shell == "busybox" else [exe, "-n", "-c", script]
            r = subprocess.run(argv, check=False, capture_output=True, text=True)
            assert r.returncode == 0, (shell, r.stderr)


def _embedded(script, name):
    """Дістає тіло згенерованого revert.sh/watchdog.sh зі скрипта."""
    found = {m.group(2): shlex.split(m.group(1))[0]
             for m in re.finditer(r"printf '%s\\n' (.*?); \} > \"\$D/(\w+\.sh)\"", script, re.DOTALL)}
    return found[name]


def test_guarded_nm_checkpoint_flow():
    g = safe.build_guarded(nm.build_priority([U1, U2], {U1: "eth0"}), "nm", 45, op_id=OID)
    s = g.script
    assert g.op_id == OID and len(safe.build_guarded(["true"]).op_id) == 16 and g.stdin is None
    assert "CheckpointCreate aouu 0 225 6" in s and "--method $NMD.CheckpointCreate '[]' 225 6" in s   # busctl і gdbus
    assert "CheckpointAdjustRollbackTimeout" in s and "CheckpointRollback" in _embedded(s, "revert.sh")
    assert "CheckpointDestroy" in safe.build_confirm(OID)
    # порядок: бекап → watchdog + квитанція → checkpoint → кроки → steps_done
    pos = [s.index(x) for x in ("cp -a", "systemd-run", 'wd_up" ] ||', "CheckpointCreate", "EDT_STEP 1")]
    pos.append(s.rindex("steps_done"))
    assert pos == sorted(pos)
    assert "-w 45" in s and "mkdir -m 700" in s and "mkdir -p" not in s and "setsid sh" in s
    assert "( trap '' HUP; exec sh" in s and "setsid -f" not in s
    assert "[[" not in s and "local " not in s and "function " not in s
    assert "abort nobackup" in s and "abort nowatchdog" in s and "EDT_ABORT notroot" in s
    assert "edt-net-*' -mmin +1440" in s
    _syntax_ok(s)
    wd, rv = _embedded(s, "watchdog.sh"), _embedded(s, "revert.sh")
    _syntax_ok(wd)
    _syntax_ok(rv)
    assert "T=45" in wd and 'touch "$D/wd_up"' in wd and "steps_done" in wd and "-lt 300" in wd
    assert 'mkdir "$D/decided"' in rv and "netplan generate" in rv and "netplan apply" not in rv
    assert 'cmp -s' in rv and "[ \"$u\" != lo ]" not in rv and "-w 30" in rv
    assert shlex.split(g.command)[:2] == ["sh", "-c"] and shlex.split(g.command)[2] == s


def test_guarded_file_only_and_wpa():
    f = safe.build_guarded(["true"], "nm", checkpoint=False)
    assert "CheckpointCreate" not in f.script
    _syntax_ok(f.script)
    g = safe.build_guarded([wpa.build_disconnect("wlan0")], "wpa", 15, ifname="wlan0")
    assert "wpa_supplicant" in g.script and "[ -s \"$D/wpa.conf\" ] || abort nobackup" in g.script
    assert "/proc/$p/cmdline" in g.script and "CheckpointCreate" not in g.script
    rv = _embedded(g.script, "revert.sh")
    assert "wpa_cli -i wlan0 reconfigure" in rv and "wpa_cli -i wlan0 reconnect" in rv
    _syntax_ok(g.script)
    _syntax_ok(rv)
    assert safe.build_guarded(["true"]).op_id != safe.build_guarded(["true"]).op_id


def test_guarded_secrets_via_stdin():
    c = nm.build_wifi_connect("a b';$(reboot)`x`\"", "pass;word$1", "wlan0")
    g = safe.build_guarded([c, "true"], "nm")
    assert "pass;word" not in g.script and "pass;word" not in g.command
    nonce = g.stdin.split("\n")[0][4:]
    assert g.stdin == f"EDT-{nonce}\npass;word$1\n" and g.secrets == ("pass;word$1",) and f"EDT-{nonce}" in g.script
    assert "IFS= read -r G1" in g.script and 'S1="$G1"' in g.script
    assert (g.script.index(f"EDT-{nonce}") < g.script.index("IFS= read -r G1") < g.script.index("exec </dev/null")
            < g.script.index("mkdir"))
    assert "pass;word" not in repr(g)
    _syntax_ok(g.script)
    step = g.script.split("EDT_STEP 1 ok")[0].split("if (\n", 1)[1].split("\n)", 1)[0]
    toks = shlex.split(step.split("; ", 1)[1])
    assert toks[4] == "a b';$(reboot)`x`\"" and toks[toks.index("password") + 1] == "$S1"


@pytest.mark.parametrize("kw", [{"timeout": 14}, {"timeout": 601}, {"backend": "x"}, {"op_id": "../etc"},
                                {"op_id": "deadbeef"}, {"ifname": "wlan0;id"}, {"backend": "wpa"}])
def test_guarded_validation(kw):
    with pytest.raises(NetctlError):
        safe.build_guarded(["true"], **kw)


@pytest.mark.parametrize("steps", [[], [""], ["true", "  \n"]])
def test_guarded_rejects_empty_commands(steps):
    with pytest.raises(NetctlError):
        safe.build_guarded(steps)


def test_confirm_status_revert_tokens():
    for b in (safe.build_confirm(OID), safe.build_status(OID), safe.build_revert_now(OID)):
        _syntax_ok(shlex.split(b)[2])
    c = shlex.split(safe.build_confirm(OID))[2]
    assert 'mkdir "$D/decided"' in c and "EDT_CONFIRMED" in c and "EDT_BUSY" in c and "revert.sh\" have" in c
    assert 'sh "$D/revert.sh"' in shlex.split(safe.build_revert_now(OID))[2]
    with pytest.raises(NetctlError):
        safe.build_confirm("x; rm -rf /")
    assert safe.parse_status("warning\nreverted\n") == "reverted" and safe.parse_status("") == "unknown"
    for t in ("pending", "confirmed", "reverting", "aborted"):
        assert safe.parse_status(t + "\r\n") == t
    assert safe.parse_decision("EDT_CONFIRMED") == "confirmed" and safe.parse_decision("EDT_BUSY") == "busy"
    assert safe.parse_decision("EDT_REVERTED") == "reverted" and safe.parse_decision("?") == "unknown"


def test_parse_guarded():
    o = safe.parse_guarded("EDT_ID=ab12cd34ab12cd34\nEDT_MODE=cp\nEDT_STEP 1 ok\nEDT_STEP 2 fail\nEDT_WARN adjust\n")
    assert o.op_id == "ab12cd34ab12cd34" and o.mode == "cp" and o.failed == [2] and o.applied and o.warnings == ["adjust"]
    a = safe.parse_guarded("EDT_ID=x\nEDT_ABORT nobackup\n")
    assert a.abort == "nobackup" and not a.applied
    assert safe.parse_guarded("EDT_ID=x\nEDT_REVERTED\nEDT_ABORT allfailed\n").reverted


def test_probe_is_posix():
    _syntax_ok(shlex.split(detect.PROBE_CMD)[2])


def _sh(cmd):
    """Запускає згенеровану shell-команду (sh -c '…') локально: вона торкається лише тестового каталогу в /tmp."""
    return subprocess.run(["sh", "-c", shlex.split(cmd)[2]], check=False, capture_output=True, text=True).stdout


@pytest.mark.skipif(_NO_SH, reason="немає sh")
def test_decision_protocol_is_atomic(tmp_path):
    """Функціональна перевірка підтвердження/статусу/відкату на штучному каталозі стану (без nmcli)."""
    import os
    oid = os.urandom(8).hex()
    d = f"/tmp/edt-net-{oid}"
    os.makedirs(d, mode=0o700)
    try:
        with open(f"{d}/mode", "w") as f:
            f.write("file\n")
        with open(f"{d}/revert.sh", "w") as f:
            f.write(f"D={d}\n" + _embedded(safe.build_guarded(["true"], "nm", op_id=oid).script, "revert.sh"))
        assert safe.parse_status(_sh(safe.build_status(oid))) == "pending"
        assert safe.parse_decision(_sh(safe.build_confirm(oid))) == "confirmed"
        assert safe.parse_decision(_sh(safe.build_confirm(oid))) == "confirmed"      # ідемпотентно
        assert safe.parse_status(_sh(safe.build_status(oid))) == "confirmed"
        out = _sh(safe.build_revert_now(oid))
        assert safe.parse_decision(out) == "confirmed" and not os.path.exists(f"{d}/reverted")   # рішення вже є
    finally:
        subprocess.run(["rm", "-rf", d], check=False)
    assert safe.parse_status(_sh(safe.build_status(oid))) == "unknown"


@pytest.mark.skipif(_NO_SH, reason="немає sh")
def test_guarded_stdin_marker_and_notroot():
    """Скрипт без маркера в stdin зупиняється до будь-яких змін; з маркером доходить до перевірки root."""
    import os
    g = safe.build_guarded([nm.build_wifi_connect("A", "12345678")], "nm")
    r = subprocess.run(["sh", "-c", shlex.split(g.command)[2]], input="only garbage\n", capture_output=True,
                       text=True, check=False)
    assert "EDT_ABORT stdin" in r.stdout and r.returncode == 1
    assert safe.parse_guarded(r.stdout).abort == "stdin" and "stdin" in safe.abort_message("stdin")
    if os.geteuid() != 0:                                  # під root скрипт пішов би далі — не запускаємо
        r2 = subprocess.run(["sh", "-c", shlex.split(g.command)[2]], input="sudo_pw\n" + g.stdin,
                            capture_output=True, text=True, check=False)
        assert "EDT_ABORT notroot" in r2.stdout


@pytest.mark.skipif(_NO_SH, reason="немає sh")
def test_failing_wpa_step_is_isolated_in_subshell(tmp_path):
    """`exit 1` у кроці wpa не має зупиняти весь скрипт: EDT_STEP fail, allfailed, відкат. wpa_cli — заглушка."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "wpa_cli").write_text("#!/bin/sh\nexit 1\n")
    (bindir / "wpa_cli").chmod(0o755)
    d = tmp_path / "state"
    d.mkdir()
    (d / "revert.sh").write_text("echo EDT_REVERTED\n")
    g = safe.build_guarded([wpa.build_connect("Net", "wlan0", "12345678")], "wpa", ifname="wlan0", op_id=OID)
    tail = g.script[g.script.index("fails=0"):]
    assert "if (\n" in tail and "if {" not in tail
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "D": str(d), "G1": "x"}
    r = subprocess.run(["sh", "-c", tail], capture_output=True, text=True, env=env, check=False)
    assert "EDT_STEP 1 fail" in r.stdout and "EDT_ABORT allfailed" in r.stdout and "EDT_REVERTED" in r.stdout
    assert (d / "steps_done").exists() and r.returncode == 4
    o = safe.parse_guarded(r.stdout)
    assert o.reverted and o.abort == "allfailed" and not o.applied


def test_cp_ordering_and_pending_check():
    g = safe.build_guarded(["true"], "nm", 45, op_id=OID)
    s = g.script
    rv, wd = _embedded(s, "revert.sh"), _embedded(s, "watchdog.sh")
    assert "T=45" in wd and "T+5" not in wd and "CheckpointAdjustRollbackTimeout" in s and "75 >/dev/null" in s
    assert rv.index("restore_radio\n  cpcall CheckpointRollback") > 0                  # радіо ДО rollback
    assert "RADIO_CHG" in rv and "reup wifi" in rv and "rfkill unblock wifi" in rv
    assert s.index("Checkpoints") < s.index("CheckpointCreate") and "abort pending" in s
    assert "trap '' HUP PIPE" in s
    _syntax_ok(s)
    _syntax_ok(rv)
    assert "очікує" in safe.abort_message("pending")


def test_new_risk_kinds():
    routed = caps(session_routed=True)
    assert safe.affects_session(safe.Op("wifi_radio_on"), routed)
    assert not safe.affects_session(safe.Op("wifi_radio_on"), caps())
    assert safe.affects_session(safe.Op("autoconnect", uuid=U2, enable=True), routed)
    assert not safe.affects_session(safe.Op("autoconnect", uuid=U2, enable=False), routed)
    assert not safe.affects_session(safe.Op("autoconnect", uuid=U2, enable=True), caps())


def test_tokens_left_and_ordering():
    assert safe.status_token("") == "" and safe.status_token("garbage") == "" and safe.status_token("unknown\n") == "unknown"
    assert safe.parse_left("pending\nleft=42\n") == 42 and safe.parse_left("pending\nleft=-3\n") == 0
    assert safe.parse_left("pending\nleft=wait\n") is None and safe.parse_left("pending\n") is None
    assert safe.decision_token("") == "" and safe.decision_token("EDT_UNKNOWN") == "unknown"
    assert safe.parse_decision("EDT_REVERTING") == "reverting" and safe.decision_token("EDT_REVERTED") == "reverted"
    s = safe.build_guarded(["true"], "nm", 45, op_id=OID).script
    assert s.index("CheckpointAdjustRollbackTimeout \"$(cat") < s.rindex('touch "$D/steps_done"')
    assert 'echo 45 > "$D/T"' in s and s.index("edt-net-*; do") < s.index("cp -a")
    wd = _embedded(s, "watchdog.sh")
    assert 'echo $$ > "$D/wd_pid"' in wd and 'echo "$i" > "$D/wd_i"' in wd
    rn = shlex.split(safe.build_revert_now(OID))[2]
    assert "EDT_REVERTING" in rn and "setsid sh" in rn and "trap '' HUP PIPE" in rn and "edt-net-$ID-rv" in rn
    c = shlex.split(safe.build_confirm(OID))[2]
    assert 'echo revert > "$D/decided/by"' in c and "EDT_REVERTING" in c and "trap '' HUP PIPE" in c
    for script in (rn, c, shlex.split(safe.build_status(OID))[2], s):
        _syntax_ok(script)
        if shutil.which("busybox"):
            r = subprocess.run(["busybox", "sh", "-n", "-c", script], capture_output=True, text=True, check=False)
            assert r.returncode == 0, r.stderr


def _run_in(cmd, bindir):
    """Як _sh, але з підставним PATH (заглушка systemd-run, щоб не запускати справжній)."""
    import os
    env = dict(os.environ, PATH=f"{bindir}:/usr/bin:/bin")
    return subprocess.run(["sh", "-c", shlex.split(cmd)[2]], check=False, capture_output=True, text=True,
                          env=env).stdout


@pytest.mark.skipif(_NO_SH or not shutil.which("setsid"), reason="немає sh/setsid")
def test_status_left_and_detached_revert(tmp_path):
    """left= рахується з лічильника сторожа; revert_now фіксує рішення і запускає revert.sh відокремлено."""
    import os
    import time
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "systemd-run").write_text("#!/bin/sh\nexit 1\n")
    (bindir / "systemd-run").chmod(0o755)
    oid = os.urandom(8).hex()
    d = f"/tmp/edt-net-{oid}"
    os.makedirs(d, mode=0o700)
    try:
        with open(f"{d}/T", "w") as f:
            f.write("60\n")
        out = _run_in(safe.build_status(oid), bindir)
        assert safe.parse_status(out) == "pending" and "left=wait" in out and safe.parse_left(out) is None
        open(f"{d}/steps_done", "w").close()
        with open(f"{d}/wd_i", "w") as f:
            f.write("15\n")
        assert safe.parse_left(_run_in(safe.build_status(oid), bindir)) == 45
        with open(f"{d}/revert.sh", "w") as f:
            f.write(f"D={d}\nsleep 0.2\ntouch \"$D/reverted\"\necho EDT_REVERTED\n")
        assert safe.parse_decision(_run_in(safe.build_revert_now(oid), bindir)) == "reverting"
        assert safe.parse_status(_run_in(safe.build_status(oid), bindir)) in ("reverting", "reverted")
        for _ in range(50):
            if os.path.exists(f"{d}/reverted"):
                break
            time.sleep(0.1)
        assert safe.parse_status(_run_in(safe.build_status(oid), bindir)) == "reverted"
        assert safe.parse_decision(_run_in(safe.build_revert_now(oid), bindir)) == "reverted"
    finally:
        subprocess.run(["rm", "-rf", d], check=False)


def _overlap_run(root):
    guard = safe._OVERLAP_GUARD.replace("/run/edt-net-* /tmp/edt-net-*", f"{root}/edt-net-*")
    script = 'D=/nonexistent\nabort() { echo "EDT_ABORT $1"; exit 3; }\n' + guard + "echo GO\n"
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=False).stdout.strip()


@pytest.mark.skipif(_NO_SH or not os.path.exists("/proc/self/cmdline"), reason="немає sh або /proc")
def test_overlap_guard_aborts_when_other_op_alive(tmp_path):
    """Захист від накладання: лише процес САМЕ тієї операції, нерішені/незавершені рішення, у межах T+420 с."""
    oid = "0123456789abcdef"
    other = tmp_path / f"edt-net-{oid}"
    other.mkdir()
    (other / "T").write_text("45\n")
    (other / "pid").write_text(f"{os.getpid()}\n")          # живий, але чужий процес (pytest) — PID перевикористано
    assert _overlap_run(tmp_path) == "GO"
    proc = subprocess.Popen(["sh", "-c", f"ID={oid}; sleep 30"])  # cmdline основного скрипта містить ID=<id>
    try:
        (other / "pid").write_text(f"{proc.pid}\n")
        assert "EDT_ABORT pending" in _overlap_run(tmp_path)
        old = time.time() - (45 + 421)
        os.utime(other / "pid", (old, old))                   # завислий старий каталог — не блокує
        assert _overlap_run(tmp_path) == "GO"
        (other / "pid").write_text(f"{proc.pid}\n")
        (other / "decided").mkdir()
        for by, reverted, verdict in (("confirm", False, "GO"), ("confirming", False, "EDT_ABORT pending"),
                                      ("revert", False, "EDT_ABORT pending"), ("revert", True, "GO"),
                                      ("abort", False, "GO")):
            (other / "decided" / "by").write_text(by + "\n")
            if reverted:
                (other / "reverted").touch()
            assert _overlap_run(tmp_path) == verdict, by
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.skipif(_NO_SH, reason="немає sh")
def test_confirm_cp_marks_confirming_until_destroy(tmp_path):
    """cp: до успішного CheckpointDestroy рішення — confirming (статус pending, revert_now → busy); невдалий
    Destroy → відкат, а не хибне «confirmed»."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    probe = tmp_path / "by_seen"
    (bindir / "busctl").write_text(f'#!/bin/sh\ncat "$D/decided/by" > {probe}\nexit "${{FAKE_RC:-0}}"\n')
    (bindir / "busctl").chmod(0o755)
    (bindir / "systemd-run").write_text("#!/bin/sh\nexit 1\n")
    (bindir / "systemd-run").chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:/usr/bin:/bin")
    oid = os.urandom(8).hex()
    d = f"/tmp/edt-net-{oid}"

    def run(cmd, **extra):
        return subprocess.run(["sh", "-c", "export D=" + d + "\n" + shlex.split(cmd)[2]], check=False,
                              capture_output=True, text=True, env=dict(env, **extra)).stdout

    def fresh():
        subprocess.run(["rm", "-rf", d], check=False)
        os.makedirs(d, mode=0o700)
        for name, text in (("mode", "cp"), ("cp", "/org/freedesktop/NetworkManager/Checkpoint/7"), ("dbus", "busctl")):
            with open(f"{d}/{name}", "w") as f:
                f.write(text + "\n")
        with open(f"{d}/revert.sh", "w") as f:
            f.write(f'D={d}\ntouch "$D/reverted"\necho EDT_REVERTED\n')

    try:
        fresh()
        assert safe.parse_decision(run(safe.build_confirm(oid))) == "confirmed"
        assert probe.read_text().strip() == "confirming", "під час Destroy рішення ще не «confirm»"
        assert safe.parse_status(run(safe.build_status(oid))) == "confirmed"
        fresh()
        assert safe.parse_decision(run(safe.build_confirm(oid), FAKE_RC="1")) == "reverting"
        assert safe.parse_status(run(safe.build_status(oid))) in ("reverting", "reverted")
        fresh()
        os.makedirs(f"{d}/decided")
        with open(f"{d}/decided/by", "w") as f:
            f.write("confirming\n")
        assert safe.parse_status(run(safe.build_status(oid))) == "pending"
        assert safe.parse_decision(run(safe.build_revert_now(oid))) == "busy"
    finally:
        subprocess.run(["rm", "-rf", d], check=False)


@pytest.mark.skipif(_NO_SH, reason="немає sh")
def test_steps_skip_after_decision_and_revert_waits_for_steps():
    s = safe.build_guarded(["true", "true"], "nm", 45, op_id=OID).script
    assert 'if [ -d "$D/decided" ]; then echo "EDT_STEP 1 skip"' in s
    assert 'if [ -d "$D/decided" ]; then echo "EDT_STEP 2 skip"' in s
    rv = _embedded(s, "revert.sh")
    wait = 'while [ ! -e "$D/steps_done" ] && kill -0 "$(cat "$D/pid" 2>/dev/null)" 2>/dev/null && [ "$n" -lt 300 ]'
    assert wait in rv and rv.index('echo revert > "$D/decided/by"') < rv.index(wait) < rv.index("MODE=")
    _syntax_ok(s)
    _syntax_ok(rv)


@pytest.mark.skipif(_NO_SH, reason="немає sh")
def test_status_reports_dead_watchdog():
    oid = os.urandom(8).hex()
    d = f"/tmp/edt-net-{oid}"
    os.makedirs(d, mode=0o700)
    try:
        assert not safe.watchdog_dead(_sh(safe.build_status(oid))), "сторож ще не стартував"
        open(f"{d}/wd_up", "w").close()
        with open(f"{d}/wd_pid", "w") as f:
            f.write(f"{os.getpid()}\n")
        assert not safe.watchdog_dead(_sh(safe.build_status(oid)))
        with open(f"{d}/wd_pid", "w") as f:
            f.write("999999999\n")
        out = _sh(safe.build_status(oid))
        assert safe.parse_status(out) == "pending" and safe.watchdog_dead(out)
        os.makedirs(f"{d}/decided")
        with open(f"{d}/decided/by", "w") as f:
            f.write("confirm\n")
        assert not safe.watchdog_dead(_sh(safe.build_status(oid))), "після рішення сторож не потрібен"
    finally:
        subprocess.run(["rm", "-rf", d], check=False)
