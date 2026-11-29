"""Транспорт до плати: ADB по TCP (USB-мережа RNDIS) або SSH-профіль. Однаковий інтерфейс:
run(cmd) → (вивід, код), push(bytes, шлях), pull(шлях). Одне з'єднання, перепідключення за потреби."""
from core.i18n import _T, _TF
import io
import threading

from .adb import AdbClient, AdbError


class LinkError(Exception):
    pass


class AdbLink:
    kind = "adb"

    def __init__(self, host, port=5555):
        self.host, self.port = host, int(port)
        self.client = None
        self.lock = threading.RLock()

    @property
    def label(self):
        return f"ADB {self.host}" + (f":{self.port}" if self.port != 5555 else "")

    def _c(self):
        if self.client is None:
            self.client = AdbClient(self.host, self.port).connect()
        return self.client

    def _retry(self, fn):
        with self.lock:
            try:
                return fn(self._c())
            except (AdbError, OSError) as e:
                self.close()
                if isinstance(e, AdbError) and "ADB-авторизацію" in str(e):
                    raise LinkError(str(e)) from e
                try:
                    return fn(self._c())
                except (AdbError, OSError) as e2:
                    self.close()
                    raise LinkError(str(e2)) from e2

    def run(self, cmd, timeout=40):
        return self._retry(lambda c: c.shell(cmd, timeout))

    def push(self, data, path, mode=0o644):
        return self._retry(lambda c: c.push(data, path, mode))

    def pull(self, path):
        return self._retry(lambda c: c.pull(path))

    def reboot(self, target=""):
        with self.lock:
            try:
                self._c().open(f"reboot:{target}")
            except (AdbError, OSError):
                pass
            self.close()

    def close(self):
        with self.lock:
            if self.client:
                self.client.close()
            self.client = None


class SshLink:
    kind = "ssh"

    def __init__(self, profile_name):
        self.profile_name = profile_name
        self.client = None
        self.lock = threading.RLock()
        self.host = ""

    @property
    def label(self):
        return f"SSH {self.profile_name}"

    def _c(self):
        if self.client is None or not self.client.get_transport() or not self.client.get_transport().is_active():
            from ssh import profiles_io
            from ssh.ssh_connect import connect
            profs = profiles_io.load_profiles()
            p = profs.get(self.profile_name)
            if not p:
                raise LinkError(_TF('SSH-профіль «{0}» не знайдено', self.profile_name))
            self.host = p.get("host", "")
            try:
                self.client = connect(p, profiles_io.resolve_jump(p, profs), timeout=10)
            except Exception as e:
                raise LinkError(_TF('SSH {0}: {1}', self.host, e)) from e
        return self.client

    def run(self, cmd, timeout=40):
        with self.lock:
            c = self._c()
            try:
                _i, o, e = c.exec_command(cmd, timeout=timeout)
                out = o.read() + e.read()
                code = o.channel.recv_exit_status()
            except Exception as ex:
                self.close()
                raise LinkError(str(ex)) from ex
            return out.decode(errors="replace").replace("\r\n", "\n"), code

    def push(self, data, path, mode=0o644):
        with self.lock:
            try:
                sftp = self._c().open_sftp()
                with sftp:
                    sftp.putfo(io.BytesIO(data), path)
                    sftp.chmod(path, mode)
            except LinkError:
                raise
            except Exception:
                # Dropbear / образи без sftp-server — через cat
                import base64
                b64 = base64.b64encode(data).decode()
                out, code = self.run(f"echo '{b64}' | base64 -d > '{path}' && chmod {mode:o} '{path}'")
                if code:
                    raise LinkError(out.strip() or _TF('Не вдалося записати {0}', path))

    def pull(self, path):
        with self.lock:
            try:
                sftp = self._c().open_sftp()
                with sftp:
                    buf = io.BytesIO()
                    sftp.getfo(path, buf)
                    return buf.getvalue()
            except LinkError:
                raise
            except Exception as e:
                raise LinkError(_TF('Не вдалося прочитати {0}: {1}', path, e)) from e

    def reboot(self, target=""):
        try:
            self.run(f"(sleep 1; reboot {target}) >/dev/null 2>&1 &", 10)
        except LinkError:
            pass
        self.close()

    def close(self):
        with self.lock:
            if self.client:
                try:
                    self.client.close()
                except Exception:
                    pass
            self.client = None


def check(link, cmd, timeout=40):
    """run() з винятком при ненульовому коді."""
    out, code = link.run(cmd, timeout)
    if code not in (0, None):
        raise LinkError(out.strip() or _TF('Команда завершилась з кодом {0}', code))
    return out
