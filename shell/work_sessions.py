"""Робочі сесії: зберегти й відновити стан роботи — відкритий розділ, Serial-порт і його вкладку, підключення ROS 2
з вкладкою, відкриті SSH-профілі. Наприклад, «Робот на столі»: ESP32 на /dev/ttyUSB0 @ 921600, ROS 2 на роботі по SSH,
вкладка «Карта», SSH-термінал до Raspberry Pi — одним клацанням.

Зберігаються в налаштуваннях (work_sessions); «last» — автоматичний знімок при виході."""
from core.i18n import _T, _TF
import time

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QInputDialog, QMenu, QMessageBox

from core.app_settings import settings

# налаштування Serial-монітора, що належать до сесії (вигляд, протокол, час, розбір)
SERIAL_KEYS = ("serial_view", "serial_ts_mode", "serial_protocol", "serial_line_ending", "serial_frame_gap_ms",
               "serial_databits", "serial_parity", "serial_stopbits", "serial_flow", "serial_conn_mode",
               "serial_net_host", "serial_net_port", "serial_elf", "serial_send_crc")
LAST = "⟲ last"


def _serial_state(win):
    s = win.serial
    st = {"open": bool(s.worker), "device": "", "baud": s.baud_combo.text().strip(), "tab": s.tabs.currentIndex(),
          "settings": {k: settings.get(k) for k in SERIAL_KEYS if settings.get(k) is not None}}
    dev = getattr(s.worker, "port", None) if s.worker else None
    if not dev:
        dev = s.port_combo.currentData() or s.port_combo.text().strip()
    st["device"] = dev or ""
    return st


def _ros_state(win):
    r = win.ros2
    return {"target": r.target.currentData() or "local", "distro": r.distro.currentText(), "workspace": r.ws.text().strip(),
            "domain": r.domain.value(), "rmw": r.rmw.currentData(), "localhost": r.local_only.isChecked(),
            "connected": r.is_connected(), "tab": r.tabs.currentIndex()}


def _ssh_state(win):
    names = []
    try:
        tabs = win.ssh.tabs
        for i in range(tabs.count()):
            n = getattr(tabs.widget(i), "_conn_profile_name", "")
            if n and n not in names:
                names.append(n)
    except Exception:
        pass
    return names


def current_page(win):
    w = win.stack.currentWidget()
    return next((k for k, h in win._holders.items() if h is w), "home")


def capture(win, name):
    # ROS 2 ще не відкривали в цьому запуску → не створювати сторінку, а взяти стан із попереднього знімка
    pages = getattr(win, "pages", None)
    if pages is not None and hasattr(pages, "is_built") and not pages.is_built("ros2"):
        ros = dict((load_all().get(name) or load_all().get(LAST) or {}).get("ros2") or {}, connected=False)
    else:
        ros = _ros_state(win)
    return {"name": name, "saved": time.time(), "page": current_page(win), "serial": _serial_state(win),
            "ros2": ros, "ssh": _ssh_state(win)}


def load_all():
    return dict(settings.get("work_sessions") or {})


def save(sess):
    all_ = load_all()
    all_[sess["name"]] = sess
    settings.put(work_sessions=all_)


def delete(name):
    all_ = load_all()
    all_.pop(name, None)
    settings.put(work_sessions=all_)


def describe(sess):
    parts = []
    s = sess.get("serial") or {}
    if s.get("open") and s.get("device"):
        parts.append(f"🔌 {s['device']} @ {s.get('baud', '')}")
    r = sess.get("ros2") or {}
    if r.get("connected"):
        parts.append(f"🐢 ROS 2 {r.get('target', 'local')}")
    if sess.get("ssh"):
        parts.append("🖥 " + ", ".join(sess["ssh"]))
    return " · ".join(parts) or _T("лише розділ і налаштування")


