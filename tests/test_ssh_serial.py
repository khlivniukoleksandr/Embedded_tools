"""Serial-порт плати по SSH: агент (termios на pty), кадри, реальний SSH-канал (тестовий paramiko-сервер),
інтеграція з Serial-монітором."""
import json
import os
import select
import socket
import subprocess
import sys
import threading

import paramiko
import pytest

if not sys.platform.startswith("linux"):
    pytest.skip("pty / termios — лише Linux", allow_module_level=True)
import pty  # noqa: E402

from conftest import pump  # noqa: E402
from serial_tools import ssh_serial  # noqa: E402
from serial_tools.ssh_serial import FrameReader, LocalExec, RemotePortLister, SshSerialWorker, agent_command, frame


def test_frames_roundtrip_and_split():
    r = FrameReader()
    blob = frame(b"D", b"x" * 70000) + frame(b"Q")
    got = []
    for i in range(0, len(blob), 777):         # кадри приходять шматками
        got += r.feed(blob[i:i + 777])
    assert [k for k, _ in got] == [b"D", b"D", b"Q"]
    assert b"".join(b for k, b in got if k == b"D") == b"x" * 70000


def test_agent_list_is_json():
    out = subprocess.run(["/bin/sh", "-c", agent_command("list")], capture_output=True, text=True, timeout=20)
    info = json.loads(out.stdout)
    assert "ports" in info and "groups" in info
    assert all(not p["device"].startswith("/dev/ttyS") or p for p in info["ports"])


def _run_worker(qapp, worker, master, steps):
    ev = []
    got = []
    worker.data.connect(lambda d, t: got.append(d))
    worker.opened.connect(lambda: ev.append("open"))
    worker.error.connect(lambda e: ev.append("err:" + e))
    worker.closed.connect(lambda r: ev.append("closed:" + r))
    worker.start()
    for _ in range(50):
        pump(0.1)
        if ev:
            break
    steps(worker, got, ev)
    worker.stop()
    worker.wait(5000)
    pump(0.2)
    return ev, got


def test_worker_reads_writes_over_pty(qapp):
    master, slave = pty.openpty()
    dev = os.ttyname(slave)

    def steps(w, got, ev):
        assert ev == ["open"], ev
        os.write(master, b"boot: hello\n")
        pump(0.4)
        w.write(b"AT\r\n")
        w.set_dtr(True)
        w.pulse_reset("esp")
        w.send_break(0.01)
        pump(0.5)
        assert select.select([master], [], [], 1)[0]
        assert os.read(master, 100) == b"AT\r\n"

    ev, got = _run_worker(qapp, SshSerialWorker("pi", dev, 74880, transport="local"), master, steps)
    assert b"".join(got) == b"boot: hello\n"
    assert ev[-1] == "closed:"
    os.close(master)
    os.close(slave)


def test_worker_missing_port_hint(qapp):
    w = SshSerialWorker("pi", "/dev/ttyNOPE0", 115200, transport="local")
    ev, _ = _run_worker(qapp, w, None, lambda *a: None)
    assert any("не знайдено" in e for e in ev), ev
    assert ev[-1] == "closed:error"


