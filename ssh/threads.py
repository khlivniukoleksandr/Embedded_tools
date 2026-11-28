from core.i18n import _T, _TF
import os
import re
import sys
import errno
import time
import shlex
import socket
import subprocess
import paramiko
from PyQt6.QtCore import QThread, pyqtSignal


# Вимикаємо будь-які інтерактивні пейджери на стороні сервера. Саме відсутність
# цього рядка — головна причина, чому "systemctl status", "journalctl", "git log"
# чи "man" підвішували консоль (вони відкривають `less` і чекають натискання
# клавіші, якої ми ніколи не надсилаємо).
DISABLE_PAGERS_ENV = (
    "export PAGER=cat SYSTEMD_PAGER=cat GIT_PAGER=cat MANPAGER=cat "
    "LESS='-FRX' LC_ALL=C.UTF-8 2>/dev/null; "
)

# Команди, які вимагають повноцінного посимвольного терміналу (стрілки, live-рендер
# екрану). У режимі "ввести рядок -> натиснути Enter" вони не можуть коректно
# працювати і просто "зависнуть" в очікуванні натискань клавіш, яких не буде.
INTERACTIVE_FULLSCREEN_BINARIES = {
    "vim", "vi", "nvim", "nano", "pico", "emacs",
    "top", "htop", "iotop", "btop", "atop",
    "less", "more", "man", "mc", "screen", "tmux",
    "watch", "python3", "python", "mysql", "psql", "ftp", "sqlite3",
}


_NET_ERRNOS = {
    errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE, errno.ENOTCONN, errno.ETIMEDOUT,
    errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ECONNREFUSED,
}


def is_connection_error(exc: Exception) -> bool:
    """Чи є виняток ознакою РЕАЛЬНОГО розриву мережі/SSH.

    Важливо: звичайні помилки (немає прав на файл, диск повний, файл не знайдено,
    SFTP 'Permission denied') — це НЕ втрата з'єднання. Раніше будь-який OSError
    вважався розривом, і це давало хибні 'connection lost' при робочому зв'язку."""
    if isinstance(exc, (EOFError, ConnectionError, BrokenPipeError)):
        return True
    if isinstance(exc, socket.timeout):
        return True
    if isinstance(exc, paramiko.ssh_exception.NoValidConnectionsError):
        return True
    if isinstance(exc, OSError) and getattr(exc, "errno", None) in _NET_ERRNOS:
        return True
    if isinstance(exc, (PermissionError, FileNotFoundError, IsADirectoryError, NotADirectoryError)):
        return False
    text = str(exc).lower()
    markers = (
        "socket is closed", "server connection dropped", "connection reset",
        "broken pipe", "transport is not active", "ssh connection is not active",
        "no existing session", "connection lost", _T("ssh-транспорт закрито"),
        "ssh transport став неактивним", "timeout openning channel",
    )
    if any(m in text for m in markers):
        return True
    if isinstance(exc, paramiko.SSHException) and ("not connected" in text or "eof during negotiation" in text):
        return True
    return False


def _safe_local_name(name: str) -> str:
    """Імена файлів з Linux можуть містити символи, заборонені у Windows (: ? * < > | \" ...)."""
    if not sys.platform.startswith("win"):
        return name
    bad = '<>:"|?*'
    cleaned = "".join("_" if (c in bad or ord(c) < 32) else c for c in name).rstrip(" .")
    return cleaned or "_"


def command_needs_fullscreen_terminal(cmd: str):
    """Якщо введена команда - це відомий full-screen інтерактивний застосунок
    (vim/nano/top/htop/less/...) без аргументів, що вимикають інтерактивність -
    повертає ім'я бінарника, інакше None."""
    stripped = cmd.strip()
    if not stripped:
        return None

    # Не спрацьовуємо, якщо явно вимкнено пейджинг чи є неінтерактивні прапорці.
    lowered = stripped.lower()
    safe_markers = ("--no-pager", "-bn1", "-bn", "| cat", "> ", ">>", "--help", "--version")
    if any(m in lowered for m in safe_markers):
        return None

    try:
        tokens = shlex.split(stripped)
    except ValueError:
        tokens = stripped.split()

    if not tokens:
        return None

    first = tokens[0]
    if first == "sudo" and len(tokens) > 1:
        first = tokens[1]

    binary = os.path.basename(first)
    if binary in INTERACTIVE_FULLSCREEN_BINARIES:
        # python/mysql/... з аргументами (скрипт, -c, -e) — звичайна команда, не REPL.
        if binary in ("python", "python3", "mysql", "psql", "sqlite3", "ftp", "watch"):
            real = tokens[1:] if tokens[0] == "sudo" else tokens
            if binary in ("watch",):
                return binary
            if len(real) > 1:
                return None
        return binary
    return None


