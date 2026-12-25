"""Розділ «Камери»: ESP32-CAM, Raspberry Pi по SSH, USB/UVC, RTSP/ONVIF, MJPEG по HTTP.
Сітка 1 або 2×2, знімки, запис у MJPEG-AVI, налаштування сенсора, діагностика (Wi-Fi чи живлення)."""
from core.i18n import _T, _TF
import copy

from PyQt6.QtCore import QUrl, Qt, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QGridLayout, QHBoxLayout, QListWidget, QListWidgetItem, QMenu, QMessageBox,
                             QScrollArea, QSplitter, QStackedWidget, QVBoxLayout, QWidget, QFrame)
from qfluentwidgets import FluentIcon as FIF, CaptionLabel, CheckBox, PrimaryPushButton, PushButton, SegmentedWidget

from core.app_settings import settings
from core.ui import Card, EmptyState, PageHeader, set_secondary
from .dialogs import CameraDialog, FirmwareDialog, OnvifDialog, ScanDialog
from .panels import Esp32Panel, InfoPanel, RpiPanel, UsbPanel
from .view import KIND_FIF, KINDS, CameraTile, media_dir


class CamerasPage(QWidget):
    notify = pyqtSignal(str, str, str)
    open_build_project = pyqtSignal(str)     # папка згенерованої прошивки → розділ «Збірка»

    def __init__(self, parent=None):
        super().__init__(parent)
        self.active = None
        self.maximized = None
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)
        header = PageHeader("📷", _T("Камери"), _T("ESP32-CAM, камери Raspberry Pi по SSH, USB-камери, RTSP/ONVIF: "
                                                    "перегляд, знімки, запис, налаштування сенсора"))
        root.addWidget(header)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btn_add = PrimaryPushButton(FIF.ADD, _T("Додати камеру"))
        m = QMenu(self)
        for k in ("esp32", "rpi", "usb", "rtsp", "mjpeg"):
            m.addAction(KIND_FIF[k].qicon(), KINDS[k], lambda k=k: self.add_camera(k))
        self.btn_add.setMenu(m)
        bar.addWidget(self.btn_add)
        b = PushButton(FIF.SEARCH, _T("Знайти ESP32-CAM"))
        b.clicked.connect(self.scan_esp)
        bar.addWidget(b)
        b = PushButton(FIF.SEARCH, _T("ONVIF"))
        b.setToolTip(_T("Пошук IP-камер у мережі й отримання адреси RTSP"))
        b.clicked.connect(self.scan_onvif)
        bar.addWidget(b)
        b = PushButton(FIF.DEVELOPER_TOOLS, _T("Прошивка ESP32-CAM…"))
        b.clicked.connect(self.make_firmware)
        bar.addWidget(b)
        bar.addStretch(1)
        self.chk_burn = CheckBox(_T("Час і FPS у знімках і записі"))
        self.chk_burn.setChecked(bool(settings.get("cam_burn_overlay")))
        self.chk_burn.toggled.connect(lambda v: settings.put(cam_burn_overlay=v))
        bar.addWidget(self.chk_burn)
        b = PushButton(FIF.FOLDER, _T("Знімки"))
        b.setToolTip(_T("Відкрити папку зі знімками й записами"))
        b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(media_dir())))
        bar.addWidget(b)
        self.seg = SegmentedWidget()
        self.seg.addItem("1", "1", lambda: self.set_layout(1))
        self.seg.addItem("4", "2×2", lambda: self.set_layout(4))
        bar.addWidget(self.seg)
        root.addLayout(bar)

        split = QSplitter(Qt.Orientation.Horizontal)
        # ---- список камер
        left = Card(_T("Камери"), _T("Двічі клацніть — показати в активній плитці"))
        self.list = QListWidget()
        self.list.setMinimumWidth(200)
        self.list.itemDoubleClicked.connect(self._show_item)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._list_menu)
        self.list_empty = EmptyState(FIF.CAMERA, _T("Камер ще немає"),
                                     _T("Додайте камеру або знайдіть ESP32-CAM у мережі."))
        self.list_empty.layout().setContentsMargins(4, 8, 4, 8)
        self.list_stack = QStackedWidget()
        self.list_stack.addWidget(self.list_empty)
        self.list_stack.addWidget(self.list)
        left.body.addWidget(self.list_stack, 1)
        row = QHBoxLayout()
        self.btn_edit = PushButton(FIF.EDIT, _T("Змінити"))
        self.btn_edit.clicked.connect(self.edit_selected)
        self.btn_del = PushButton(FIF.DELETE, _T("Видалити"))
        self.btn_del.clicked.connect(self.delete_selected)
        row.addWidget(self.btn_edit)
        row.addWidget(self.btn_del)
        left.body.addLayout(row)
        split.addWidget(left)
        # ---- сітка
        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(8)
        self.tiles = []
        for i in range(4):
            t = CameraTile(i)
            t.activated.connect(self.set_active)
            t.notify.connect(self.notify.emit)
            t.maximize.connect(self.toggle_maximize)
            self.tiles.append(t)
        split.addWidget(self.grid_host)
        # ---- налаштування активної камери
        right = Card(_T("Налаштування"))
        self.lbl_active = set_secondary(CaptionLabel(_T("Виберіть плитку з камерою")))
        self.lbl_active.setWordWrap(True)
        right.body.addWidget(self.lbl_active)
        self.panels = QStackedWidget()
        self.p_empty = EmptyState(FIF.CAMERA, _T("Камеру не вибрано"),
                                  _T("Клацніть плитку з камерою — тут з'являться налаштування сенсора й діагностика."))
        self.p_esp = Esp32Panel()
        self.p_esp.firmware_requested.connect(self.make_firmware)
        self.p_rpi = RpiPanel()
        self.p_usb = UsbPanel()
        self.p_info = InfoPanel()
        for p in (self.p_empty, self.p_esp, self.p_rpi, self.p_usb, self.p_info):
            if hasattr(p, "notify"):
                p.notify.connect(self.notify.emit)
            self.panels.addWidget(p)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)
        sc.setWidget(self.panels)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sc.setMinimumWidth(340)
        right.body.addWidget(sc, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 0)
        split.setSizes([230, 900, 360])
        root.addWidget(split, 1)

        self.reload_list()
        n = int(settings.get("cam_layout") or 1)
        self.seg.setCurrentItem("4" if n == 4 else "1")
        self.set_layout(4 if n == 4 else 1)
        assigned = settings.get("cam_tiles") or []
        for t, cid in zip(self.tiles, assigned):
            cfg = self.camera(cid)
            if cfg:
                t.assign(cfg)
        self.set_active(self.tiles[0])

    # ------------------------------ дані
    def cameras(self):
        return list(settings.get("cameras") or [])

    def camera(self, cid):
        return next((copy.deepcopy(c) for c in self.cameras() if c.get("id") == cid), None) if cid else None

    def _save_cameras(self, cams):
        settings.put(cameras=cams)
        self.reload_list()

    def _save_tiles(self):
        settings.put(cam_tiles=[t.cfg["id"] if t.cfg else "" for t in self.tiles])

    def reload_list(self):
        cur = self.list.currentItem().data(Qt.ItemDataRole.UserRole) if self.list.currentItem() else None
        self.list.clear()
        for c in self.cameras():
            it = QListWidgetItem(KIND_FIF.get(c["kind"], FIF.CAMERA).qicon(), c.get("name", ""))
            it.setToolTip(KINDS.get(c["kind"], c["kind"]) + "\n" + (c.get("host") or c.get("url") or
                                                                     c.get("profile") or c.get("device_name") or ""))
            it.setData(Qt.ItemDataRole.UserRole, c["id"])
            self.list.addItem(it)
            if c["id"] == cur:
                self.list.setCurrentItem(it)
        self.list_stack.setCurrentWidget(self.list if self.cameras() else self.list_empty)

    def _upsert(self, cfg, show=True):
        cams = [c for c in self.cameras() if c["id"] != cfg["id"]]
        old = next((c for c in self.cameras() if c["id"] == cfg["id"]), None)
        if old:
            cams.insert(next(i for i, c in enumerate(self.cameras()) if c["id"] == cfg["id"]), cfg)
        else:
            cams.append(cfg)
        self._save_cameras(cams)
        for t in self.tiles:                   # змінену камеру перезапускаємо в її плитках
            if t.cfg and t.cfg["id"] == cfg["id"]:
                run = t.running()
                t.assign(copy.deepcopy(cfg), start=run)
        if show and not old:
            self.show_camera(cfg["id"])

    def add_stream(self, name, url):
        """RTSP-камера з іншого розділу (напр. Luckfox rkipc): додати, якщо ще немає, і показати."""
        import uuid
        old = next((c for c in self.cameras() if c.get("url") == url), None)
        if old:
            self.show_camera(old["id"])
            return
        self._upsert({"id": uuid.uuid4().hex[:10], "kind": "rtsp", "name": name, "url": url, "user": ""})

    # ------------------------------ дії
    def add_camera(self, kind):
        d = CameraDialog(kind, parent=self)
        if d.exec():
            self._upsert(d.cfg)

    def _selected_id(self):
        it = self.list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def edit_selected(self):
        cfg = self.camera(self._selected_id())
        if not cfg:
            return
        d = CameraDialog(cfg["kind"], cfg, parent=self)
        if d.exec():
            self._upsert(d.cfg, show=False)

    def delete_selected(self):
        cfg = self.camera(self._selected_id())
        if not cfg:
            return
        if QMessageBox.question(self, _T("Видалити камеру?"), _TF('Видалити «{0}» зі списку?', cfg["name"])) \
                != QMessageBox.StandardButton.Yes:
            return
        for t in self.tiles:
            if t.cfg and t.cfg["id"] == cfg["id"]:
                t.assign(None)
        try:
            from ssh import secrets_store
            secrets_store.delete_password("camera:" + cfg["id"])
        except Exception:
            pass
        self._save_cameras([c for c in self.cameras() if c["id"] != cfg["id"]])
        self._save_tiles()
        self.set_active(self.active)

    def _list_menu(self, pos):
        cid = self._selected_id()
        if not cid:
            return
        m = QMenu(self)
        for i in range(self.visible_count()):
            m.addAction(_TF('Показати в плитці {0}', i + 1), lambda i=i: self.show_camera(cid, self.tiles[i]))
        m.addSeparator()
        m.addAction(_T("Змінити…"), self.edit_selected)
        m.addAction(_T("Видалити"), self.delete_selected)
        m.exec(self.list.mapToGlobal(pos))

    def _show_item(self, it):
        cid = it.data(Qt.ItemDataRole.UserRole)
        if cid:
            self.show_camera(cid)

    def show_camera(self, cid, tile=None):
        cfg = self.camera(cid)
        if not cfg:
            return
        tile = tile or self.active or self.tiles[0]
        if self.tiles.index(tile) >= self.visible_count():
            tile = self.tiles[0]
        for t in self.tiles:                   # одна камера ESP32 віддає потік лише одному клієнту
            if t is not tile and t.cfg and t.cfg["id"] == cid:
                t.assign(None)
        tile.assign(cfg, start=True)
        self._save_tiles()
        self.set_active(tile)

    def scan_esp(self):
        d = ScanDialog(self)
        if d.exec():
            known = {c.get("host") for c in self.cameras() if c["kind"] == "esp32"}
            added = 0
            import uuid
            for ip, name in d.selected():
                if ip in known:
                    continue
                self._upsert({"id": uuid.uuid4().hex[:10], "kind": "esp32", "host": ip, "stream_port": 81,
                              "name": f"{name} {ip}" if name and name not in ("ESP32-CAM",) else f"ESP32-CAM {ip}"},
                             show=added == 0)
                added += 1

    def scan_onvif(self):
        d = OnvifDialog(self)
        if d.exec() and d.camera:
            self._upsert(d.camera)

    def make_firmware(self):
        d = FirmwareDialog(self)
        if d.exec() and d.folder:
            self.notify.emit(_T("Проєкт прошивки створено"), d.folder, "info")
            self.open_build_project.emit(d.folder)

    # ------------------------------ сітка
    def visible_count(self):
        return 1 if self.maximized is not None else self._layout

    def set_layout(self, n):
        self._layout = n
        self.maximized = None
        settings.put(cam_layout=n)
        self._relayout()

    def _relayout(self):
        for t in self.tiles:
            self.grid.removeWidget(t)
            t.hide()
        if self.maximized is not None:
            self.grid.addWidget(self.maximized, 0, 0)
            self.maximized.show()
            return
        for i in range(self._layout):
            self.grid.addWidget(self.tiles[i], i // 2, i % 2)
            self.tiles[i].show()
        for i in range(self._layout, 4):        # приховані плитки не тягнуть трафік
            if self.tiles[i].running():
                self.tiles[i].stop()
        if self.active and self.tiles.index(self.active) >= self._layout:
            self.set_active(self.tiles[0])

    def toggle_maximize(self, tile):
        if self._layout == 1:
            return
        self.maximized = None if self.maximized is tile else tile
        self._relayout()
        self.set_active(tile)

    def set_active(self, tile):
        self.active = tile
        for t in self.tiles:
            t.set_active(t is tile and self._layout > 1)
        cfg = tile.cfg if tile else None
        if not cfg:
            self.lbl_active.setText(_T("Виберіть плитку з камерою"))
            self.panels.setCurrentWidget(self.p_empty)
            return
        self.lbl_active.setText(f"<b>{cfg.get('name', '')}</b> · "
                                f"{KINDS.get(cfg['kind'], '')}")
        panel = {"esp32": self.p_esp, "rpi": self.p_rpi, "usb": self.p_usb}.get(cfg["kind"], self.p_info)
        if panel is not self.panels.currentWidget() or panel.tile is not tile or panel.cfg.get("id") != cfg["id"]:
            panel.set_tile(tile)
        self.panels.setCurrentWidget(panel)

    def running_count(self):
        return sum(1 for t in self.tiles if t.running())

    def recording(self):
        return any(t.rec for t in self.tiles)

    def shutdown(self):
        for t in self.tiles:
            t.shutdown()
        for p in (self.p_esp, self.p_rpi, self.p_usb, self.p_info):
            p.shutdown()
