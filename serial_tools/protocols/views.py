"""Панелі візуалізації під кожен протокол."""
from core.i18n import _T, _TF
import math
import re
import time
from .. import timefmt

from PyQt6.QtCore import QUrl, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog,
                             QLabel, QListWidget, QListWidgetItem, QMenu, QMessageBox, QSplitter, QTableWidget,
                             QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from qfluentwidgets import CaptionLabel, CheckBox, ComboBox, LineEdit, PushButton, StrongBodyLabel
from qfluentwidgets import FluentIcon as FIF
from core.ui import Card, copy_text, kind_color, set_secondary, theme_icon

from .gnss import CONST_COLOR
from .mavlink import SEVERITY_KIND, enum_name
from .widgets import ChannelBars, Horizon, SkyPlot, SnrBars, Sticks, Tile, TrackView, age_text


def _tiles(grid, spec, cols=6):
    out = {}
    for i, (k, title, tip) in enumerate(spec):
        t = Tile(title, tip)
        grid.addWidget(t, i // cols, i % cols)
        out[k] = t
    return out


def _v(x, fmt="{:.1f}", dash="—"):
    return dash if x is None else fmt.format(x)


class _View(QWidget):
    send = pyqtSignal(bytes, str)

    def __init__(self):
        super().__init__()
        self.dec = None

    def set_decoder(self, dec):
        self.dec = dec
        self.refresh()

    def refresh(self):
        pass

    def _cmd_button(self, title, cmds):
        b = PushButton(FIF.SEND, title)
        m = QMenu(self)
        for name, data, tip in cmds:
            a = m.addAction(name, lambda d=data, n=name: self.send.emit(d, n))
            a.setToolTip(tip)
        m.setToolTipsVisible(True)
        b.setMenu(m)
        return b


# ================================ GNSS ================================
class GnssView(_View):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        grid = QGridLayout()
        grid.setSpacing(6)
        self.t = _tiles(grid, [
            ("fix", _T("Фікс"), _T("Тип розв'язку: немає / 2D / 3D / DGPS / RTK")),
            ("sats", _T("Супутники"), _T("використовуються у фіксі / видно")),
            ("lat", _T("Широта"), ""), ("lon", _T("Довгота"), ""),
            ("alt", _T("Висота (MSL)"), _T("над рівнем моря; нижче — висота геоїда")),
            ("speed", _T("Швидкість"), ""), ("course", _T("Курс"), _T("напрямок руху відносно півночі")),
            ("dop", "HDOP / PDOP", _T("геометричний фактор точності: <1 відмінно, 1–2 добре, 2–5 прийнятно, >5 погано")),
            ("acc", _T("Точність"), _T("оцінка приймача (UBX) hAcc/vAcc, м")),
            ("time", _T("Час UTC"), ""), ("ttff", _T("Перший фікс"), _T("час до першого фіксу від початку прийому")),
            ("src", _T("Джерело"), _T("NMEA і/або UBX; версія модуля")),
        ])
        lay.addLayout(grid)
        bar = QHBoxLayout()
        b = PushButton(FIF.COPY, _T("Копіювати координати"))
        b.clicked.connect(self._copy)
        bar.addWidget(b)
        b = PushButton(FIF.GLOBE, _T("Відкрити на карті"))
        b.setToolTip(_T("OpenStreetMap у браузері"))
        b.clicked.connect(self._map)
        bar.addWidget(b)
        b = PushButton(FIF.BROOM, _T("Очистити трек"))
        b.clicked.connect(lambda: self.dec and self.dec.state["track"].clear())
        bar.addWidget(b)
        b = PushButton(FIF.SAVE, _T("Трек…"))
        m = QMenu(self)
        m.addAction("GPX (Strava, OsmAnd, Garmin, QGIS)", lambda: self._export("gpx"))
        m.addAction("KML (Google Earth / Maps)", lambda: self._export("kml"))
        m.addAction(_T("CSV (час, широта, довгота, висота)"), lambda: self._export("csv"))
        b.setMenu(m)
        bar.addWidget(b)
        from .gnss import GnssDecoder
        bar.addWidget(self._cmd_button(_T("Команди u-blox"), GnssDecoder.commands()))
        bar.addStretch(1)
        self.lbl_const = StrongBodyLabel("")
        bar.addWidget(self.lbl_const)
        lay.addLayout(bar)
        split = QSplitter(Qt.Orientation.Horizontal)
        c1 = Card(_T("Небосхил"), _T("зеніт у центрі, горизонт по колу; заливка — супутник у фіксі"))
        self.sky = SkyPlot()
        c1.body.addWidget(self.sky, 1)
        c2 = Card(_T("Рівні сигналів"))
        self.snr = SnrBars()
        c2.body.addWidget(self.snr, 1)
        c3 = Card(_T("Трек"))
        self.track = TrackView()
        c3.body.addWidget(self.track, 1)
        for c in (c1, c2, c3):
            split.addWidget(c)
        split.setSizes([300, 420, 300])
        lay.addWidget(split, 1)

    def refresh(self):
        if not self.dec:
            return
        st = self.dec.state
        sats = self.dec.visible_sats()
        used = sum(1 for s in sats if s["used"])
        q = st["fix_q"]
        lvl = "ok" if q and (st["fix_type"] or 3) >= 3 else "warn" if q else "bad" if st["fix_q"] is not None else None
        self.t["fix"].set(st["fix_text"], age_text(st["last_fix_ts"]) if st["last_fix_ts"] else "", lvl)
        self.t["sats"].set(f"{st['used'] or used} / {st['in_view'] or len(sats)}", _T("у фіксі / видно"))
        self.t["lat"].set(_v(st["lat"], "{:.7f}"), "N" if (st["lat"] or 0) >= 0 else "S")
        self.t["lon"].set(_v(st["lon"], "{:.7f}"), "E" if (st["lon"] or 0) >= 0 else "W")
        self.t["alt"].set(_v(st["alt"], _T("{:.1f} м")), _TF('геоїд {0:.1f} м', st['geoid']) if st["geoid"] is not None else "")
        self.t["speed"].set(_v(st["speed_kmh"], _T("{:.1f} км/год")),
                            _v(None if st["speed_kmh"] is None else st["speed_kmh"] / 3.6, _T("{:.2f} м/с")))
        self.t["course"].set(_v(st["course"], "{:.1f}°"), self._compass(st["course"]))
        hd = st["hdop"]
        self.t["dop"].set(f"{_v(hd, '{:.2f}')} / {_v(st['pdop'], '{:.2f}')}", f"VDOP {_v(st['vdop'], '{:.2f}')}",
                          None if hd is None else "ok" if hd < 2 else "warn" if hd < 5 else "bad")
        self.t["acc"].set(_v(st["h_acc"], _T("±{:.1f} м")), _TF('верт. {0}', _v(st['v_acc'], _T('±{:.1f} м'))) if st["v_acc"] else _T("лише UBX"))
        self.t["time"].set(st["utc"] or "—", st["date"] or "")
        self.t["ttff"].set(_v(st["ttff"], _T("{:.0f} с")), "")
        self.t["src"].set(" + ".join(sorted(st["sources"])) or "—", st["ubx_ver"][:40])
        by = {}
        for s in sats:
            k = by.setdefault(s["const"], [0, 0])
            k[0] += 1
            k[1] += 1 if s["used"] else 0
        self.lbl_const.setText("   ".join(f"<span style='color:{CONST_COLOR.get(c, '#94a3b8')}'>●</span> {c} {u}/{n}"
                                          for c, (n, u) in sorted(by.items())))
        self.sky.set_data(sats, CONST_COLOR)
        self.snr.set_data(sats, CONST_COLOR)
        self.track.set_data(st["track"])

    @staticmethod
    def _compass(c):
        if c is None:
            return ""
        return [_T("Пн"), _T("ПнСх"), _T("Сх"), _T("ПдСх"), _T("Пд"), _T("ПдЗх"), _T("Зх"), _T("ПнЗх")][int((c % 360 + 22.5) // 45) % 8]

    def _copy(self):
        st = self.dec.state if self.dec else {}
        if st.get("lat") is not None:
            copy_text(f"{st['lat']:.7f}, {st['lon']:.7f}")

    def _export(self, fmt):
        tr = list(self.dec.state["track"]) if self.dec else []
        if not tr:
            QMessageBox.information(self, _T("Трек"), _T("Трек порожній — ще не було жодного фіксу."))
            return
        name = time.strftime("track_%Y%m%d_%H%M%S")
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти трек"), f"{name}.{fmt}", f"{fmt.upper()} (*.{fmt})")
        if not path:
            return
        iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
        with open(path, "w", encoding="utf-8") as f:
            if fmt == "gpx":
                f.write('<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="Embedded Dev Toolkit" '
                        'xmlns="http://www.topografix.com/GPX/1/1">\n'
                        f'<trk><name>{name}</name><trkseg>\n')
                for t, la, lo, alt in tr:
                    f.write(f'<trkpt lat="{la:.7f}" lon="{lo:.7f}">' + (f"<ele>{alt:.1f}</ele>" if alt is not None else "")
                            + f"<time>{iso(t)}</time></trkpt>\n")
                f.write("</trkseg></trk>\n</gpx>\n")
            elif fmt == "kml":
                coords = " ".join(f"{lo:.7f},{la:.7f},{alt or 0:.1f}" for _, la, lo, alt in tr)
                f.write(_TF('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>{0}</name><Style id=\'t\'><LineStyle><color>ff00a5ff</color><width>3</width></LineStyle></Style><Placemark><name>{1}</name><styleUrl>#t</styleUrl><LineString><tessellate>1</tessellate><altitudeMode>absolute</altitudeMode><coordinates>{2}</coordinates></LineString></Placemark><Placemark><name>Старт</name><Point><coordinates>{3:.7f},{4:.7f}</coordinates></Point></Placemark><Placemark><name>Фініш</name><Point><coordinates>{5:.7f},{6:.7f}</coordinates></Point></Placemark></Document></kml>\n', name, name, coords, tr[0][2], tr[0][1], tr[-1][2], tr[-1][1]))
            else:
                f.write("time_utc;lat;lon;alt_m\n")
                for t, la, lo, alt in tr:
                    f.write(f"{iso(t)};{la:.7f};{lo:.7f};{'' if alt is None else f'{alt:.1f}'}\n")
        QMessageBox.information(self, _T("Трек"), _TF('Збережено {0} точок:\n{1}', len(tr), path))

    def _map(self):
        st = self.dec.state if self.dec else {}
        if st.get("lat") is not None:
            QDesktopServices.openUrl(QUrl(f"https://www.openstreetmap.org/?mlat={st['lat']:.7f}&mlon={st['lon']:.7f}"
                                          f"#map=17/{st['lat']:.6f}/{st['lon']:.6f}"))


# ================================ RC (CRSF / SBUS / iBUS) ================================
class RcView(_View):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        grid = QGridLayout()
        grid.setSpacing(6)
        self.t = _tiles(grid, [
            ("rate", _T("Частота RC-кадрів"), _T("скільки пакетів каналів за секунду")),
            ("rssi", "RSSI", _T("рівень сигналу на приймачі, dBm (ближче до 0 — краще)")),
            ("lq", "Link Quality", _T("частка успішно прийнятих пакетів, %")),
            ("snr", "SNR", _T("сигнал/шум, дБ")),
            ("power", _T("Потужність TX"), _T("мВт / режим")),
            ("state", _T("Стан"), _T("failsafe / втрачені кадри")),
        ])
        lay.addLayout(grid)
        bar = QHBoxLayout()
        self.cmd_btn = None
        self.bar = bar
        bar.addStretch(1)
        lay.addLayout(bar)
        split = QSplitter(Qt.Orientation.Horizontal)
        left = Card(_T("Стіки та канали"), _T("Mode 2, порядок AETR (як у ELRS/Betaflight за замовчуванням)"))
        self.sticks = Sticks()
        left.body.addWidget(self.sticks)
        self.bars = ChannelBars(16)
        left.body.addWidget(self.bars)
        left.body.addStretch(1)
        split.addWidget(left)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.tele = Card(_T("Телеметрія (від польотника)"), _T("CRSF-телеметрія: батарея, GPS, орієнтація, режим"))
        tg = QGridLayout()
        tg.setSpacing(6)
        self.tt = _tiles(tg, [("bat", _T("Батарея"), ""), ("cur", _T("Струм / спожито"), ""), ("mode", _T("Режим польоту"), ""),
                              ("gps", "GPS", ""), ("alt", _T("Висота / варіо"), ""), ("dev", _T("Пристрої"), "")], cols=3)
        self.tele.body.addLayout(tg)
        self.horizon = Horizon()
        self.tele.body.addWidget(self.horizon, 1)
        rl.addWidget(self.tele, 1)
        split.addWidget(right)
        split.setSizes([560, 440])
        lay.addWidget(split, 1)

    def set_decoder(self, dec):
        if self.cmd_btn:
            self.cmd_btn.setParent(None)
            self.cmd_btn = None
        if hasattr(dec, "commands"):
            self.cmd_btn = self._cmd_button(_T("Команди ") + ("MSP" if dec.key == "msp" else "CRSF"), dec.commands())
            self.bar.insertWidget(0, self.cmd_btn)
        ibus = dec.key in ("ibus", "msp")
        self.bars.set_range(1000, 2000) if ibus else self.bars.set_range(988, 2012)
        self.tele.setVisible(dec.key in ("crsf", "msp"))
        self.tele_title(dec.key)
        for k in ("lq", "snr", "power"):
            self.t[k].setVisible(dec.key == "crsf")
        self.t["rssi"].setVisible(dec.key in ("crsf", "msp"))
        super().set_decoder(dec)

    def tele_title(self, key):
        lbl = self.tele.findChildren(StrongBodyLabel)
        if lbl:
            lbl[0].setText(_T("🛩 Польотник (MSP)") if key == "msp" else _T("📡 Телеметрія (від польотника)"))
        from qfluentwidgets import CaptionLabel
        sub = self.tele.findChildren(CaptionLabel)
        if sub:
            sub[0].setText(_T("відповіді на запити MSP: батарея, GPS, висота, орієнтація, активні режими") if key == "msp"
                           else _T("CRSF-телеметрія: батарея, GPS, орієнтація, режим"))

    def refresh(self):
        if not self.dec:
            return
        st = self.dec.state
        ch = st["channels"]
        ibus = self.dec.key in ("ibus", "msp")
        if self.dec.key == "msp" and st.get("rssi_pct") is not None:
            r = st["rssi_pct"]
            self.t["rssi"].set(f"{r}%", _T("аналоговий / RSSI_ADC"), "ok" if r > 60 else "warn" if r > 30 else "bad")
        self.bars.set_values(ch, len(ch) if ch else (14 if ibus else 16))
        self.sticks.set_values(ch, *((1000, 2000) if ibus else (988, 2012)))
        rate = self.dec.rc_rate()
        stale = not st["ch_ts"] or time.time() - st["ch_ts"] > 1
        self.t["rate"].set(_TF('{0:.0f} Гц', rate) if not stale else "—", age_text(st["ch_ts"]), "bad" if stale and st["ch_ts"] else "ok" if rate else None)
        fs = st.get("failsafe")
        if self.dec.key == "sbus":
            self.t["state"].set("FAILSAFE" if fs else "OK" if st["ch_ts"] else "—",
                                _TF('втрачених кадрів: {0}', st['lost_frames']), "bad" if fs else "ok" if st["ch_ts"] else None)
        else:
            self.t["state"].set(_T("немає сигналу") if stale and st["ch_ts"] else "OK" if st["ch_ts"] else "—",
                                _TF('CRC помилок: {0}', self.dec.bad), "bad" if stale and st["ch_ts"] else "ok" if st["ch_ts"] else None)
        link = st.get("link")
        if link:
            self.t["rssi"].set(f"{link['rssi1']} dBm", _TF('ант.2 {0}  ↓{1}', link['rssi2'], link['d_rssi']),
                               "ok" if link["rssi1"] > -90 else "warn" if link["rssi1"] > -105 else "bad")
            self.t["lq"].set(f"{link['lq']}%", f"↓ {link['d_lq']}%", "ok" if link["lq"] >= 70 else "warn" if link["lq"] >= 40 else "bad")
            self.t["snr"].set(_TF('{0} дБ', link['snr']), _TF('↓ {0} дБ', link['d_snr']), "ok" if link["snr"] >= 3 else "warn")
            self.t["power"].set(_TF('{0} мВт', link['tx_power']), _TF('режим {0}  ант. {1}', link['rf_mode'], link['antenna']))
        if self.dec.key not in ("crsf", "msp"):
            return
        if self.dec.key == "msp" and st.get("armed") is not None:
            self.t["state"].set("ARMED" if st["armed"] else "disarmed", _TF('цикл {0} мкс', st.get('cycle')),
                                "bad" if st["armed"] else "ok")
        b = st.get("battery")
        if b:
            self.tt["bat"].set(_TF('{0:.2f} В', b['voltage']), f"{b['remaining']}%")
            self.tt["cur"].set(_TF('{0:.1f} А', b['current']), _TF('{0} мА·год', b['mah']))
        self.tt["mode"].set(st.get("mode") or "—")
        g = st.get("gps")
        if g:
            self.tt["gps"].set(_TF('{0} супутн.', g['sats']), _TF('{0:.5f}, {1:.5f}  {2:.0f} км/год', g['lat'], g['lon'], g['speed_kmh']))
        if st.get("baro") is not None or st.get("vario") is not None or g:
            alt = st.get("baro") if st.get("baro") is not None else (g["alt"] if g else None)
            self.tt["alt"].set(_v(alt, _T("{:.1f} м")), _v(st.get("vario"), _T("{:+.1f} м/с")))
        if st["devices"]:
            self.tt["dev"].set(len(st["devices"]), "; ".join(f"{d['name']} {d.get('sw', '')}" for d in st["devices"].values())[:60])
        a = st.get("attitude")
        if a:
            self.horizon.set_att(a["roll"], a["pitch"], a["yaw"])


# ================================ MAVLink ================================
class MavlinkView(_View):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        bar.addWidget(StrongBodyLabel(_T("Апарат:")))
        self.veh = ComboBox()
        self.veh.setMinimumWidth(260)
        bar.addWidget(self.veh)
        self.chk_hb = CheckBox(_T("GCS heartbeat (1 Гц)"))
        self.chk_hb.setToolTip(_T("Надсилати HEARTBEAT від імені наземної станції (sysid 255).\nArduPilot по USB без цього "
                               "часто не шле телеметрію, а деякі перевірки (failsafe GCS) його вимагають."))
        bar.addWidget(self.chk_hb)
        b = PushButton(FIF.DOWNLOAD, _T("Запросити потоки"))
        b.setToolTip(_T("REQUEST_DATA_STREAM: усі потоки на 4 Гц (ArduPilot)"))
        b.clicked.connect(lambda: self.dec and self.send.emit(self.dec.request_streams(), "MAVLink: REQUEST_DATA_STREAM"))
        bar.addWidget(b)
        b = PushButton(FIF.DOCUMENT, _T("Параметри"))
        b.setToolTip(_T("PARAM_REQUEST_LIST — польотник надішле всі параметри (див. вкладку «Повідомлення» → PARAM_VALUE)"))
        b.clicked.connect(lambda: self.dec and self.send.emit(self.dec.request_params(), "MAVLink: PARAM_REQUEST_LIST"))
        bar.addWidget(b)
        bar.addStretch(1)
        lay.addLayout(bar)
        grid = QGridLayout()
        grid.setSpacing(6)
        self.t = _tiles(grid, [
            ("type", _T("Апарат"), ""), ("mode", _T("Режим"), ""), ("armed", _T("Стан"), ""),
            ("bat", _T("Батарея"), ""), ("gps", "GPS", ""), ("alt", _T("Висота"), ""),
            ("spd", _T("Швидкість"), ""), ("hdg", _T("Курс / газ"), ""), ("cpu", _T("Система"), ""),
            ("link", _T("Зв'язок"), _T("втрачені пакети за лічильником seq")), ("rc", "RC", _T("RSSI і кількість каналів")),
            ("hb", "Heartbeat", ""),
        ])
        lay.addLayout(grid)
        split = QSplitter(Qt.Orientation.Horizontal)
        c1 = Card(_T("Орієнтація"))
        self.horizon = Horizon()
        c1.body.addWidget(self.horizon, 1)
        split.addWidget(c1)
        c2 = Card(_T("RC-канали / виходи серво"))
        self.rc = ChannelBars(16, 1000, 2000)
        self.rc.names = {}
        c2.body.addWidget(self.rc)
        c2.body.addStretch(1)
        split.addWidget(c2)
        c3 = Card(_T("Повідомлення апарата (STATUSTEXT)"))
        self.texts = QListWidget()
        c3.body.addWidget(self.texts, 1)
        split.addWidget(c3)
        split.setSizes([280, 380, 420])
        self.subtabs = QTabWidget()
        self.subtabs.setDocumentMode(True)
        self.subtabs.addTab(split, theme_icon(FIF.LAYOUT), _T("Огляд"))
        self.subtabs.addTab(self._build_params(), theme_icon(FIF.SETTING), _T("Параметри"))
        lay.addWidget(self.subtabs, 1)
        self._n_texts = 0
        self._n_params = -1
        self._send_queue = []
        from PyQt6.QtCore import QTimer
        self._q_timer = QTimer(self)
        self._q_timer.setInterval(40)
        self._q_timer.timeout.connect(self._send_next)

    # ------------------------------ параметри ------------------------------
    def _build_params(self):
        w = QWidget()
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 6, 0, 0)
        r = QHBoxLayout()
        self.p_search = LineEdit()
        self.p_search.setPlaceholderText(_T("Пошук: BATT_, SERIAL, ARMING…"))
        self.p_search.textChanged.connect(self._fill_params)
        r.addWidget(self.p_search, 1)
        b = PushButton(FIF.DOWNLOAD, _T("Отримати всі"))
        b.clicked.connect(lambda: self.dec and self.send.emit(self.dec.request_params(), "MAVLink: PARAM_REQUEST_LIST"))
        r.addWidget(b)
        b = PushButton(FIF.SAVE, _T("Зберегти .param"))
        b.clicked.connect(self._save_params)
        r.addWidget(b)
        b = PushButton(FIF.FOLDER, _T("Порівняти / записати з файлу…"))
        b.setToolTip(_T("Mission Planner (NAME,VALUE) або QGroundControl (.params) — покаже різницю й запише змінені"))
        b.clicked.connect(self._load_params)
        r.addWidget(b)
        self.p_status = CaptionLabel("")
        set_secondary(self.p_status)
        r.addWidget(self.p_status)
        l.addLayout(r)
        self.ptable = QTableWidget(0, 4)
        self.ptable.setHorizontalHeaderLabels([_T("Параметр"), _T("Значення"), _T("Тип"), "№"])
        self.ptable.verticalHeader().setVisible(False)
        self.ptable.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ptable.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.ptable.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.ptable.horizontalHeader().setStretchLastSection(True)
        self.ptable.setColumnWidth(1, 180)
        self.ptable.cellDoubleClicked.connect(self._edit_param)
        l.addWidget(self.ptable, 1)
        hint = CaptionLabel(_T("Подвійний клік — змінити значення (PARAM_SET). Польотник підтвердить новим PARAM_VALUE; "
                      "у ArduPilot значення одразу зберігається в EEPROM."))
        set_secondary(hint)
        hint.setWordWrap(True)
        l.addWidget(hint)
        return w

    def _fill_params(self, *_):
        if not self.dec:
            return
        st = self.dec.state
        flt = self.p_search.text().strip().upper()
        names = sorted(n for n in st["params"] if not flt or flt in n.upper())
        self.ptable.setRowCount(len(names))
        types = {1: "u8", 2: "i8", 3: "u16", 4: "i16", 5: "u32", 6: "i32", 9: "float", 10: "double"}
        for r, n in enumerate(names):
            meta = st["param_meta"].get(n, {})
            v = st["params"][n]
            txt = f"{v:g}" if isinstance(v, float) else str(v)
            for c, val in enumerate((n, txt, types.get(meta.get("type"), meta.get("type")), meta.get("index"))):
                it = self.ptable.item(r, c)
                if it is None:
                    it = QTableWidgetItem()
                    self.ptable.setItem(r, c, it)
                it.setText("" if val is None else str(val))
                fresh = meta.get("ts") and time.time() - meta["ts"] < 2 and self._n_params > 0
                it.setForeground(QColor(kind_color("warn")) if fresh and c == 1 else self.ptable.palette().text().color())
        got, total = len(st["params"]), st["param_count"]
        self.p_status.setText(_TF('отримано {0}', got) + (f" / {total}" if total else ""))

    def _edit_param(self, row, _col):
        name = self.ptable.item(row, 0).text()
        cur = self.dec.state["params"].get(name, 0)
        v, ok = QInputDialog.getDouble(self, name, _TF('Нове значення {0}:', name), float(cur), -1e12, 1e12, 6)
        if ok and self.dec:
            self.send.emit(self.dec.set_param(name, v), f"MAVLink: PARAM_SET {name}={v:g}")

    def _save_params(self):
        if not self.dec or not self.dec.state["params"]:
            QMessageBox.information(self, _T("Параметри"), _T("Спершу отримайте параметри («Отримати всі»)."))
            return
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти параметри"), time.strftime("params_%Y%m%d_%H%M.param"),
                                              _T("Mission Planner (*.param);;Усі файли (*)"))
        if not path:
            return
        with open(path, "w", encoding="utf-8") as f:
            for n in sorted(self.dec.state["params"]):
                f.write(f"{n},{self.dec.state['params'][n]:g}\n")
        QMessageBox.information(self, _T("Параметри"), _TF('Збережено {0} параметрів.', len(self.dec.state['params'])))

    def _load_params(self):
        if not self.dec:
            return
        path, _ = QFileDialog.getOpenFileName(self, _T("Файл параметрів"), "", _T("Параметри (*.param *.params *.parm *.txt);;Усі (*)"))
        if not path:
            return
        want = {}
        with open(path, encoding="utf-8", errors="replace") as f:
            for ln in f:
                ln = ln.split("#")[0].strip()
                if not ln:
                    continue
                parts = re.split(r"[,\t ]+", ln)
                try:
                    if len(parts) >= 4 and parts[0].isdigit() and parts[1].isdigit():   # QGC: sys comp name value type
                        want[parts[2]] = float(parts[3])
                    elif len(parts) >= 2:
                        want[parts[0]] = float(parts[1])
                except ValueError:
                    continue
        cur = self.dec.state["params"]
        if not cur:
            QMessageBox.information(self, _T("Параметри"), _T("Спершу отримайте поточні параметри з польотника, щоб порівняти."))
            return
        diff = [(n, cur[n], v) for n, v in sorted(want.items()) if n in cur and abs(cur[n] - v) > 1e-6 * max(1, abs(v))]
        missing = [n for n in want if n not in cur]
        if not diff:
            QMessageBox.information(self, _T("Параметри"), _TF('Відмінностей немає ({0} у файлі).', len(want))
                                    + (_TF('\nНевідомі польотнику: {0}', len(missing)) if missing else ""))
            return
        txt = "\n".join(f"{n}: {a:g} → {b:g}" for n, a, b in diff[:60]) + ("\n…" if len(diff) > 60 else "")
        if QMessageBox.question(self, _T("Записати параметри?"), _TF('Відрізняються {0} параметр(ів):\n\n{1}', len(diff), txt)
                                + (_TF('\n\nВідсутні в польотнику (пропущено): {0}', len(missing)) if missing else "")
                                + _T("\n\nЗаписати значення з файлу?")) != QMessageBox.StandardButton.Yes:
            return
        self._send_queue += [(self.dec.set_param(n, b), f"PARAM_SET {n}={b:g}") for n, _a, b in diff]
        self._q_timer.start()

    def _send_next(self):
        if not self._send_queue:
            self._q_timer.stop()
            return
        data, label = self._send_queue.pop(0)
        self.send.emit(data, "MAVLink: " + label)

    def refresh(self):
        if not self.dec:
            return
        st = self.dec.state
        vehicles = st["vehicles"]
        keys = sorted(vehicles, key=lambda k: (k[1] != 1, k))
        labels = []
        for k in keys:
            v = vehicles[k]
            nm = enum_name("MAV_TYPE", v.get("type")) if v.get("type") is not None else "?"
            labels.append(f"{k[0]}:{k[1]}  {nm}  (MAVLink v{v['ver']})")
        cur = self.veh.currentText()
        if [self.veh.itemText(i) for i in range(self.veh.count())] != labels:
            self.veh.blockSignals(True)
            self.veh.clear()
            self.veh.addItems(labels)
            i = labels.index(cur) if cur in labels else 0
            self.veh.setCurrentIndex(i)
            self.veh.blockSignals(False)
        idx = self.veh.currentIndex()
        if self.subtabs.currentIndex() == 1 and (len(st["params"]) != self._n_params or (
                st.get("param_ts") and time.time() - st["param_ts"] < 2.5)):
            self._n_params = len(st["params"])
            self._fill_params()
        # тексти
        texts = list(st["texts"])
        if len(texts) != self._n_texts:
            for ts, src, sev, txt in texts[self._n_texts:] if len(texts) > self._n_texts else texts:
                it = QListWidgetItem(f"{timefmt.hms(ts)}  [{src}]  "
                                     f"{enum_name('MAV_SEVERITY', sev) or sev}: {txt}")
                col = kind_color(SEVERITY_KIND.get(sev, "info"))
                if col:
                    it.setForeground(QColor(col))
                self.texts.addItem(it)
            while self.texts.count() > 300:
                self.texts.takeItem(0)
            self.texts.scrollToBottom()
            self._n_texts = len(texts)
        if idx < 0 or idx >= len(keys):
            return
        v = vehicles[keys[idx]]
        m = v["msgs"]
        self.t["type"].set(enum_name("MAV_TYPE", v.get("type")) or "—", enum_name("MAV_AUTOPILOT", v.get("autopilot")) or "")
        self.t["mode"].set(v.get("mode") or "—", "")
        armed = v.get("armed")
        self.t["armed"].set("ARMED" if armed else "disarmed" if armed is not None else "—", str(v.get("status") or ""),
                            "bad" if armed else "ok" if armed is not None else None)
        ss, bs = m.get("SYS_STATUS"), m.get("BATTERY_STATUS")
        if ss:
            rem = ss["battery_remaining"]
            self.t["bat"].set(_TF('{0:.2f} В', ss['voltage_battery'] / 1000),
                              _TF('{0:.1f} А · {1}%', ss['current_battery'] / 100, rem) if rem >= 0 else _TF('{0:.1f} А', ss['current_battery'] / 100),
                              None if rem < 0 else "ok" if rem > 30 else "warn" if rem > 15 else "bad")
            self.t["cpu"].set(f"CPU {ss['load'] / 10:.0f}%", _TF("помилок зв'язку {0:.1f}%", ss['drop_rate_comm'] / 100))
        elif bs:
            self.t["bat"].set(_TF('{0:.2f} В', sum(x for x in bs['voltages'] if x != 65535) / 1000), f"{bs['battery_remaining']}%")
        g = m.get("GPS_RAW_INT")
        if g:
            fix = g["fix_type"]
            self.t["gps"].set(enum_name("GPS_FIX_TYPE", fix) or fix, _TF('{0} супутн.  HDOP {1:.1f}', g['satellites_visible'], g['eph'] / 100),
                              "ok" if fix >= 3 else "warn" if fix == 2 else "bad")
        gp, hud = m.get("GLOBAL_POSITION_INT"), m.get("VFR_HUD")
        if gp:
            self.t["alt"].set(_TF('{0:.1f} м', gp['relative_alt'] / 1000), _TF('MSL {0:.1f} м', gp['alt'] / 1000))
        elif hud:
            self.t["alt"].set(_TF('{0:.1f} м', hud['alt']), "")
        if hud:
            self.t["spd"].set(_TF('{0:.1f} м/с', hud['groundspeed']), _TF('повітр. {0:.1f}  верт. {1:+.1f}', hud['airspeed'], hud['climb']))
            self.t["hdg"].set(f"{hud['heading']}°", _TF('газ {0}%', hud['throttle']))
        self.t["link"].set(_TF('втрачено {0}', st['lost']), _TF('помилок CRC {0}', self.dec.bad), "ok" if not st["lost"] else "warn")
        rc = m.get("RC_CHANNELS") or m.get("RC_CHANNELS_RAW")
        if rc:
            n = rc.get("chancount") or 8
            ch = [rc.get(f"chan{i}_raw") for i in range(1, 19)][:max(1, min(18, n))]
            self.rc.set_values(ch, len(ch))
            self.t["rc"].set(f"RSSI {rc.get('rssi')}", _TF('каналів: {0}', n))
        else:
            so = m.get("SERVO_OUTPUT_RAW")
            if so:
                ch = [so.get(f"servo{i}_raw") for i in range(1, 17)]
                self.rc.set_values(ch, 16)
        self.t["hb"].set(age_text(v.get("hb_ts")), _TF('повідомлень: {0} типів', len(m)),
                         "ok" if v.get("hb_ts") and time.time() - v["hb_ts"] < 3 else "bad")
        a = m.get("ATTITUDE")
        if a:
            self.horizon.set_att(math.degrees(a["roll"]), math.degrees(a["pitch"]), math.degrees(a["yaw"]))


# ================================ Modbus ================================
class ModbusView(_View):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        grid = QGridLayout()
        grid.setSpacing(6)
        self.t = _tiles(grid, [("slaves", _T("Пристрої на шині"), ""), ("tx", _T("Транзакцій"), ""), ("exc", _T("Винятків"), ""),
                               ("crc", _T("Помилки CRC"), ""), ("regs", _T("Регістрів відомо"), ""), ("rate", _T("Кадрів/с"), "")])
        lay.addLayout(grid)
        split = QSplitter(Qt.Orientation.Horizontal)
        c1 = Card(_T("Транзакції"))
        self.tx = QTableWidget(0, 6)
        self.tx.setHorizontalHeaderLabels([_T("Час"), "Slave", _T("Функція"), _T("Адреса"), _T("К-сть"), _T("Дані / результат")])
        self._table(self.tx)
        c1.body.addWidget(self.tx, 1)
        split.addWidget(c1)
        c2 = Card(_T("Карта регістрів"), _T("останні значення, зібрані з відповідей і записів; жовтим — щойно змінені"))
        self.regs = QTableWidget(0, 7)
        self.regs.setHorizontalHeaderLabels(["Slave", _T("Тип"), _T("Адреса"), _T("Значення"), "HEX", "int16", _T("Змін")])
        self._table(self.regs)
        c2.body.addWidget(self.regs, 1)
        split.addWidget(c2)
        lay.addWidget(split, 1)
        self._n_tx = 0

    @staticmethod
    def _table(t):
        t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        t.verticalHeader().setVisible(False)
        t.horizontalHeader().setStretchLastSection(True)
        t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)

    def set_decoder(self, dec):
        self._n_tx = 0
        self.tx.setRowCount(0)
        super().set_decoder(dec)

    def refresh(self):
        if not self.dec:
            return
        st = self.dec.state
        self.t["slaves"].set(len(st["slaves"]), ", ".join(str(s) for s in sorted(st["slaves"]))[:40])
        self.t["tx"].set(len(st["transactions"]))
        self.t["exc"].set(st["exceptions"], "", "warn" if st["exceptions"] else None)
        self.t["crc"].set(self.dec.bad, _TF('пропущено байт: {0}', self.dec.skipped), "warn" if self.dec.bad else None)
        self.t["regs"].set(len(st["regs"]))
        self.t["rate"].set(f"{self.dec.rate():.1f}")
        txs = list(st["transactions"])
        if len(txs) < self._n_tx:
            self._n_tx = 0
            self.tx.setRowCount(0)
        new = txs[self._n_tx:]
        at_bottom = self.tx.verticalScrollBar().value() >= self.tx.verticalScrollBar().maximum() - 2
        for ts, slave, func, addr, cnt, data in new:
            r = self.tx.rowCount()
            self.tx.insertRow(r)
            for c, val in enumerate((timefmt.smart(ts),
                                     slave, func, addr, cnt, data)):
                it = QTableWidgetItem(str(val))
                if str(data).startswith("❌"):
                    it.setForeground(QColor(kind_color("err")))
                self.tx.setItem(r, c, it)
        while self.tx.rowCount() > 2000:
            self.tx.removeRow(0)
        self._n_tx = len(txs)
        if new and at_bottom:
            self.tx.scrollToBottom()
        regs = sorted(st["regs"].items())
        self.regs.setRowCount(len(regs))
        now = time.time()
        for r, ((slave, space, addr), info) in enumerate(regs):
            v = info["value"]
            vals = [slave, {"hr": "Holding", "ir": "Input", "coil": "Coil", "di": "Discrete"}[space], addr, v,
                    f"0x{v:04X}" if space in ("hr", "ir") else "", (v - 65536 if v > 32767 else v) if space in ("hr", "ir") else "",
                    info["changes"]]
            for c, val in enumerate(vals):
                it = self.regs.item(r, c)
                if it is None:
                    it = QTableWidgetItem()
                    self.regs.setItem(r, c, it)
                it.setText(str(val))
                fresh = info["prev"] is not None and info["prev"] != v and now - info["ts"] < 2
                it.setForeground(QColor(kind_color("warn")) if fresh else self.regs.palette().text().color())