class ConnectionThread(QThread):
    """Асинхронний потік для встановлення SSH/SFTP з'єднання (за потреби — через jump-хост)."""
    success = pyqtSignal(object, object)
    failed = pyqtSignal(str)

    def __init__(self, host, port, user, auth_type, password, key_path, jump=None):
        super().__init__()
        self.host = host
        self.port = port
        self.user = user
        self.auth_type = auth_type
        self.password = password
        self.key_path = key_path
        self.jump = jump

    def run(self):
        ssh = None
        try:
            from . import ssh_connect
            target = {"host": self.host, "port": self.port, "username": self.user, "auth_type": self.auth_type,
                      "password": self.password, "key_path": self.key_path}
            ssh = ssh_connect.connect(target, self.jump, timeout=10)
            transport = ssh.get_transport()
            if transport:
                transport.set_keepalive(10)

            sftp = ssh.open_sftp()
            self.success.emit(ssh, sftp)
        except Exception as e:
            if ssh:
                try:
                    ssh.close()
                except Exception:
                    pass
            self.failed.emit(str(e))


class ConnectionMonitorThread(QThread):
    """Контроль живості SSH: вимірює реальний RTT через відкриття SSH-каналу
    (працює і на Windows, не залежить від ICMP). Показує будь-яку затримку,
    а при зависанні/обриві зв'язку одразу сигналізує 'unstable' (для лоадера)
    і після кількох невдач — connection_lost (для автоперепідключення)."""
    ping_signal = pyqtSignal(object)
    state_signal = pyqtSignal(str)       # 'ok' | 'unstable'
    connection_lost = pyqtSignal(str)

    PROBE_TIMEOUT = 8.0     # с на одну перевірку
    FAIL_LIMIT = 4          # підряд невдалих перевірок до "connection lost"
    INTERVAL = 2.0

    def __init__(self, ssh_client, host, busy_check=None):
        super().__init__()
        self.ssh_client = ssh_client
        self.host = host
        self.busy_check = busy_check   # callable -> True, якщо йде передача файлів
        self._stop_requested = False
        self._lost_emitted = False

    def stop(self):
        self._stop_requested = True

    def _probe(self):
        """RTT у мс або виняток."""
        transport = self.ssh_client.get_transport()
        if not transport or not transport.is_active():
            raise ConnectionError("SSH transport став неактивним")
        started = time.monotonic()
        try:
            ch = transport.open_session(timeout=self.PROBE_TIMEOUT)
            try:
                ch.close()
            except Exception:
                pass
        except paramiko.ChannelException:
            # Сервер ВІДПОВІВ (напр. вичерпано MaxSessions) — значить зв'язок живий.
            pass
        return round((time.monotonic() - started) * 1000)

    def run(self):
        fails = 0
        state = "ok"
        while not self._stop_requested:
            try:
                if self.busy_check and self.busy_check():
                    # Під час великої передачі канал завантажений — не вважаємо це обривом.
                    tr = self.ssh_client.get_transport()
                    if not tr or not tr.is_active():
                        raise ConnectionError("SSH transport став неактивним")
                    for _ in range(int(self.INTERVAL * 10)):
                        if self._stop_requested:
                            return
                        self.msleep(100)
                    continue
                rtt = self._probe()
                fails = 0
                self.ping_signal.emit(rtt)
                # Дуже повільна відповідь (>2.5 с) теж вважаємо нестабільним зв'язком.
                new_state = "unstable" if rtt > 2500 else "ok"
            except Exception as e:
                fails += 1
                self.ping_signal.emit(None)
                new_state = "unstable"
                if fails >= self.FAIL_LIMIT or "неактивним" in str(e):
                    if not self._lost_emitted:
                        self._lost_emitted = True
                        self.connection_lost.emit(str(e) or _T("Немає відповіді від сервера"))
                    break
            if new_state != state:
                state = new_state
                self.state_signal.emit(state)
            for _ in range(int(self.INTERVAL * 10)):
                if self._stop_requested:
                    return
                self.msleep(100)


