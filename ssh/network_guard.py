"""Захищене застосування змін мережі (протокол — у docstring ssh/netctl/safe.py) і діалог зворотного відліку.

GuardFlow: запускає guarded-скрипт у робочому потоці і паралельно опитує плату НОВИМИ SSH-з'єднаннями (build_status).
Відлік до автоматичного відкату береться з плати (`left=`), а не з моменту, коли UI отримав вивід. Користувач натискає
«Залишити зміни» (build_confirm через нове з'єднання) або «Відкотити зараз» (build_revert_now). Автоматичного
підтвердження немає навмисно: навіть коли перевірка пройшла, рішення ухвалює людина.

Фінальні стани — лише ті, що плата повідомила явно: confirmed / reverted / aborted, а також unknown, коли плата
відповіла, що операції немає. Обриви, помилки sudo, pending / reverting / busy — привід опитувати далі (до ліміту
часу), і весь цей час панель тримає блокування: нова зміна поверх невирішеної зіпсувала б бекап."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import cast

from PyQt6.QtCore import QObject, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QGridLayout, QLabel, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    IndeterminateProgressRing,
    MessageBoxBase,
    PrimaryPushButton,
    PushButton,
    SubtitleLabel,
)
from qfluentwidgets import FluentIcon as FIF

from core import theme
from core.i18n import _T, _TF
from core.theme import FONT_PX
from core.ui import icon_pixmap, set_font_px, set_secondary

from .netctl import safe
from .netctl.models import Runner, last_line
from .network_ui import start_task

#: Перше опитування після завершення кроків (DHCP/Wi-Fi мають стабілізуватись), мс
VERIFY_DELAY_MS = 4000
#: Перше опитування, поки guarded-скрипт ще виконується (обрив основної сесії не має «заморожувати» відлік), мс
FIRST_POLL_MS = 8000
#: Інтервал опитування статусу на платі, мс
POLL_MS = 4000
#: Запас на затримку мережі: локальний відлік закінчується трохи раніше за сторожа на платі, с
LATENCY_MARGIN_S = 2
#: Ліміт опитування понад тайм-аут відкату: сторож чекає steps_done до 300 с + запас, с
POLL_CAP_EXTRA_S = 300 + 60
URGENT_S = 15

#: Стани кроку в чек-листі діалогу
PENDING, RUNNING, OK, FAIL, WARN = "pending", "running", "ok", "fail", "warn"


class CountdownRing(QWidget):
    """Кільце відліку з кількістю секунд у центрі (акцент, в останні URGENT_S секунд — попередження).
    waiting — плата ще не повідомила відлік (замість числа «…»); result — після рішення ✓ або ↶."""

    def __init__(self, total_s: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.total_s = max(1, total_s)
        self.left_s = total_s
        self.waiting = True
        self.stopped = False  # сторожа на платі немає — відліку теж немає
        self.result: bool | None = None
        self.setFixedSize(QSize(96, 96))

    def set_left(self, seconds: int) -> None:
        self.left_s = max(0, seconds)
        self.waiting = False
        self.update()

    def set_result(self, ok: bool) -> None:
        self.result = ok
        self.update()

    def set_stopped(self) -> None:
        self.stopped = True
        self.update()

    def _paint_result(self, p: QPainter, r: QRectF, t: dict[str, str]) -> None:
        name = "success" if self.result else "warning"
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.qcolor(f"{name}_soft"))
        p.drawEllipse(r)
        icon = FIF.ACCEPT if self.result else FIF.RETURN
        icon.icon(color=QColor(t[name])).paint(
            p, int(r.center().x() - 18), int(r.center().y() - 18), 36, 36
        )

    def paintEvent(self, _e: object) -> None:
        t = theme.tok()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(6, 6, self.width() - 12, self.height() - 12)
        if self.result is not None:
            self._paint_result(p, r, t)
            p.end()
            return
        pen = QPen(theme.qcolor("border"), 6)
        p.setPen(pen)
        p.drawEllipse(r)
        f = QFont(self.font())
        f.setPixelSize(FONT_PX["title"])
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        if self.stopped or self.waiting:
            p.setPen(QColor(t["warning"] if self.stopped else t["text_secondary"]))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, "!" if self.stopped else "…")
            p.end()
            return
        pen.setColor(QColor(t["warning"] if self.left_s <= URGENT_S else t["accent"]))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(r, 90 * 16, int(360 * 16 * min(1.0, self.left_s / self.total_s)))
        p.setPen(QColor(t["text"]))
        p.drawText(
            r.adjusted(0, -8, 0, -8), Qt.AlignmentFlag.AlignCenter, str(self.left_s)
        )
        f.setPixelSize(FONT_PX["caption"])
        f.setWeight(QFont.Weight.Normal)
        p.setFont(f)
        p.setPen(QColor(t["text_secondary"]))
        p.drawText(r.adjusted(0, 26, 0, 26), Qt.AlignmentFlag.AlignCenter, _T("с"))
        p.end()


class StepRow(QWidget):
    """Рядок чек-листа: іконка стану (коло / спінер / ✓ / ✗ / !), назва і пояснення."""

    def __init__(self, title: str, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QGridLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setHorizontalSpacing(12)
        lay.setVerticalSpacing(0)
        self.icon = QLabel()
        self.icon.setFixedSize(18, 18)
        self.spinner = IndeterminateProgressRing(start=False)
        self.spinner.setFixedSize(18, 18)
        self.spinner.setStrokeWidth(2)
        self.spinner.hide()
        lay.addWidget(self.icon, 0, 0, Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self.spinner, 0, 0, Qt.AlignmentFlag.AlignTop)
        self.title = BodyLabel(title)
        lay.addWidget(self.title, 0, 1)
        self.detail = set_secondary(CaptionLabel(""))
        self.detail.setWordWrap(True)
        self.detail.hide()
        lay.addWidget(self.detail, 1, 1)
        lay.setColumnStretch(1, 1)
        self.state = ""
        self.set(PENDING)

    def set(self, state: str, detail: str = "") -> None:
        self.state = state
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        running = state == RUNNING
        self.spinner.setVisible(running)
        self.icon.setVisible(not running)
        if running:
            self.spinner.start()
            return
        self.spinner.stop()
        t = theme.tok()
        icon, col = {
            OK: (FIF.ACCEPT, t["success"]),
            FAIL: (FIF.CLOSE, t["danger"]),
            WARN: (FIF.INFO, t["warning"]),
        }.get(state, (None, t["text_disabled"]))
        if icon is None:
            self.icon.setPixmap(_circle_pixmap(QColor(col)))
        else:
            self.icon.setPixmap(icon_pixmap(icon, 18, col))


def _circle_pixmap(col: QColor) -> QPixmap:
    dpr = 2
    pm = QPixmap(QSize(18 * dpr, 18 * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(col, 1.6))
    p.drawEllipse(QRectF(2, 2, 14, 14))
    p.end()
    return pm


class GuardDialog(MessageBoxBase):
    """Модальний діалог захищеної зміни: кільце відліку, чек-лист «застосування → нове з'єднання → рішення»,
    кнопки «Залишити зміни» / «Відкотити зараз», після рішення — «Закрити». Esc не закриває, доки рішення немає."""

    keep_clicked = pyqtSignal()
    revert_clicked = pyqtSignal()

    def __init__(self, parent: QWidget, title: str, total_s: int):
        super().__init__(parent)
        self.done_ = False
        head = QGridLayout()
        head.setHorizontalSpacing(20)
        self.ring = CountdownRing(total_s)
        head.addWidget(self.ring, 0, 0, 3, 1, Qt.AlignmentFlag.AlignTop)
        self.heading = set_font_px(
            SubtitleLabel(_T("Застосування змін мережі")),
            FONT_PX["subtitle"],
            QFont.Weight.DemiBold,
        )
        head.addWidget(self.heading, 0, 1)
        self.what = BodyLabel(title)
        self.what.setWordWrap(True)
        head.addWidget(self.what, 1, 1)
        self.note = set_secondary(
            CaptionLabel(
                _T(
                    "Захист увімкнено: якщо зв'язок із платою пропаде, "
                    "попередні налаштування повернуться автоматично."
                )
            )
        )
        self.note.setWordWrap(True)
        head.addWidget(self.note, 2, 1)
        head.setColumnStretch(1, 1)
        self.viewLayout.addLayout(head)
        self.step_apply = StepRow(_T("Застосування змін"))
        self.step_check = StepRow(_T("Перевірка нового SSH-з'єднання"))
        self.step_decide = StepRow(_T("Ваше рішення"))
        for row in (self.step_apply, self.step_check, self.step_decide):
            self.viewLayout.addWidget(row)
        self.yesButton.hide()
        self.cancelButton.hide()
        self.keep_btn = PrimaryPushButton(FIF.ACCEPT, _T("Залишити зміни"))
        self.revert_btn = PushButton(FIF.RETURN, _T("Відкотити зараз"))
        self.close_btn = PrimaryPushButton(_T("Закрити"))
        self.close_btn.hide()
        for b in (self.keep_btn, self.revert_btn, self.close_btn):
            self.buttonLayout.addWidget(b, 1, Qt.AlignmentFlag.AlignVCenter)
        self.keep_btn.clicked.connect(self.keep_clicked.emit)
        self.revert_btn.clicked.connect(self.revert_clicked.emit)
        self.close_btn.clicked.connect(self.accept)
        self.keep_btn.setEnabled(False)
        self.widget.setMinimumWidth(540)
        self.step_apply.set(RUNNING, _T("Виконую команди на платі…"))
        self.step_check.set(PENDING, _T("Чекаю відповіді плати"))

    def reject(self) -> None:
        """Esc/закриття вікна не скасовують процес — лише після рішення."""
        if self.done_:
            super().reject()

    def finish(self, ok: bool, heading: str, detail: str) -> None:
        """Підсумок: заголовок, пояснення і єдина кнопка «Закрити»."""
        self.done_ = True
        self.heading.setText(heading)
        self.note.setText(detail)
        self.ring.set_result(ok)
        self.step_decide.set(OK if ok else WARN, _T("Підтверджено") if ok else detail)
        for b in (self.keep_btn, self.revert_btn):
            b.hide()
        self.close_btn.show()


class GuardFlow(QObject):
    """Стан-машина захищеної зміни. run_main — runner поточної сесії; open_session() (у робочому потоці) відкриває
    НОВЕ SSH-з'єднання і повертає runner (з тим самим sudo); close_session(r) його закриває.
    finished(result, message): result = confirmed | reverted | aborted | unknown. Поки result == "", операція на
    платі не вирішена (або плата ще не відповіла) — нові зміни мережі запускати не можна."""

    finished = pyqtSignal(str, str)

    def __init__(
        self,
        parent: QWidget,
        guarded: safe.Guarded,
        title: str,
        run_main: Runner,
        open_session: Callable[[], Runner],
        close_session: Callable[[Runner], None],
        timeout_s: int = safe.TIMEOUT_DEFAULT,
        inline: bool = False,
    ):
        super().__init__(parent)
        self.g = guarded
        self.run_main = run_main
        self.open_session = open_session
        self.close_session = close_session
        self.inline = inline
        self.timeout_s = timeout_s
        self.started = 0.0
        self.deadline = (
            0.0  # monotonic-час відкату за даними плати; 0 — ще не синхронізовано
        )
        self.result = ""
        self.applying = True  # guarded-скрипт ще не повернувся
        self.seen_op = False  # плата хоч раз підтвердила, що операція існує
        self.expired = False  # відлік закінчився — «Залишити» вже не допоможе
        self.reverting = False  # відкат запущено (кнопкою або підтвердження не вдалося)
        self.busy = False  # виконується «Залишити»/«Відкотити»
        self.applied_ok = False  # guarded-скрипт повернувся з кодом 0 (кроки завершені)
        self.wd_dead = (
            False  # плата повідомила: сторожа немає, автоматичного відкату не буде
        )
        self.polling = False  # виконується опитування статусу
        self.dialog = GuardDialog(parent, title, timeout_s)
        self.dialog.keep_clicked.connect(self.keep)
        self.dialog.revert_clicked.connect(self.revert)
        self.dialog.finished.connect(self._on_dialog_closed)
        self.tick = QTimer(self)
        self.tick.setInterval(1000)
        self.tick.timeout.connect(self._on_tick)
        self.poll = QTimer(self)
        self.poll.setSingleShot(True)
        self.poll.timeout.connect(self.check_session)

    # ------------------------------------------------------------ застосування
    def start(self) -> None:
        """Показати діалог, виконати guarded-скрипт поточним з'єднанням і почати опитування плати."""
        self.started = time.monotonic()
        self.dialog.show()
        g = self.g
        start_task(
            self,
            lambda: (
                self.run_main(g.command, True, g.stdin)
                if g.stdin is not None
                else self.run_main(g.command, True)
            ),
            self._on_applied,
            self._on_apply_error,
            self.inline,
        )
        if not self.inline and not self.result:
            self.tick.start()
            self.poll.start(FIRST_POLL_MS)

    def _on_apply_error(self, message: str) -> None:
        self._on_applied((-1, message))

    def _on_applied(self, res: object) -> None:
        self.applying = False
        if self.result:
            return
        code, out = cast(tuple[int, str], res)
        o = safe.parse_guarded(out)
        ours = o.op_id == self.g.op_id
        if (o.abort or o.reverted) and o.op_id in ("", self.g.op_id):
            msg = safe.abort_message(o.abort) if o.abort else _T("Зміни відкочено")
            self.dialog.step_apply.set(FAIL, msg)
            self._finish("aborted", False, _T("Зміни не застосовано"), msg)
            return
        if not ours and code != -1:
            # скрипт не дійшов навіть до EDT_ID (sudo заборонив sh, помилка оболонки) — нічого не змінено
            msg = last_line(out) or _TF("Помилка (код {0})", code)
            self.dialog.step_apply.set(FAIL, msg)
            self._finish("aborted", False, _T("Зміни не застосовано"), msg)
            return
        if code == -1:
            self.dialog.step_apply.set(
                WARN,
                _T(
                    "З'єднання перервалось під час застосування — перевіряю стан на платі"
                ),
            )
        elif o.failed:
            self.dialog.step_apply.set(
                WARN,
                _TF(
                    "Частина кроків завершилась помилкою: {0}",
                    ", ".join(str(n) for n in o.failed),
                ),
            )
        else:
            mode = (
                _T("checkpoint NetworkManager")
                if o.mode == "cp"
                else _T("резервна копія конфігурації")
            )
            self.dialog.step_apply.set(
                OK, _TF("Застосовано. Механізм відкату: {0}", mode)
            )
        self.applied_ok = code == 0
        self.dialog.step_decide.set(
            PENDING, _T("Натисніть «Залишити зміни», якщо все працює")
        )
        self._update_buttons()
        if self.inline:
            self.check_session()
        elif not self.polling:
            self.poll.start(VERIFY_DELAY_MS)

    # ------------------------------------------------------------ відлік
    def left_s(self) -> int:
        return max(0, round(self.deadline - time.monotonic()))

    def _sync(self, left: int, asked_at: float) -> None:
        """Відлік за лічильником сторожа на платі (переживає обрив основної сесії і будь-які затримки UI).
        asked_at — monotonic-час відправлення запиту статусу: left рахується від нього, а не від відповіді."""
        self.deadline = asked_at + max(0, left - LATENCY_MARGIN_S)
        if self.expired and left > LATENCY_MARGIN_S:
            # плата ще чекає рішення (локальний відлік поспішив) — «Залишити» знову доступне
            self.expired = False
            self.dialog.step_decide.set(
                PENDING, _T("Натисніть «Залишити зміни», якщо все працює")
            )
        self._update_buttons()
        self._on_tick()

    def _on_tick(self) -> None:
        if self.result or not self.deadline or self.wd_dead:
            return
        left = self.left_s()
        self.dialog.ring.set_left(left)
        if left > 0 or self.expired:
            return
        self.expired = True
        self._update_buttons()
        self.dialog.step_decide.set(
            RUNNING, _T("Час вийшов — плата повертає попередні налаштування…")
        )

    def _on_watchdog_dead(self) -> None:
        """Сторожа немає: автоматичного відкату не буде — рішення лише вручну (обидві кнопки доступні)."""
        if self.wd_dead:
            return
        self.wd_dead = True
        self.tick.stop()
        self.dialog.ring.set_stopped()
        self.dialog.step_decide.set(
            WARN, _T("Сторож не працює — залиште або відкотіть вручну")
        )
        self._update_buttons()

    def _can_keep(self) -> bool:
        """«Залишити» — лише коли плата сама повідомила відлік (кроки завершені, сторож рахує) або сторожа немає."""
        if self.result or self.busy or self.reverting:
            return False
        return self.wd_dead or (bool(self.deadline) and not self.expired)

    def _can_revert(self) -> bool:
        """«Відкотити» — не під час кроків: після відліку від плати, успішного застосування або без сторожа."""
        if self.result or self.busy or self.reverting:
            return False
        return self.wd_dead or self.applied_ok or bool(self.deadline)

    def _update_buttons(self) -> None:
        if self.result:
            return
        self.dialog.keep_btn.setEnabled(self._can_keep())
        self.dialog.revert_btn.setEnabled(self._can_revert())

    # ------------------------------------------------------------ опитування
    def _with_session(self, fn: Callable[[Runner], object]) -> Callable[[], object]:
        def job() -> object:
            r = self.open_session()
            try:
                return fn(r)
            finally:
                try:
                    self.close_session(r)
                except Exception:  # noqa: BLE001, S110 — закриття вже непотрібного з'єднання не впливає на результат
                    pass

        return job

    def _cap_reached(self) -> bool:
        return time.monotonic() - self.started > self.timeout_s + POLL_CAP_EXTRA_S

    def _schedule_poll(self) -> None:
        if self.result or self.inline:
            return
        if self._cap_reached():
            self._finish(
                "unknown",
                False,
                _T("Стан невідомий"),
                _T(
                    "Плата так і не відповіла. Якщо зв'язок не відновиться, зміни буде відкочено "
                    "автоматично; перевірте мережу вручну"
                ),
            )
            return
        self.poll.start(POLL_MS)

    def check_session(self) -> None:
        """Нове SSH-з'єднання + статус операції на платі (pending + left= / confirmed / reverted …)."""
        if self.result or self.polling:
            return
        self.polling = True
        if not self.seen_op:
            self.dialog.step_check.set(RUNNING, _T("Відкриваю нове SSH-з'єднання…"))
        cmd = safe.build_status(self.g.op_id)

        def ask(r: Runner) -> tuple[int, str, float]:
            asked_at = (
                time.monotonic()
            )  # якір відліку — момент запиту, а не (можливо запізнілої) відповіді
            code, out = r(cmd, True)
            return code, out, asked_at

        start_task(
            self,
            self._with_session(ask),
            self._on_status,
            self._on_status_failed,
            self.inline,
        )

    def _on_status(self, res: object) -> None:
        self.polling = False
        if self.result:
            return
        code, out, asked_at = cast(tuple[int, str, float], res)
        token = safe.status_token(out)
        if code != 0 or not token:
            self._on_status_failed(last_line(out) or _TF("Помилка (код {0})", code))
            return
        if token == "pending":
            self.seen_op = True
            left = safe.parse_left(out)
            if safe.watchdog_dead(out):
                self.dialog.step_check.set(
                    OK,
                    _T("Нове з'єднання працює — плата досяжна з новими налаштуваннями"),
                )
                self._on_watchdog_dead()
            elif left is None:
                # кроки на платі ще виконуються: числа немає, доки відлік сторожа не почався
                self.dialog.step_check.set(
                    OK,
                    _T(
                        "Нове з'єднання працює. Чекаю відповіді плати: відлік почнеться після кроків"
                    ),
                )
            else:
                self.dialog.step_check.set(
                    OK,
                    _T("Нове з'єднання працює — плата досяжна з новими налаштуваннями"),
                )
                self._sync(left, asked_at)
            self._update_buttons()
        elif token == "reverting":
            self.seen_op = True
            self.reverting = True
            self._update_buttons()
            self.dialog.step_decide.set(
                RUNNING, _T("Плата повертає попередні налаштування…")
            )
        elif token == "unknown":
            if self.applying:
                self.dialog.step_check.set(
                    RUNNING, _T("Чекаю, поки плата почне застосування…")
                )
            else:
                self._finish(
                    "unknown",
                    False,
                    _T("Зміни не застосовано"),
                    _T(
                        "Операцію на платі не знайдено — зміни, найімовірніше, не застосовано. "
                        "Перевірте налаштування мережі"
                    ),
                )
                return
        else:
            self._finish_by_status(token)
            return
        self._schedule_poll()

    def _on_status_failed(self, message: str) -> None:
        self.polling = False
        if self.result:
            return
        self.dialog.step_check.set(
            FAIL,
            _TF(
                "Плата ще не відповідає ({0}). Повторюю; якщо зв'язку не буде — "
                "зміни буде відкочено автоматично",
                message,
            ),
        )
        self._schedule_poll()

    # ------------------------------------------------------------ рішення
    def keep(self) -> None:
        """«Залишити зміни»: build_confirm через НОВЕ з'єднання (доводить, що нова конфігурація досяжна)."""
        if not self._can_keep():
            return
        self.busy = True
        self._update_buttons()
        self.dialog.step_decide.set(RUNNING, _T("Підтверджую зміни…"))
        op_id = self.g.op_id
        start_task(
            self,
            self._with_session(lambda r: r(safe.build_confirm(op_id), True)),
            self._on_decision,
            self._on_keep_failed,
            self.inline,
        )

    def _on_keep_failed(self, message: str) -> None:
        self.busy = False
        if self.result:
            return
        self._update_buttons()
        self.dialog.step_decide.set(
            FAIL,
            _TF(
                "Не вдалося підтвердити ({0}). Спробуйте ще раз — або зміни буде "
                "відкочено автоматично",
                message,
            ),
        )

    def revert(self) -> None:
        """«Відкотити зараз»: build_revert_now (новим з'єднанням, а якщо воно не відкривається — поточним)."""
        if not self._can_revert():
            return
        self.busy = True
        self._update_buttons()
        self.dialog.step_decide.set(RUNNING, _T("Повертаю попередні налаштування…"))
        cmd = safe.build_revert_now(self.g.op_id)

        def job() -> object:
            try:
                return self._with_session(lambda r: r(cmd, True))()
            except Exception:  # noqa: BLE001 — нове з'єднання не відкрилось: пробуємо поточним
                return self.run_main(cmd, True)

        start_task(self, job, self._on_decision, self._on_revert_failed, self.inline)

    def _on_revert_failed(self, message: str) -> None:
        self.busy = False
        if self.result:
            return
        self._update_buttons()
        self.dialog.step_decide.set(
            FAIL,
            _TF(
                "Не вдалося відкотити ({0}). Сторож на платі відкотить зміни "
                "автоматично, коли час вийде",
                message,
            ),
        )

    def _on_decision(self, res: object) -> None:
        self.busy = False
        if self.result:
            return
        code, out = cast(tuple[int, str], res)
        decision = safe.decision_token(out)
        if code != 0 or not decision:
            # невідомо, чи дійшла команда: рішення могло бути ухвалене — дізнаємось опитуванням
            self._update_buttons()
            self.dialog.step_decide.set(
                FAIL,
                _TF(
                    "Відповідь плати не отримано ({0}). Перевіряю стан…",
                    last_line(out) or code,
                ),
            )
            self._schedule_poll()
            return
        if decision in ("confirmed", "reverted"):
            self._finish_by_status(decision)
            return
        if decision == "unknown":
            self._finish(
                "unknown",
                False,
                _T("Стан невідомий"),
                _T("Операцію на платі не знайдено"),
            )
            return
        if decision == "reverting":
            self.reverting = True
        self._update_buttons()
        self.dialog.step_decide.set(RUNNING, _T("Плата ще вирішує… Чекаю підсумку"))
        if self.inline:
            self.check_session()
        else:
            self._schedule_poll()

    # ------------------------------------------------------------ підсумок
    def _finish_by_status(self, status: str) -> None:
        if status == "confirmed":
            self._finish(
                "confirmed",
                True,
                _T("Зміни збережено"),
                _T("Нові налаштування мережі залишено"),
            )
        elif status == "reverted":
            self._finish(
                "reverted",
                False,
                _T("Відкат виконано"),
                _T("Повернуто попередні налаштування мережі"),
            )
        elif status == "aborted":
            self._finish(
                "aborted",
                False,
                _T("Зміни не застосовано"),
                _T("Операцію скасовано на платі"),
            )

    def _finish(self, result: str, ok: bool, heading: str, detail: str) -> None:
        if self.result:
            return
        self.result = result
        self.tick.stop()
        self.poll.stop()
        self.dialog.finish(ok, heading, detail)
        self.finished.emit(result, detail)

    def _on_dialog_closed(self, _code: int) -> None:
        """Після «Закрити» діалог і сам процес більше не потрібні (у діалозі лишались би деталі операції)."""
        if self.result:
            self.dialog.deleteLater()
            self.deleteLater()
