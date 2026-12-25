"""Сервіси: пароль sudo для дій і живого журналу йде лише у stdin каналу, не в команду (без SSH)."""

import pytest

from ssh import service_manager as sm

SUDO_PW = "s3cret-sudo"


class FakeStdin:
    def __init__(self, channel):
        self.channel = channel
        self.written = ""

    def write(self, data):
        self.written += data

    def flush(self):
        pass


class FakeStream:
    def __init__(self, data, channel):
        self._data = data
        self.channel = channel

    def read(self):
        return self._data


class FakeExecChannel:
    def __init__(self, code):
        self.code = code
        self.write_closed = False

    def settimeout(self, _t):
        pass

    def recv_exit_status(self):
        return self.code

    def shutdown_write(self):
        self.write_closed = True


class ExecClient:
    """exec_command як у paramiko.SSHClient; out може містити пароль (sudo повторює його у виводі)."""

    def __init__(self, out=b"ok\n", err=b"", code=0):
        self.out, self.err, self.code = out, err, code
        self.calls = []
        self.stdin = None

    def exec_command(self, cmd, get_pty=False, timeout=None):
        ch = FakeExecChannel(self.code)
        self.stdin = FakeStdin(ch)
        self.calls.append((cmd, get_pty))
        return self.stdin, FakeStream(self.out, ch), FakeStream(self.err, ch)


class FakeChannel:
    """Канал для потоку журналу: віддає підготовлені шматки, записує все, що надіслано у stdin."""

    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.cmd = None
        self.sent = b""
        self.closed = False
        self.write_closed = False
        self.pty = False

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
    def __init__(self, channel):
        self.channel = channel

    def get_transport(self):
        client = self

        class Transport:
            def is_active(self):
                return True

            def open_session(self, timeout=None):
                return client.channel

        return Transport()


def run_cmd_thread(client, pw):
    t = sm.CmdThread(
        client,
        "systemctl restart 'robot-bridge.service'",
        tag="action",
        sudo_password=pw,
    )
    got = []
    t.done.connect(lambda code, out, tag: got.append((code, out, tag)))
    t.run()
    return got[0]


def test_cmd_thread_sudo_password_only_on_stdin(qapp):
    client = ExecClient(out=b"done\n", err=f"[sudo] echo {SUDO_PW}\n".encode())
    code, out, tag = run_cmd_thread(client, SUDO_PW)
    cmd, pty = client.calls[0]
    assert SUDO_PW not in cmd and not pty
    assert cmd.startswith("sudo -S -p '' sh -c ") and "systemctl restart" in cmd
    assert client.stdin.written == SUDO_PW + "\n" and client.stdin.channel.write_closed
    assert (code, tag) == (0, "action") and SUDO_PW not in out and "done" in out


def test_cmd_thread_without_sudo_unchanged(qapp):
    client = ExecClient(out=b"active\n")
    code, out, _tag = run_cmd_thread(client, None)
    assert client.calls[0] == ("systemctl restart 'robot-bridge.service'", False)
    assert client.stdin.written == "" and (code, out) == (0, "active\n")


def test_cmd_thread_wrong_password_still_detected(qapp):
    # без pty sudo пише «Sorry, try again» / «incorrect password attempt» у stderr — UI шукає ці фрази
    client = ExecClient(
        out=b"", err=b"Sorry, try again.\nsudo: 1 incorrect password attempt\n", code=1
    )
    code, out, _tag = run_cmd_thread(client, "wrong-password")
    assert code == 1 and "incorrect password" in out.lower()


@pytest.mark.parametrize("pw", [SUDO_PW, None])
def test_journal_thread_stream(qapp, pw):
    ch = FakeChannel(
        [
            b"2026-12-24T10:00:00+0200 rpi bridge[5]: start",
            f"ed {SUDO_PW}\nnext\n".encode(),
        ]
    )
    t = sm.JournalThread(StreamClient(ch), "robot-bridge.service", 200, pw)
    chunks, ended = [], []
    t.chunk.connect(chunks.append)
    t.ended.connect(ended.append)
    t.run()
    assert not ch.pty and SUDO_PW not in ch.cmd
    assert (
        "journalctl -u robot-bridge.service -n 200 -f --no-pager -o short-iso" in ch.cmd
    )
    assert ch.sent == (f"{SUDO_PW}\n".encode() if pw else b"")
    assert ch.cmd.startswith("sudo -S -p '' sh -c " if pw else "sh -c ")
    text = "\n".join(chunks)
    # шматки склеюються по межі рядка; пароль вирізається лише якщо його передавали
    assert text == (
        "2026-12-24T10:00:00+0200 rpi bridge[5]: started "
        + ("***" if pw else SUDO_PW)
        + "\nnext"
    )
    assert ended and ch.closed


def test_journal_thread_stop_sends_eof(qapp):
    ch = FakeChannel([])
    t = sm.JournalThread(StreamClient(ch), "x.service", 10, None)
    t.channel = ch
    t.stop()
    assert ch.write_closed and ch.closed


def test_no_password_on_argv_left_in_service_manager():
    import inspect

    src = inspect.getsource(sm)
    assert "| sudo -S" not in src