class TransferThread(QThread):
    """
    SFTP upload/download з реальним progress callback Paramiko.
    Для папок рахується загальний об'єм усіх файлів.
    """
    progress_signal = pyqtSignal(int, int, float, str)  # bytes, total, B/s, filename
    log_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(bool, str)
    connection_lost = pyqtSignal(str)

    def __init__(self, ssh_client, mode, local_path, remote_path):
        super().__init__()
        self.ssh_client = ssh_client
        self.mode = mode
        self.local_path = local_path
        self.remote_path = remote_path
        self._stop_requested = False
        self._last_time = time.monotonic()
        self._last_bytes = 0

    def stop(self):
        self._stop_requested = True

    @staticmethod
    def _files(root):
        result = []
        for base, dirs, files in os.walk(root):
            for name in files:
                path = os.path.join(base, name)
                try:
                    result.append((path, os.path.getsize(path)))
                except OSError:
                    pass
        return result

    @staticmethod
    def _mkdir_recursive(sftp, remote_path):
        remote_path = remote_path.replace("\\", "/")
        parts = remote_path.strip("/").split("/")
        current = ""
        for part in parts:
            if not part:
                continue
            current += "/" + part
            try:
                sftp.stat(current)
            except IOError:
                sftp.mkdir(current)

    def _progress_callback(self, base_done, total, filename):
        def callback(transferred, file_total):
            if self._stop_requested:
                raise RuntimeError(_T("Передачу скасовано користувачем"))

            done = base_done + transferred
            now = time.monotonic()
            dt = now - self._last_time
            speed = (done - self._last_bytes) / dt if dt > 0 else 0
            self._last_time = now
            self._last_bytes = done
            self.progress_signal.emit(done, total, speed, filename)
        return callback

    def run(self):
        sftp = None
        try:
            transport = self.ssh_client.get_transport()
            if not transport or not transport.is_active():
                raise ConnectionError("SSH connection is not active")

            sftp = self.ssh_client.open_sftp()

            if self.mode in ("upload", "download"):
                if self.mode == "upload":
                    total = os.path.getsize(self.local_path)
                    filename = os.path.basename(self.local_path)
                    sftp.put(
                        self.local_path,
                        self.remote_path,
                        callback=self._progress_callback(0, total, filename)
                    )
                    try:
                        mode = 0o755 if filename.endswith((".sh", ".py", ".exe", ".bat")) else 0o644
                        sftp.chmod(self.remote_path, mode)
                    except Exception:
                        pass
                else:
                    total = sftp.stat(self.remote_path).st_size
                    filename = os.path.basename(self.remote_path)
                    sftp.get(
                        self.remote_path,
                        self.local_path,
                        callback=self._progress_callback(0, total, filename)
                    )

                self.progress_signal.emit(total, total, 0, filename)
                self.finished_signal.emit(True, _TF('Успішно: {0}', filename))
                return

            if self.mode == "upload_dir":
                files = self._files(self.local_path)
                total = sum(size for _, size in files)
                done = 0

                self._mkdir_recursive(sftp, self.remote_path)

                for local_file, size in files:
                    if self._stop_requested:
                        raise RuntimeError(_T("Передачу скасовано користувачем"))

                    rel = os.path.relpath(local_file, self.local_path)
                    remote_file = self.remote_path.rstrip("/") + "/" + rel.replace(os.sep, "/")
                    remote_dir = remote_file.rsplit("/", 1)[0]
                    self._mkdir_recursive(sftp, remote_dir)

                    filename = rel.replace(os.sep, "/")
                    sftp.put(
                        local_file,
                        remote_file,
                        callback=self._progress_callback(done, total, filename)
                    )
                    try:
                        mode = 0o755 if filename.endswith((".sh", ".py", ".exe", ".bat")) else 0o644
                        sftp.chmod(remote_file, mode)
                    except Exception:
                        pass
                    done += size

                self.progress_signal.emit(total, total, 0, os.path.basename(self.local_path))
                self.finished_signal.emit(
                    True, _TF('Папку завантажено: {0}', os.path.basename(self.local_path))
                )
                return

            if self.mode == "download_dir":
                import stat as _stat
                self.log_signal.emit(_T("[СИСТЕМА] Аналіз віддаленої папки…"))
                dirs, files = [""], []
                stack = [""]
                base = self.remote_path.rstrip("/")
                while stack:
                    if self._stop_requested:
                        raise RuntimeError(_T("Передачу скасовано користувачем"))
                    rel = stack.pop()
                    cur = base + ("/" + rel if rel else "")
                    for attr in sftp.listdir_attr(cur):
                        rel_child = (rel + "/" if rel else "") + attr.filename
                        if _stat.S_ISLNK(attr.st_mode):
                            continue            # символічні посилання пропускаємо (захист від циклів)
                        if _stat.S_ISDIR(attr.st_mode):
                            dirs.append(rel_child)
                            stack.append(rel_child)
                        elif _stat.S_ISREG(attr.st_mode):
                            files.append((rel_child, attr.st_size or 0))

                total = sum(s for _, s in files)
                done = 0
                os.makedirs(self.local_path, exist_ok=True)
                for d in dirs:
                    os.makedirs(os.path.join(self.local_path, *[_safe_local_name(p) for p in d.split("/")])
                                if d else self.local_path, exist_ok=True)

                for rel_file, size in files:
                    if self._stop_requested:
                        raise RuntimeError(_T("Передачу скасовано користувачем"))
                    local_file = os.path.join(self.local_path, *[_safe_local_name(p) for p in rel_file.split("/")])
                    sftp.get(base + "/" + rel_file, local_file,
                             callback=self._progress_callback(done, total, rel_file))
                    done += size

                self.progress_signal.emit(total, total, 0, os.path.basename(base))
                self.finished_signal.emit(
                    True, _TF('Папку скачано: {0} ({1} файлів)', os.path.basename(base), len(files)))
                return

            raise ValueError(_TF('Невідомий режим передачі: {0}', self.mode))

        except Exception as e:
            msg = str(e)
            if is_connection_error(e):
                self.connection_lost.emit(msg)
            self.finished_signal.emit(False, _TF('[ПОМИЛКА] {0}', msg))
        finally:
            if sftp:
                try:
                    sftp.close()
                except Exception:
                    pass