def test_worker_port_busy(qapp):
    import fcntl
    master, slave = pty.openpty()
    dev = os.ttyname(slave)
    fd = os.open(dev, os.O_RDWR | os.O_NOCTTY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        ev, _ = _run_worker(qapp, SshSerialWorker("pi", dev, 115200, transport="local"), master, lambda *a: None)
    finally:
        os.close(fd)
    assert any("зайнятий" in e for e in ev), ev
    os.close(master)
    os.close(slave)


def test_python_missing_hint(qapp, monkeypatch):
    monkeypatch.setattr(ssh_serial, "agent_command",
                        lambda *a, python="python3": "exec no-such-python-binary -c x")
    w = SshSerialWorker("pi", "/dev/ttyUSB0", 115200, transport="local")
    ev, _ = _run_worker(qapp, w, None, lambda *a: None)
    assert any("python3" in e for e in ev), ev


def test_error_hints():
    assert "dialout" in ssh_serial.error_hint("perm", "", "/dev/ttyUSB0", "pi", "pi")
    assert "raspi-config" in ssh_serial.error_hint("busy", "", "/dev/ttyAMA0", "pi", "pi", ["agetty (pid 1)"])
    assert ssh_serial.parse_ssh_url("ssh://Pi #1/dev/ttyUSB0") == ("Pi #1", "/dev/ttyUSB0")


# ------------------------------------------------------------------ справжній SSH (paramiko-сервер)
class _Server(paramiko.ServerInterface):
    def __init__(self):
        self.cmd = None
        self.ready = threading.Event()

    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL if password == "secret" else paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return "password"

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        self.cmd = command.decode()
        self.ready.set()
        return True


def _serve_one(sock, host_key):
    conn, _ = sock.accept()
    t = paramiko.Transport(conn)
    t.add_server_key(host_key)
    srv = _Server()
    t.start_server(server=srv)
    chan = t.accept(10)
    if chan is None:
        return
    srv.ready.wait(10)
    proc = subprocess.Popen(["/bin/sh", "-c", srv.cmd], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, bufsize=0)

    def to_proc():
        while True:
            d = chan.recv(65536)
            if not d:
                break
            proc.stdin.write(d)
        proc.stdin.close()

    threading.Thread(target=to_proc, daemon=True).start()
    while True:
        d = os.read(proc.stdout.fileno(), 65536)
        if not d:
            break
        chan.sendall(d)
    err = proc.stderr.read()
    if err:
        chan.sendall_stderr(err)
    chan.send_exit_status(proc.wait())
    chan.close()
    t.close()


@pytest.fixture
def ssh_profile(tmp_path, monkeypatch):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(4)
    port = sock.getsockname()[1]
    key = paramiko.RSAKey.generate(2048)

    def loop():
        while True:
            try:
                threading.Thread(target=_serve_one, args=(sock, key), daemon=True).start()
                return
            except OSError:
                return

    from ssh import profiles_io
    prof = {"host": "127.0.0.1", "port": port, "username": "tester", "auth_type": "password",
            "password": "secret", "key_path": ""}
    monkeypatch.setattr(profiles_io, "load_profiles", lambda force=False: {"bench-pi": dict(prof)})
    yield "bench-pi", loop
    sock.close()


def test_real_ssh_list_and_stream(qapp, ssh_profile):
    name, serve = ssh_profile
    serve()
    lister = RemotePortLister(name)
    res = []
    lister.done.connect(lambda info: res.append(info))
    lister.failed.connect(lambda e: res.append("fail:" + e))
    lister.start()
    for _ in range(100):
        pump(0.1)
        if res:
            break
    lister.wait(3000)
    assert res and isinstance(res[0], dict), res
    assert res[0]["ssh_host"] == "127.0.0.1"

    serve()
    master, slave = pty.openpty()
    dev = os.ttyname(slave)

    def steps(w, got, ev):
        assert ev == ["open"], ev
        os.write(master, b"temp=21.5\n")
        pump(0.5)
        w.write(b"ping\n")
        pump(0.5)
        assert select.select([master], [], [], 1)[0] and os.read(master, 100) == b"ping\n"

    ev, got = _run_worker(qapp, SshSerialWorker(name, dev, 115200), master, steps)
    assert b"".join(got) == b"temp=21.5\n"
    os.close(master)
    os.close(slave)


def test_monitor_ssh_mode(qapp, monkeypatch):
    """Режим «Порт плати по SSH» у Serial-моніторі: підключення, дані в терміналі, відключення."""
    monkeypatch.setitem(ssh_serial.TRANSPORTS, "ssh", LocalExec)
    from ssh import profiles_io
    monkeypatch.setattr(profiles_io, "load_profiles", lambda force=False: {"bench-pi": {"host": "x"}})
    from serial_tools.monitor import SerialMonitorPage
    page = SerialMonitorPage()
    master, slave = pty.openpty()
    dev = os.ttyname(slave)
    page.show_ssh_board("bench-pi")
    for _ in range(50):
        pump(0.1)
        if page._ssh_lister and page._ssh_lister.isFinished():
            break
    assert page.conn_mode() == "ssh"
    assert page.ssh_profile_combo.currentData() == "bench-pi"
    page.ssh_port_combo.setText(dev)
    page.connect_port()
    for _ in range(50):
        pump(0.1)
        if page.is_connected():
            break
    assert page.is_connected()
    os.write(master, b"hello monitor\n")
    pump(0.6)
    assert "hello monitor" in page.term.toPlainText()
    page.toggle_connection()
    for _ in range(30):
        pump(0.1)
        if page.worker is None:
            break
    assert page.worker is None
    page.shutdown()
    os.close(master)
    os.close(slave)
