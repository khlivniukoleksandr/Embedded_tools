"""Фонові обчислення для UI: важка робота (запити до бази, статистика) іде в окремому потоці, результат
повертається в головний потік сигналом. «Перемагає останній»: результат застарілого запиту відкидається,
а сам застарілий запит може перерватися раніше, перевіряючи cancelled()."""
import threading
from concurrent.futures import ThreadPoolExecutor

from PyQt6.QtCore import QObject, pyqtSignal


class Cancelled(Exception):
    pass


class LatestJob(QObject):
    """job.run(fn, on_done, on_progress=None, on_error=None)

    fn(ctx) виконується в потоці; ctx.cancelled() → True, якщо вже запущено новіший запит;
    ctx.progress(obj) → on_progress(obj) у головному потоці."""
    _done = pyqtSignal(int, object, object)        # покоління, результат, виняток
    _progress = pyqtSignal(int, object)
    busy_changed = pyqtSignal(bool)

    def __init__(self, parent=None, name="bg"):
        super().__init__(parent)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=name)
        self._gen = 0
        self._cb = {}
        self._lock = threading.Lock()
        self._done.connect(self._on_done)
        self._progress.connect(self._on_progress)
        self._closed = False

    def busy(self):
        return bool(self._cb)

    def run(self, fn, on_done, on_progress=None, on_error=None):
        if self._closed:
            return
        with self._lock:
            self._gen += 1
            gen = self._gen
        was_busy = self.busy()
        self._cb[gen] = (on_done, on_progress, on_error)
        if not was_busy:
            self.busy_changed.emit(True)
        job = self

        class _Ctx:
            @staticmethod
            def cancelled():
                return gen != job._gen or job._closed

            @staticmethod
            def check():
                if gen != job._gen or job._closed:
                    raise Cancelled()

            @staticmethod
            def progress(obj):
                if gen == job._gen and not job._closed:
                    job._safe_emit(job._progress, gen, obj)

        def task():
            res, err = None, None
            try:
                if not _Ctx.cancelled():
                    res = fn(_Ctx)
            except Cancelled:
                pass
            except Exception as e:          # помилка обчислення — у головний потік, а не в нікуди
                err = e
            self._safe_emit(self._done, gen, res, err)

        try:
            self._pool.submit(task)
        except RuntimeError:                # пул уже закрито
            self._cb.pop(gen, None)

    @staticmethod
    def _safe_emit(sig, *args):
        try:
            sig.emit(*args)
        except RuntimeError:                # QObject знищено, поки потік рахував
            pass

    def _on_done(self, gen, res, err):
        cbs = self._cb.pop(gen, None)
        if gen == self._gen and cbs and not self._closed:
            on_done, _p, on_error = cbs
            if err is not None:
                if on_error:
                    on_error(err)
            else:
                on_done(res)
        # застарілі колбеки старших поколінь більше не потрібні
        for g in [g for g in self._cb if g < gen]:
            self._cb.pop(g, None)
        if not self._cb:
            self.busy_changed.emit(False)

    def _on_progress(self, gen, obj):
        cbs = self._cb.get(gen)
        if gen == self._gen and cbs and cbs[1] and not self._closed:
            cbs[1](obj)

    def wait(self, timeout=None):
        """Для тестів: дочекатися, поки черга порожня (результати прийдуть після processEvents)."""
        f = self._pool.submit(lambda: None)
        f.result(timeout)

    def shutdown(self):
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)