class TerminalSessionThread(QThread):
    """Одна ПОСТІЙНА інтерактивна shell-сесія на все з'єднання (invoke_shell).

    Потік віддає СИРІ байти PTY (їх малює емулятор терміналу), а клавіші користувача
    надходять напряму — тож усе працює як у справжньому терміналі Ubuntu: readline,
    Tab-доповнення, стрілки/історія, Ctrl+C, sudo із прихованим паролем, nano/vim/less/top.

    Поточну директорію для файлового менеджера передаємо невидимою OSC-послідовністю
    (ESC ] 777 ; SSHFM_PWD=<шлях> BEL), яку виводить PROMPT_COMMAND перед кожним промптом."""
    output_bytes = pyqtSignal(bytes)
    pwd_signal = pyqtSignal(str)
    ready_signal = pyqtSignal()
    connection_lost = pyqtSignal(str)
    finished_signal = pyqtSignal()

    OSC_START = b"\x1b]777;SSHFM_PWD="

    def __init__(self, ssh_client, initial_dir, cols=200, rows=50):
        super().__init__()
        self.ssh_client = ssh_client
        self.initial_dir = initial_dir
        self.cols = cols
        self.rows = rows
        self.channel = None
        self._stop_requested = False
        self._carry = b""
        self._swallow = False
        self._swallow_deadline = 0.0

    # ------------------------------------------------------------------ API
    def send_line(self, text: str):
        """Надіслати команду так, ніби її надруковано і натиснуто Enter."""
        self.send_input(text + "\r")

    def _transport_alive(self):
        try:
            tr = self.ssh_client.get_transport()
            return bool(tr and tr.is_active())
        except Exception:
            return False

    def send_input(self, data):
        """Надіслати текст/байти (клавіші, Ctrl+C = \\x03 тощо) у stdin PTY."""
        try:
            if self.channel and not self.channel.closed:
                self.channel.send(data.encode("utf-8") if isinstance(data, str) else data)
        except Exception as e:
            if not self._transport_alive():
                self.connection_lost.emit(str(e))

    def interrupt(self):
        self.send_input("\x03")

    def resize(self, cols, rows):
        self.cols, self.rows = cols, rows
        try:
            if self.channel and not self.channel.closed:
                self.channel.resize_pty(width=cols, height=rows)
        except Exception:
            pass

    def stop(self):
        self._stop_requested = True
        try:
            if self.channel and not self.channel.closed:
                self.channel.close()
        except Exception:
            pass

    # -------------------------------------------------------------- internal
    def _process(self, data: bytes):
        """Витягує приховані OSC-маркери PWD, решту віддає в емулятор."""
        buf = self._carry + data
        self._carry = b""
        out = bytearray()
        i = 0
        start = self.OSC_START
        if self._swallow:
            # Відкидаємо ехо службової init-команди до першого маркера промпта,
            # після чого перемальовуємо рядок промпта (щоб не лишилось дубліката).
            j = buf.find(start)
            if j < 0:
                hold = 0
                for n in range(min(len(start) - 1, len(buf)), 0, -1):
                    if buf.endswith(start[:n]):
                        hold = n
                        break
                self._carry = buf[len(buf) - hold:] if hold else b""
                return
            self._swallow = False
            buf = buf[j:]
            out += b"\r\x1b[2K"
        while True:
            j = buf.find(start, i)
            if j < 0:
                break
            k = buf.find(b"\x07", j)
            if k < 0:
                out += buf[i:j]
                self._carry = buf[j:]
                buf = None
                break
            self.pwd_signal.emit(buf[j + len(start):k].decode("utf-8", errors="replace").strip())
            out += buf[i:j]
            i = k + 1
        if buf is not None:
            rest = buf[i:]
            hold = 0
            for n in range(min(len(start) - 1, len(rest)), 0, -1):
                if rest.endswith(start[:n]):
                    hold = n
                    break
            out += rest[:len(rest) - hold]
            self._carry = rest[len(rest) - hold:] if hold else b""
        if len(self._carry) > 4096:
            out += self._carry
            self._carry = b""
        if out:
            self.output_bytes.emit(bytes(out))

    def run(self):
        try:
            transport = self.ssh_client.get_transport()
            if not transport or not transport.is_active():
                raise ConnectionError("SSH transport is not active")

            self.channel = self.ssh_client.invoke_shell(
                term="xterm-256color", width=self.cols, height=self.rows
            )
            self.channel.settimeout(0.2)

            # 1) Дочекатись привітання сервера (Last login, MOTD) і першого промпта — і ПОКАЗАТИ
            #    їх як є, точно як у справжньому терміналі Ubuntu.
            began = time.time()
            last_data = None
            while not self._stop_requested and time.time() - began < 6.0:
                if self.channel.recv_ready():
                    chunk = self.channel.recv(32768)
                    if chunk:
                        self._process(chunk)
                        last_data = time.time()
                        continue
                if last_data is not None and time.time() - last_data > 0.35:
                    break
                self.msleep(10)

            # 2) Службова ініціалізація (маркер PWD) — її ехо ховаємо, екран НЕ очищаємо.
            init_cmd = (
                "export LANG=${LANG:-C.UTF-8}; "
                f"cd {shlex.quote(self.initial_dir)} 2>/dev/null; "
                "PROMPT_COMMAND='printf \"\\033]777;SSHFM_PWD=%s\\007\" \"$PWD\"'"
                "\"${PROMPT_COMMAND:+;$PROMPT_COMMAND}\"; "
                "history -d $((HISTCMD-1)) 2>/dev/null\n"     # службовий рядок не потрапляє в історію (↑)
            )
            self._swallow = True
            self._swallow_deadline = time.time() + 6.0
            self.channel.send(" " + init_cmd)
            self.ready_signal.emit()

            while not self._stop_requested:
                if transport is None or not transport.is_active():
                    raise ConnectionError(_T("SSH-транспорт закрито (з'єднання втрачено)"))
                got = False
                if self._swallow and time.time() > self._swallow_deadline:
                    self._swallow = False      # не bash / немає PROMPT_COMMAND — не блокуємо вивід
                try:
                    if self.channel.recv_ready():
                        chunk = self.channel.recv(32768)
                        if chunk:
                            got = True
                            self._process(chunk)
                    if self.channel.recv_stderr_ready():
                        chunk = self.channel.recv_stderr(32768)
                        if chunk:
                            got = True
                            self.output_bytes.emit(chunk)
                except socket.timeout:
                    pass
                except (EOFError, OSError, paramiko.SSHException) as e:
                    if not self._transport_alive():
                        self.connection_lost.emit(str(e))
                    return
                if self.channel.closed and not got:
                    break
                if not got:
                    if self.channel.exit_status_ready() and not self.channel.recv_ready():
                        break
                    self.msleep(8)
        except Exception as e:
            if is_connection_error(e):
                self.connection_lost.emit(str(e))
            else:
                self.output_bytes.emit(_TF('\r\n[ПОМИЛКА ТЕРМІНАЛУ] {0}\r\n', e).encode("utf-8"))
        finally:
            self.finished_signal.emit()


