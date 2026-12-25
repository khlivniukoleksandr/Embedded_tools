"""Пароль sudo не потрапляє в команду (argv на платі): docker-логи, GPIO, run_sudo_command (без SSH)."""

import inspect
import pathlib
import re

from ssh import docker_panel, gpio_panel
from ssh import workspace as ws

PW = "s3cret-sudo"


class FakeStdin:
    def __init__(self):
        self.written = ""
        self.write_closed = False
        self.channel = self

    def write(self, data):
        self.written += data

    def flush(self):
        pass

    def shutdown_write(self):
        self.write_closed = True


class FakeStream:
    def __init__(self, data, code=0):
        self._data, self.code = data, code
        self.channel = self

    def read(self):
        return self._data

    def recv_exit_status(self):
        return self.code


class ExecClient:
    def __init__(self, out=b"", err=b"", code=0):
        self.out, self.err, self.code = out, err, code
        self.calls = []
        self.stdin = FakeStdin()

    def exec_command(self, cmd, get_pty=False, timeout=None):
        self.calls.append((cmd, get_pty))
        return self.stdin, FakeStream(self.out, self.code), FakeStream(self.err, self.code)


class Host:
    """Мінімум SSHFileManager для run_sudo_command."""

    def __init__(self, client, pw=PW):
        self.ssh_client, self._pw = client, pw

    def _get_sudo_password(self):
        return self._pw


def run_sudo(client, cmd="mv -n -- a b", pw=PW):
    return ws.SSHFileManager.run_sudo_command(Host(client, pw), cmd)


def test_run_sudo_password_only_on_stdin():
    c = ExecClient(out=b"ok\n", err=f"[sudo] {PW}\n".encode())
    code, out, err = run_sudo(c)
    cmd, pty = c.calls[0]
    assert PW not in cmd and not pty and cmd.startswith("sudo -S -p '' sh -c ")
    assert "mv -n -- a b" in cmd
    assert c.stdin.written == PW + "\n" and c.stdin.write_closed
    assert (code, out) == (0, "ok") and PW not in err


def test_run_sudo_wrong_password_keeps_error_and_code():
    c = ExecClient(err=b"Sorry, try again.\nsudo: incorrect password attempt\n", code=1)
    code, out, err = run_sudo(c)
    assert code == 1 and out == "" and "incorrect password" in err and "Sorry, try again." in err


def test_run_sudo_cancelled_password_raises():
    import pytest

    with pytest.raises(RuntimeError):
        run_sudo(ExecClient(), pw=None)


def test_run_sudo_no_connection_raises():
    import pytest

    with pytest.raises(ConnectionError):
        ws.SSHFileManager.run_sudo_command(Host(None), "true")


class FakeChannel:
    def __init__(self, chunks):
        self.chunks, self.cmd, self.sent = list(chunks), None, b""
        self.closed = self.write_closed = self.pty = False

    def get_pty(self, **_kw):
        self.pty = True

    def set_combine_stderr(self, _on):
        pass

    def exec_command(self, cmd):
        self.cmd = cmd

    def sendall(self, data):
        self.sent += data

    def settimeout(self, _t):
        pass

    def recv(self, _n):
        return self.chunks.pop(0) if self.chunks else b""

    def exit_status_ready(self):
        return not self.chunks

    def recv_ready(self):
        return bool(self.chunks)

    def shutdown_write(self):
        self.write_closed = True

    def close(self):
        self.closed = True


class StreamClient:
    def __init__(self, ch):
        self.ch = ch

    def get_transport(self):
        ch = self.ch

        class T:
            def is_active(self):
                return True

            def open_session(self, timeout=None):
                return ch

        return T()


def test_docker_log_stream_password_only_on_stdin(qapp):
    ch = FakeChannel([f"line {PW} one\n".encode(), b"two\n"])
    t = docker_panel.LogStreamThread(StreamClient(ch), "docker logs -f x 2>&1", PW)
    got, ended = [], []
    t.chunk.connect(got.append)
    t.ended.connect(ended.append)
    t.run()
    assert PW not in ch.cmd and not ch.pty and ch.cmd.startswith("sudo -S -p '' sh -c ")
    assert ch.sent == (PW + "\n").encode()
    text = "\n".join(got)
    assert PW not in text and "one" in text and "two" in text
    assert ended and ch.closed


def test_docker_log_stream_without_sudo_sends_nothing(qapp):
    ch = FakeChannel([b"a\n"])
    t = docker_panel.LogStreamThread(StreamClient(ch), "docker logs -f x 2>&1", None)
    t.run()
    assert ch.sent == b"" and not ch.cmd.startswith("sudo")


def test_docker_log_stream_stop_sends_eof(qapp):
    ch = FakeChannel([])
    t = docker_panel.LogStreamThread(StreamClient(ch), "x", PW)
    t.channel = ch
    t.stop()
    assert ch.write_closed and ch.closed


def test_gpio_refresh_uses_stdin_password():
    src = inspect.getsource(gpio_panel.GpioPanel.refresh)
    assert "sudo_password=pw" in src and "shlex" not in src and "sudo -S" not in src


def test_no_password_piped_into_sudo_in_ssh_sources():
    root = pathlib.Path(ws.__file__).parent
    bad = re.compile(r"\|\s*sudo\s+-S")
    hits = [
        f"{p.name}:{i}"
        for p in root.rglob("*.py")
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if bad.search(line)
    ]
    assert hits == []