def apply(win, sess):
    """Відновити сесію. Повертає список кроків (для повідомлення)."""
    done = []
    s = sess.get("serial") or {}
    if s.get("settings"):
        settings.put(**s["settings"])
    ser = win.serial
    if s.get("open") and s.get("device"):
        if not (ser.worker and getattr(ser.worker, "port", None) == s["device"]):
            ser.open_port(s["device"], s.get("baud") or None)
        done.append(_TF("Serial: {0}", s["device"]))
    elif s.get("device") and not ser.worker:
        idx = next((i for i in range(ser.port_combo.count()) if ser.port_combo.itemData(i) == s["device"]), -1)
        if idx >= 0:
            ser.port_combo.setCurrentIndex(idx)
        else:
            ser.port_combo.setText(s["device"])
        if s.get("baud"):
            ser.baud_combo.setText(str(s["baud"]))
    if isinstance(s.get("tab"), int) and 0 <= s["tab"] < ser.tabs.count():
        ser.tabs.setCurrentIndex(s["tab"])

    r = sess.get("ros2") or {}
    if r and (r.get("connected") or sess.get("page") == "ros2" or win.pages.is_built("ros2")):
        rp = win.ros2
    else:
        r = {}
    if r:
        if not rp.is_connected():
            rp._fill_targets()
            i = rp.target.findData(r.get("target") or "local")
            if i >= 0:
                rp.target.setCurrentIndex(i)
            if r.get("distro"):
                j = rp.distro.findText(r["distro"])
                if j >= 0:
                    rp.distro.setCurrentIndex(j)
            rp.ws.setText(r.get("workspace") or "")
            if isinstance(r.get("domain"), int):
                rp.domain.setValue(r["domain"])
            j = rp.rmw.findData(r.get("rmw"))
            if j >= 0:
                rp.rmw.setCurrentIndex(j)
            rp.local_only.setChecked(bool(r.get("localhost")))
            if r.get("connected"):
                rp._toggle()
                done.append(_TF("ROS 2: {0}", r.get("target", "local")))
        if isinstance(r.get("tab"), int) and 0 <= r["tab"] < rp.tabs.count():
            rp.tabs.setCurrentIndex(r["tab"])

    names = [n for n in (sess.get("ssh") or []) if n not in _ssh_state(win)]
    if names:
        try:
            win.ssh.open_profiles(names)
            done.append(_TF("SSH: {0}", ", ".join(names)))
        except Exception:
            pass
    win.go(sess.get("page") or "home")
    return done


class SessionsMenu(QMenu):
    """Меню «Робочі сесії»: зберегти поточну, відновити, видалити, відновлювати останню при запуску."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.aboutToShow.connect(self._fill)

    def _fill(self):
        self.clear()
        self.addAction(_T("💾 Зберегти поточну сесію…"), self.save_dialog)
        all_ = load_all()
        named = sorted((n for n in all_ if n != LAST), key=lambda n: -all_[n].get("saved", 0))
        if all_.get(LAST):
            self.addSeparator()
            a = self.addAction(_T("⟲ Як при останньому виході"), lambda: self.restore(LAST))
            a.setToolTip(describe(all_[LAST]))
        if named:
            self.addSeparator()
            for n in named:
                a = self.addAction("💼 " + n, lambda n=n: self.restore(n))
                a.setToolTip(describe(all_[n]))
            dm = self.addMenu(_T("🗑 Видалити"))
            for n in named:
                dm.addAction(n, lambda n=n: (delete(n), self.win.notifier.show_message(_T("Сесії"), _TF("Видалено: {0}", n), "info")))
        self.addSeparator()
        a = self.addAction(_T("Відновлювати останню сесію при запуску"))
        a.setCheckable(True)
        a.setChecked(bool(settings.get("restore_last_session")))
        a.toggled.connect(lambda v: settings.put(restore_last_session=v))
        self.setToolTipsVisible(True)

    def save_dialog(self):
        names = sorted(n for n in load_all() if n != LAST)
        name, ok = QInputDialog.getItem(self.win, _T("Зберегти сесію"),
                                        _T("Назва (наприклад «Робот на столі»). Зберігаються: розділ, Serial-порт і вкладка, "
                                           "ROS 2 і вкладка, відкриті SSH-профілі."), names, 0, True)
        name = (name or "").strip()
        if not ok or not name:
            return
        if name in names and QMessageBox.question(self.win, _T("Сесії"), _TF("Перезаписати «{0}»?", name)) \
                != QMessageBox.StandardButton.Yes:
            return
        sess = capture(self.win, name)
        save(sess)
        self.win.notifier.show_message(_T("Сесію збережено"), f"💼 {name}: {describe(sess)}", "ok")

    def restore(self, name):
        sess = load_all().get(name)
        if not sess:
            return
        steps = apply(self.win, sess)
        title = _T("Сесію відновлено") if name != LAST else _T("Останню сесію відновлено")
        self.win.notifier.show_message(title, ("💼 " + (name if name != LAST else "") + "  " + " · ".join(steps)).strip(), "ok")


def save_last(win):
    try:
        save(capture(win, LAST))
    except Exception:
        pass


def restore_last_on_start(win):
    if settings.get("restore_last_session") and load_all().get(LAST):
        QTimer.singleShot(800, lambda: apply(win, load_all()[LAST]))