class ScriptRunnerThread(QThread):
    """Асинхронний потік для онлайн-стримінгу stdout + stderr .sh скрипта."""
    log_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(int)
    connection_lost = pyqtSignal(str)

    def __init__(self, ssh_client, work_dir, script_name):
        super().__init__()
        self.ssh_client = ssh_client
        self.work_dir = work_dir
        self.script_name = script_name
        self._stop_requested = False
        self.channel = None

    def stop(self):
        self._stop_requested = True
        try:
            if self.channel and not self.channel.closed:
                self.channel.close()
        except Exception:
            pass

    def run(self):
        try:
            q_script = shlex.quote(self.script_name)
            cmd = (
                DISABLE_PAGERS_ENV +
                f"cd {shlex.quote(self.work_dir)} && "
                f"chmod +x ./{q_script} && "
                f"./{q_script}"
            )
            stdin, stdout, stderr = self.ssh_client.exec_command(cmd, get_pty=True)

            channel = stdout.channel
            self.channel = channel
            transport = self.ssh_client.get_transport()

            while not self._stop_requested:
                if transport is None or not transport.is_active():
                    raise ConnectionError(_T("SSH-транспорт закрито (з'єднання втрачено)"))

                if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                    break

                got_data = False
                if channel.recv_ready():
                    self.log_signal.emit(
                        channel.recv(8192).decode("utf-8", errors="replace")
                    )
                    got_data = True
                if channel.recv_stderr_ready():
                    self.log_signal.emit(
                        channel.recv_stderr(8192).decode("utf-8", errors="replace")
                    )
                    got_data = True

                if not got_data:
                    self.msleep(25)

            if self._stop_requested:
                self.log_signal.emit(_T("\n[СИСТЕМА] Виконання скрипта перервано користувачем."))
                self.finished_signal.emit(-2)
                return

            while channel.recv_ready():
                self.log_signal.emit(channel.recv(8192).decode("utf-8", errors="replace"))
            while channel.recv_stderr_ready():
                self.log_signal.emit(channel.recv_stderr(8192).decode("utf-8", errors="replace"))

            self.finished_signal.emit(channel.recv_exit_status())
        except Exception as e:
            msg = str(e)
            if is_connection_error(e):
                self.connection_lost.emit(msg)
            self.log_signal.emit(_TF('[ПОМИЛКА ВИКОНАННЯ]: {0}', msg))
            self.finished_signal.emit(-1)


