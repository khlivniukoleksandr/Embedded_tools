"""Фонові файлові операції: читання каталогу та інші дії по SFTP виконуються в окремому потоці зі своїм
SFTP-каналом — інтерфейс не «зависає» на повільному зв'язку чи великих папках."""
import posixpath
import queue
import stat as stat_mod
import threading

from PyQt6.QtCore import QThread, pyqtSignal

from .threads import is_connection_error


def list_dir(sftp, path):
    """Повертає список записів каталогу. Символічні посилання розв'язуються (посилання на папку = папка)."""
    out = []
    for a in sftp.listdir_attr(path):
        mode = a.st_mode or 0
        is_link = stat_mod.S_ISLNK(mode)
        target = ""
        is_dir = stat_mod.S_ISDIR(mode)
        size = a.st_size or 0
        mtime = a.st_mtime or 0
        if is_link:
            try:
                st = sftp.stat(posixpath.join(path, a.filename))
                is_dir = stat_mod.S_ISDIR(st.st_mode)
                size = st.st_size or size
                mode = (mode & ~0o170000) | (st.st_mode & 0o170000)
            except Exception:
                pass                                   # «битий» симлінк — лишаємо як файл
            try:
                target = sftp.readlink(posixpath.join(path, a.filename))
            except Exception:
                target = ""
        out.append({"name": a.filename, "is_dir": is_dir, "is_link": is_link, "target": target,
                    "size": size, "perm": oct(mode & 0o7777)[2:].zfill(4), "mtime": mtime})
    return out


class FsWorker(QThread):
    listed = pyqtSignal(int, str, object, str)     # gen, path, entries|None, error
    op_done = pyqtSignal(int, bool, object, str)   # token, ok, result, error
    busy_changed = pyqtSignal(int)                 # кількість задач у черзі/виконанні
    problem = pyqtSignal(str)                      # підозра на обрив зв'язку

    TIMEOUT = 30

    def __init__(self, ssh_client):
        super().__init__()
        self.ssh = ssh_client
        self._q = queue.Queue()
        self._stop = False
        self._pending = 0
        self._lock = threading.Lock()
        self._latest_list_gen = 0
        self.sftp = None

    def _inc(self, d):
        with self._lock:
            self._pending = max(0, self._pending + d)
            n = self._pending
        self.busy_changed.emit(n)

    def list(self, gen, path):
        self._latest_list_gen = gen
        self._inc(1)
        self._q.put(("list", gen, path))

    def submit(self, token, fn):
        """fn(sftp, ssh) виконається у фоновому потоці."""
        self._inc(1)
        self._q.put(("op", token, fn))

    def stop(self):
        self._stop = True
        self._q.put(None)

    def _ensure_sftp(self):
        if self.sftp is None:
            self.sftp = self.ssh.open_sftp()
            try:
                self.sftp.get_channel().settimeout(self.TIMEOUT)
            except Exception:
                pass
        return self.sftp

    def _drop_sftp(self):
        try:
            if self.sftp:
                self.sftp.close()
        except Exception:
            pass
        self.sftp = None

    def run(self):
        while not self._stop:
            try:
                task = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            if task is None:
                break
            kind = task[0]
            try:
                if kind == "list":
                    _, gen, path = task
                    if gen < self._latest_list_gen:          # застарілий запит — пропускаємо
                        continue
                    try:
                        entries = list_dir(self._ensure_sftp(), path)
                        self.listed.emit(gen, path, entries, "")
                    except Exception as e:
                        if is_connection_error(e) or "closed" in str(e).lower():
                            self._drop_sftp()
                            self.problem.emit(str(e))
                        self.listed.emit(gen, path, None, str(e) or e.__class__.__name__)
                else:
                    _, token, fn = task
                    try:
                        res = fn(self._ensure_sftp(), self.ssh)
                        self.op_done.emit(token, True, res, "")
                    except Exception as e:
                        if is_connection_error(e):
                            self._drop_sftp()
                            self.problem.emit(str(e))
                        self.op_done.emit(token, False, None, str(e) or e.__class__.__name__)
            finally:
                self._inc(-1)
        self._drop_sftp()
