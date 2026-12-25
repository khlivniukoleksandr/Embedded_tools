"""netctl.runner: SshRunner/LocalRunner на фейках (жодних реальних SSH/sudo)."""
import subprocess

from ssh.netctl import runner
from ssh.netctl.runner import LocalRunner, SshRunner, build_payload, sudo_wrap


class FakeChannel:
    def __init__(self, status=0, data=b"", exc=None, write_exc=None):
        self.status = status
        self.combined = False
        self.shutdown = False
        self.closed = False
        self._chunks = [data[i:i + 4] for i in range(0, len(data), 4)] if data else []
        self.exc = exc
        self.write_exc = write_exc

    def recv(self, n):
        if self._chunks:
            return self._chunks.pop(0)
        if self.exc:
            raise self.exc
        return b""

    def close(self):
        self.closed = True

    def set_combine_stderr(self, v):
        self.combined = v

    def shutdown_write(self):
        if self.write_exc:
            raise self.write_exc
        self.shutdown = True

    def recv_exit_status(self):
        return self.status


class FakeOut:
    def __init__(self, channel):
        self.channel = channel


class FakeIn:
    def __init__(self, channel):
        self.channel = channel
        self.written = ""

    def write(self, s):
        self.written += s

    def flush(self):
        pass


class FakeClient:
    def __init__(self, data=b"ok\n", status=0, exc=None, write_exc=None):
        self.calls = []
        self.data, self.status, self.exc, self.write_exc = data, status, exc, write_exc

    def exec_command(self, command, get_pty=False, timeout=None):
        ch = FakeChannel(self.status, self.data, self.exc, self.write_exc)
        self.stdin = FakeIn(ch)
        self.channel = ch
        self.calls.append((command, get_pty, timeout))
        return self.stdin, FakeOut(ch), None


def test_payload_and_wrap():
    assert build_payload("pw", True, "EDT-1\ns\n") == "pw\nEDT-1\ns\n"
    assert build_payload("pw", False, "x") == "x"
    assert build_payload(None, True, "x") == "x" and build_payload("pw", True, None) == "pw\n"
    assert sudo_wrap("a || b") == "sudo -S -p '' sh -c 'a || b'"
    assert sudo_wrap("it's") == "sudo -S -p '' sh -c 'it'\"'\"'s'"


def test_ssh_runner_sudo_flow_and_scrub():
    cl = FakeClient(b"hello sudopw123 s3cret\n", 0)
    r = SshRunner(cl, "sudopw123", timeout=30)
    code, out = r("LC_ALL=C nmcli x || true", True, "EDT-1\ns3cret\n")
    assert code == 0 and out == "hello *** ***\n"
    assert cl.calls == [("sudo -S -p '' sh -c 'LC_ALL=C nmcli x || true'", False, 30)]
    assert cl.stdin.written == "sudopw123\nEDT-1\ns3cret\n" and cl.channel.shutdown and cl.channel.combined


def test_ssh_runner_root_nosudo_nopasswd():
    cl = FakeClient()
    SshRunner(cl, "pw", is_root=True)("echo hi", True, "EDT-1\nx\n")
    assert cl.calls[0][0] == "sh -c 'echo hi'" and cl.stdin.written == "EDT-1\nx\n"   # root: без sudo і без пароля
    SshRunner(cl, "pw")("echo hi", False)
    assert cl.calls[1][0] == "sh -c 'echo hi'" and cl.stdin.written == "" and cl.channel.shutdown
    SshRunner(cl, None)("echo hi", True, "EDT-2\nx\n")                            # NOPASSWD: лише stdin команди
    assert cl.calls[2][0].startswith("sudo -S") and cl.stdin.written == "EDT-2\nx\n"


def test_ssh_runner_timeout_and_errors():
    code, msg = SshRunner(FakeClient(exc=TimeoutError()), "pw")("x", True)
    assert code == -1 and msg
    code, msg = SshRunner(FakeClient(exc=RuntimeError("boom pw")), "pw")("x", True)
    assert code == -1 and "RuntimeError" in msg and "boom" not in msg


def test_ssh_validate_sudo():
    cl = FakeClient(status=0)
    assert SshRunner(cl, "pw").validate_sudo() and cl.calls[0][0] == "sudo -S -p '' -v" and cl.stdin.written == "pw\n"
    assert not SshRunner(FakeClient(status=1), "pw").validate_sudo()
    cl2 = FakeClient()
    assert SshRunner(cl2, None).validate_sudo() and cl2.calls[0][0] == "sudo -n -v"
    assert SshRunner(FakeClient(status=1), "pw", is_root=True).validate_sudo()


def test_local_runner(monkeypatch):
    seen = {}

    def fake_run(argv, input=None, capture_output=None, text=None, timeout=None, check=None):
        seen.update(argv=argv, input=input, timeout=timeout)
        return subprocess.CompletedProcess(argv, 3, "out sudopw123\n", "err\n")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    r = LocalRunner("sudopw123", timeout=9, is_root=False)
    assert r("echo a; echo b", True, "EDT-1\nz\n") == (3, "out ***\nerr\n".replace("***", "***"))
    assert seen["argv"] == ["sudo", "-S", "-p", "", "sh", "-c", "echo a; echo b"] and seen["input"] == "sudopw123\nEDT-1\nz\n"
    r("id", True)
    assert seen["argv"][-1] == "exec </dev/null\nid"
    LocalRunner("sudopw123", is_root=True)("id", True)
    assert seen["argv"] == ["sh", "-c", "id"] and seen["input"] == ""
    LocalRunner(None, is_root=False)("id", False)
    assert seen["argv"] == ["sh", "-c", "id"]
    assert LocalRunner("sudopw123", is_root=False).validate_sudo() is False       # returncode 3 у фейку


def test_local_runner_timeout(monkeypatch):
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("x", 1)

    monkeypatch.setattr(runner.subprocess, "run", boom)
    assert LocalRunner(is_root=True)("x", False)[0] == -1


def test_short_secrets_not_scrubbed_and_sudo_pw_only_with_sudo():
    out = "EDT_ID=0a1b2c3d\nEDT_STEP 1 ok\n11:22:33:44:55:66\n"
    cl = FakeClient(out.encode())
    assert SshRunner(cl, "1")("x", True, "EDT-1\n1\n") == (0, out)                # короткі значення не чіпаємо
    long_pw = "secret-pw"
    r = SshRunner(FakeClient(b"user said secret-pw"), long_pw)
    assert "secret-pw" not in r("x", True)[1]
    assert r("x", False)[1] == "user said secret-pw"                                   # sudo не використано — не скрабимо


def test_nopasswd_sudo_stdin_isolated_and_closed_socket_ignored():
    cl = FakeClient()
    SshRunner(cl, "pw")("echo hi", True)
    assert cl.calls[0][0] == "sudo -S -p '' sh -c 'exec </dev/null\necho hi'"
    cl2 = FakeClient(b"done\n", write_exc=OSError("Socket is closed"))
    assert SshRunner(cl2, "pw")("echo hi", False) == (0, "done\n")