# ================================ Універсальна (SmartPort, власні протоколи) ================================
class GenericView(_View):
    """Плитки для перших значень + таблиця всіх полів: значення, мін/макс, к-сть оновлень, давність."""

    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.grid = QGridLayout()
        self.grid.setSpacing(6)
        lay.addLayout(self.grid)
        self.tiles = {}
        bar = QHBoxLayout()
        self.lbl = CaptionLabel("")
        set_secondary(self.lbl)
        bar.addWidget(self.lbl, 1)
        self.cmd_row = QHBoxLayout()
        self.cmd_row.setSpacing(6)
        bar.addLayout(self.cmd_row)
        b = PushButton(FIF.PIN, _T("Плитки…"))
        b.setToolTip(_T("Обрати, які значення показувати великими плитками вгорі"))
        b.clicked.connect(self._choose_tiles)
        bar.addWidget(b)
        b = PushButton(FIF.CANCEL, _T("Мін/макс"))
        b.clicked.connect(self._reset_minmax)
        bar.addWidget(b)
        lay.addLayout(bar)
        card = Card(_T("Усі значення"), _T("щоб бачити поле на вкладці «Графік» — поставте галочку біля нього у «Повідомлення»"))
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels([_T("Поле"), _T("Значення"), _T("Од."), _T("Мін"), _T("Макс"), _T("Оновлень"), _T("Давність")])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in range(2, 7):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        card.body.addWidget(self.table, 1)
        lay.addWidget(card, 1)
        self.pinned = None

    def set_decoder(self, dec):
        for t in self.tiles.values():
            t.setParent(None)
        self.tiles.clear()
        self.pinned = None
        self.table.setRowCount(0)
        while self.cmd_row.count():
            it = self.cmd_row.takeAt(0)
            w = it.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        for title, data in getattr(dec, "commands", None) or []:
            b = PushButton(title)
            b.setToolTip(_T("Надіслати в порт: ") + ("" if callable(data) else data.hex(" ").upper()[:120]))
            b.clicked.connect(lambda _=False, d=data, t=title: self.send.emit(d() if callable(d) else d, t))
            self.cmd_row.addWidget(b)
        super().set_decoder(dec)

    def _keys(self):
        return list((self.dec.state.get("values") or {}).keys()) if self.dec else []

    @staticmethod
    def _default_tiles(vals):
        """Спершу числові поля (їх цікаво бачити великими), потім короткі текстові."""
        num = [k for k, d in vals.items() if isinstance(d["v"], (int, float)) and not isinstance(d["v"], bool)]
        txt = [k for k, d in vals.items() if k not in num and len(str(d["v"])) <= 24]
        return (num + txt)[:6]

    def _choose_tiles(self):
        keys = self._keys()
        if not keys:
            return
        vals = self.dec.state.get("values") or {}
        cur = ", ".join(self.pinned if self.pinned is not None else self._default_tiles(vals))
        txt, ok = QInputDialog.getText(self, _T("Плитки"), _T("Поля через кому (доступні: ") + ", ".join(keys[:40]) + "):", text=cur)
        if ok:
            self.pinned = [k.strip() for k in txt.split(",") if k.strip() in keys][:12]
            for t in self.tiles.values():
                t.setParent(None)
            self.tiles.clear()

    def _reset_minmax(self):
        for d in (self.dec.state.get("values") or {}).values() if self.dec else []:
            d["min"] = d["max"] = d["v"] if isinstance(d["v"], (int, float)) else None

    def refresh(self):
        if not self.dec:
            return
        vals = self.dec.state.get("values") or {}
        keys = list(vals.keys())
        pinned = self.pinned if self.pinned is not None else self._default_tiles(vals)
        if list(self.tiles) != pinned:
            from .widgets import Tile
            for t in self.tiles.values():
                t.setParent(None)
            self.tiles.clear()
            for i, k in enumerate(pinned):
                t = Tile(k)
                self.grid.addWidget(t, i // 6, i % 6)
                self.tiles[k] = t
        now = time.time()
        for k, t in self.tiles.items():
            d = vals.get(k)
            if d:
                t.set(self._fmt(d, d["v"]) + (f" {d['unit']}" if d.get("unit") else ""), age_text(d["ts"]),
                      "bad" if now - (d["ts"] or 0) > 5 else None)
        self.table.setRowCount(len(keys))
        for r, k in enumerate(keys):
            d = vals[k]
            row = [k, self._fmt(d, d["v"]), d.get("unit", ""), self._fmt(d, d["min"]), self._fmt(d, d["max"]), d["n"],
                   age_text(d["ts"])]
            for c, v in enumerate(row):
                it = self.table.item(r, c)
                if it is None:
                    it = QTableWidgetItem()
                    self.table.setItem(r, c, it)
                it.setText(str(v))
        extra = ""
        if self.dec.key == "sport":
            ph = self.dec.state.get("phys", {})
            extra = _T("  ·  датчики: ") + ", ".join(f"ID{k}: {v['answers']}/{v['polls']}" for k, v in sorted(ph.items()) if v["answers"])
        self.lbl.setText(_TF('Полів: {0} · кадрів {1} · помилок CRC {2} · пропущено байт {3}{4}', len(keys), self.dec.ok, self.dec.bad, self.dec.skipped, extra))

    @staticmethod
    def _fmt(d, v):
        if v is None:
            return "—"
        if isinstance(v, float):
            try:
                return d.get("fmt", "{:g}").format(v) if d.get("fmt") != "{:g}" else f"{v:.6g}"
            except (ValueError, TypeError):
                return f"{v:.6g}"
        return str(v)


# ================================ CAN (SLCAN) ================================
class CanView(_View):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        grid = QGridLayout()
        grid.setSpacing(6)
        self.t = _tiles(grid, [("ids", _T("Унікальних ID"), ""), ("fps", _T("Кадрів/с"), ""),
                               ("load", _T("Завантаження шини"), _T("оцінка за довжиною кадрів відносно обраної швидкості")),
                               ("err", _T("Помилки"), _T("BELL-відповіді адаптера / прапорці статусу")),
                               ("ver", _T("Адаптер"), ""), ("total", _T("Усього кадрів"), "")])
        lay.addLayout(grid)
        bar = QHBoxLayout()
        from .can import BITRATES, SlcanDecoder
        bar.addWidget(self._cmd_button(_T("Команди SLCAN"), SlcanDecoder.commands()))
        bar.addWidget(QLabel(_T("Шина:")))
        self.rate = ComboBox()
        for n, s in BITRATES:
            self.rate.addItem(n, userData=int(n.split()[0]) * (1000000 if n.split()[1][:1] in ("М", "M") else 1000))
        self.rate.setCurrentIndex(6)
        bar.addWidget(self.rate)
        bar.addSpacing(16)
        bar.addWidget(QLabel(_T("Надіслати: ID")))
        self.tx_id = LineEdit()
        self.tx_id.setPlaceholderText(_T("123 або 18FF50E5"))
        self.tx_id.setFixedWidth(130)
        bar.addWidget(self.tx_id)
        self.tx_data = LineEdit()
        self.tx_data.setPlaceholderText(_T("дані HEX: 01 02 03 (до 8 байт)"))
        bar.addWidget(self.tx_data, 1)
        b = PushButton(FIF.SEND, _T("Кадр"))
        b.clicked.connect(self._send_frame)
        bar.addWidget(b)
        lay.addLayout(bar)
        split = QSplitter(Qt.Orientation.Vertical)
        c1 = Card(_T("Кадри за ID"), _T("оновлюється на місці; жовтим — байти, що щойно змінились (зручно шукати сигнали)"))
        self.ids = QTableWidget(0, 7)
        self.ids.setHorizontalHeaderLabels(["ID", "DLC", _T("Дані"), "ASCII", _T("К-сть"), _T("Гц"), _T("Період")])
        self.ids.verticalHeader().setVisible(False)
        self.ids.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ids.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        from core.ui import mono_font
        self.ids.setFont(mono_font(10))
        c1.body.addWidget(self.ids, 1)
        split.addWidget(c1)
        c2 = Card(_T("Потік кадрів"))
        self.log = QListWidget()
        self.log.setFont(mono_font(9))
        c2.body.addWidget(self.log, 1)
        split.addWidget(c2)
        split.setSizes([500, 260])
        lay.addWidget(split, 1)
        self._n = 0

    def set_decoder(self, dec):
        self.ids.setRowCount(0)
        self.log.clear()
        self._n = 0
        super().set_decoder(dec)

    def _send_frame(self):
        if not self.dec:
            return
        try:
            cid = int(self.tx_id.text().strip(), 16)
            data = bytes.fromhex(self.tx_data.text().replace(",", " ").strip() or "")
        except ValueError:
            QMessageBox.warning(self, "CAN", _T("ID — шістнадцяткове число, дані — HEX-байти."))
            return
        if len(data) > 8:
            QMessageBox.warning(self, "CAN", _T("Класичний CAN: не більше 8 байт."))
            return
        self.send.emit(self.dec.frame_cmd(cid, data), f"CAN {cid:X} [{len(data)}] {data.hex(' ').upper()}")

    def refresh(self):
        if not self.dec:
            return
        st = self.dec.state
        ids = sorted(st["ids"].values(), key=lambda d: (d["ext"], d["id"]))
        now = time.time()
        fps = sum(self.dec.id_rate(d) for d in ids)
        bus = self.rate.currentData() or 500000
        load = self.dec.bus_bits_per_s() / bus * 100
        self.t["ids"].set(len(ids), f"ext: {sum(1 for d in ids if d['ext'])}")
        self.t["fps"].set(f"{fps:.0f}")
        self.t["load"].set(f"{load:.1f}%", self.rate.currentText(), "ok" if load < 50 else "warn" if load < 80 else "bad")
        flags = st.get("status")
        self.t["err"].set(st["errors"], ", ".join(flags) if flags else "", "warn" if st["errors"] or flags else None)
        self.t["ver"].set(st.get("version") or "—")
        self.t["total"].set(sum(d["count"] for d in ids))
        self.ids.setRowCount(len(ids))
        warn = QColor(kind_color("warn"))
        for r, d in enumerate(ids):
            rate = self.dec.id_rate(d)
            hx = " ".join(f"{b:02X}" for b in d["data"]) if not d["remote"] else "REMOTE"
            asc = "".join(chr(b) if 32 <= b < 127 else "·" for b in d["data"])
            vals = [f"{d['id']:08X}" if d["ext"] else f"{d['id']:03X}", d["dlc"], hx, asc, d["count"],
                    f"{rate:.1f}", _TF('{0:.0f} мс', 1000 / rate) if rate > 0 else age_text(d.get("last"))]
            for c, v in enumerate(vals):
                it = self.ids.item(r, c)
                if it is None:
                    it = QTableWidgetItem()
                    self.ids.setItem(r, c, it)
                it.setText(str(v))
            changed = any(now - t < 1.0 for t in d["changed"] if t)
            self.ids.item(r, 2).setForeground(warn if changed else self.ids.palette().text().color())
        frames = list(st["frames"])
        new = frames[self._n:] if self._n <= len(frames) else frames[-200:]
        if len(frames) == st["frames"].maxlen:
            new = new[-200:]
        for ts, idt, dlc, data, rem in new[-300:]:
            self.log.addItem(f"{timefmt.smart(ts)}  {idt:>8}  [{dlc}]  "
                             + ("REMOTE" if rem else data.hex(" ").upper()))
        while self.log.count() > 1000:
            self.log.takeItem(0)
        if new:
            self.log.scrollToBottom()
        self._n = len(frames)