class RemoteMoveThread(QThread):
    """Переміщення файлів/папок на сервері (drag & drop). Спочатку SFTP rename
    (миттєво в межах однієї ФС), якщо не вийшло — `mv` на сервері (працює між ФС)."""
    finished_signal = pyqtSignal(list)      # [(src, dst, status, message)], status: ok|exists|perm|error
    connection_lost = pyqtSignal(str)

    def __init__(self, ssh_client, pairs):
        super().__init__()
        self.ssh_client = ssh_client
        self.pairs = pairs

    def run(self):
        results = []
        sftp = None
        try:
            sftp = self.ssh_client.open_sftp()
            for src, dst in self.pairs:
                try:
                    try:
                        sftp.stat(dst)
                        results.append((src, dst, "exists", _T("Призначення вже існує")))
                        continue
                    except IOError:
                        pass
                    try:
                        sftp.rename(src, dst)
                        results.append((src, dst, "ok", ""))
                        continue
                    except IOError as e:
                        if "ermission" in str(e) or getattr(e, "errno", None) == 13:
                            results.append((src, dst, "perm", str(e)))
                            continue
                    # rename не вдався (напр. інша файлова система) — пробуємо mv
                    cmd = f"mv -n -- {shlex.quote(src)} {shlex.quote(dst)}"
                    stdin, stdout, stderr = self.ssh_client.exec_command(cmd, timeout=600)
                    code = stdout.channel.recv_exit_status()
                    err = stderr.read().decode("utf-8", errors="replace").strip()
                    if code == 0:
                        results.append((src, dst, "ok", ""))
                    elif "ermission" in err:
                        results.append((src, dst, "perm", err))
                    else:
                        results.append((src, dst, "error", err or _TF('mv код {0}', code)))
                except Exception as e:
                    if is_connection_error(e):
                        raise
                    results.append((src, dst, "error", str(e)))
        except Exception as e:
            if is_connection_error(e):
                self.connection_lost.emit(str(e))
            for src, dst in self.pairs[len(results):]:
                results.append((src, dst, "error", str(e)))
        finally:
            if sftp:
                try:
                    sftp.close()
                except Exception:
                    pass
        self.finished_signal.emit(results)
