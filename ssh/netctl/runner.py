"""Реальні виконавці команд для netctl (синхронні, без Qt — UI викликає їх з робочого потоку).

Контракт stdin (див. models.Runner): [«пароль_sudo\\n» — лише якщо додано sudo і пароль відомий] + stdin команди,
потім закриття запису. Скрипти netctl самі знаходять свій блок за маркером EDT-<nonce>, тому NOPASSWD sudo чи
закешований timestamp (sudo нічого не читає) не ламають передачу секретів. Команди з sudo виконуються як
`sudo -S -p '' sh -c '<cmd>'` (так працюють `||`, `;`, префікси `VAR=x`). Без pty.

Рекомендація: перед першою зміною викличте validate_sudo(): при помилковому паролі кожен виклик із маркерними
рядками рахується sudo як нова спроба (pam_faillock). Пароль sudo вирізається з виводу; повідомлення про
помилки не містять секретів."""
from __future__ import annotations

import os
import shlex
import subprocess
from typing import Any

from core.i18n import _T

from .models import scrub

_TIMEOUT_CODE = -1


def sudo_wrap(cmd: str) -> str:
    """Команда для sudo без pty і без запиту: `sudo -S -p '' sh -c '<cmd>'`."""
    return "sudo -S -p '' sh -c " + shlex.quote(cmd)


def build_payload(sudo_password: str | None, use_sudo: bool, stdin: str | None) -> str:
    """Що писати у stdin процесу: пароль sudo (якщо потрібен і відомий) + stdin команди."""
    return (f"{sudo_password}\n" if use_sudo and sudo_password is not None else "") + (stdin or "")


MIN_SCRUB_LEN = 6


def _scrub_output(out: str, sudo_password: str | None, stdin: str | None, use_sudo: bool) -> str:
    """Прибирає з виводу пароль sudo (лише якщо sudo використано) та значення секретів зі stdin (крім маркера EDT-…).
    Короткі значення (< 6 символів) не чіпаємо: інакше «1» зіпсує EDT_ID, UUID, MAC та номери кроків."""
    values = [sudo_password or ""] if use_sudo else []
    values += [ln for ln in (stdin or "").splitlines() if ln and not ln.startswith("EDT-")]
    return scrub(out, [v for v in values if len(v) >= MIN_SCRUB_LEN])


def _wrap(cmd: str, use_sudo: bool, stdin: str | None) -> str:
    """sudo → `sudo -S -p '' sh -c …` (без stdin: `exec </dev/null`, щоб непрочитаний пароль не став stdin команди
    при NOPASSWD); без sudo → `sh -c …` (не залежимо від login-shell користувача: fish/csh)."""
    if use_sudo:
        return sudo_wrap(cmd if stdin is not None else "exec </dev/null\n" + cmd)
    return "sh -c " + shlex.quote(cmd)


class SshRunner:
    """Runner поверх paramiko.SSHClient (get_pty=False, stderr об'єднано зі stdout).

    sudo_password=None — для NOPASSWD sudo (пароль не пишеться); is_root=True — sudo не додається (Capabilities.is_root).
    timeout — таймаут читання каналу (с без жодних даних); при перевищенні → (-1, повідомлення)."""

    def __init__(self, client: Any, sudo_password: str | None = None, is_root: bool = False, timeout: float = 120.0):
        self.client = client
        self.sudo_password = sudo_password
        self.is_root = is_root
        self.timeout = timeout

    def _exec(self, command: str, payload: str) -> tuple[int, str]:
        buf = bytearray()
        failure = ""
        stdout = None
        try:
            stdin_f, stdout, _stderr = self.client.exec_command(command, get_pty=False, timeout=self.timeout)
            stdout.channel.set_combine_stderr(True)
            try:                    # швидка команда може завершитись до запису stdin («Socket is closed»)
                if payload:
                    stdin_f.write(payload)
                    stdin_f.flush()
                stdin_f.channel.shutdown_write()
            except OSError:
                pass
            while True:
                chunk = stdout.channel.recv(65536)
                if not chunk:
                    break
                buf += chunk
            code = int(stdout.channel.recv_exit_status())
        except TimeoutError:
            failure = _T("Час очікування відповіді вичерпано")
        except Exception as e:   # noqa: BLE001 — обрив/SSHException: повідомляємо лише тип (без секретів)
            failure = f"{_T('Помилка SSH')}: {type(e).__name__}"
        text = buf.decode("utf-8", "replace")
        if failure:
            try:
                if stdout is not None:
                    stdout.channel.close()
            except Exception:   # noqa: BLE001, S110
                pass
            return _TIMEOUT_CODE, (text + "\n" if text and not text.endswith("\n") else text) + failure
        return code, text

    def __call__(self, cmd: str, sudo: bool, stdin: str | None = None) -> tuple[int, str]:
        use_sudo = sudo and not self.is_root
        code, out = self._exec(_wrap(cmd, use_sudo, stdin), build_payload(self.sudo_password, use_sudo, stdin))
        return code, _scrub_output(out, self.sudo_password, stdin, use_sudo)

    def validate_sudo(self) -> bool:
        """Перевіряє sudo ОДНИМ викликом `sudo -S -v` (лише пароль, без маркерів). root → True."""
        if self.is_root:
            return True
        if self.sudo_password is None:
            return self._exec("sudo -n -v", "")[0] == 0
        return self._exec("sudo -S -p '' -v", f"{self.sudo_password}\n")[0] == 0


class LocalRunner:
    """Runner для локальної машини (subprocess); sudo -S лише якщо не root."""

    def __init__(self, sudo_password: str | None = None, timeout: float = 120.0, is_root: bool | None = None):
        self.sudo_password = sudo_password
        self.timeout = timeout
        self.is_root = (getattr(os, "geteuid", lambda: 1)() == 0) if is_root is None else is_root

    def _run(self, argv: list[str], payload: str) -> tuple[int, str]:
        try:
            r = subprocess.run(argv, input=payload, capture_output=True, text=True, timeout=self.timeout, check=False)
        except subprocess.TimeoutExpired:
            return _TIMEOUT_CODE, _T("Час очікування відповіді вичерпано")
        except OSError as e:
            return _TIMEOUT_CODE, f"{_T('Помилка запуску')}: {type(e).__name__}"
        return r.returncode, (r.stdout or "") + (r.stderr or "")

    def __call__(self, cmd: str, sudo: bool, stdin: str | None = None) -> tuple[int, str]:
        use_sudo = sudo and not self.is_root
        inner = cmd if (stdin is not None or not use_sudo) else "exec </dev/null\n" + cmd
        argv = ["sudo", "-S", "-p", "", "sh", "-c", inner] if use_sudo else ["sh", "-c", cmd]
        code, out = self._run(argv, build_payload(self.sudo_password, use_sudo, stdin))
        return code, _scrub_output(out, self.sudo_password, stdin, use_sudo)

    def validate_sudo(self) -> bool:
        if self.is_root:
            return True
        if self.sudo_password is None:
            return self._run(["sudo", "-n", "-v"], "")[0] == 0
        return self._run(["sudo", "-S", "-p", "", "-v"], f"{self.sudo_password}\n")[0] == 0
