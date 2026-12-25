"""Калькулятори поруч зі статтею: ті самі розрахунки, що й у «Інструменти › Калькулятори», компактними картками.
Стаття підключає їх рядком `:::calc <ключ>` (ключі — CALCS[i]["key"])."""
import html

from core.i18n import _T, _TF
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QFormLayout, QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget
from qfluentwidgets import ComboBox, LineEdit, StrongBodyLabel

from core.app_settings import settings
from core.theme import RADIUS, SPACE, color
from core.ui import copy_text, kind_color, theme_changed

_CALCS = None
CALC_W_MIN, CALC_W_MAX = 280, 340   # колонка калькуляторів поруч зі статтею, px


def calcs():
    global _CALCS
    if _CALCS is None:
        from serial_tools.devtools.calcs import CALCS
        _CALCS = {c["key"]: c for c in CALCS}
    return _CALCS


def calc_name(key):
    c = calcs().get(key)
    return c["name"] if c else key


def compute(key, values):
    """→ ([(назва, значення, рівень)], примітка). Помилки вводу — рядок «Помилка», а не виняток."""
    c = calcs()[key]
    try:
        rows, note = c["fn"](values)
    except (TypeError, ValueError, ZeroDivisionError, OverflowError, AttributeError) as e:
        return [(_T("Помилка"), _TF('перевірте значення ({0})', type(e).__name__), "err")], ""
    return [(r[0], str(r[1]), r[2] if len(r) > 2 else "") for r in rows], note or ""


class CalcCard(QFrame):
    def __init__(self, key, parent=None):
        super().__init__(parent)
        self.key = key
        self.c = calcs()[key]
        self.setObjectName("calccard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(SPACE["md"], SPACE["md"], SPACE["md"], SPACE["md"])
        lay.setSpacing(SPACE["sm"])
        t = StrongBodyLabel(self.c["name"])
        t.setWordWrap(True)
        lay.addWidget(t)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(SPACE["xs"])
        # вузька колонка: підпис над полем, а не поруч (інакше довгі підписи обрізають поле)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        self.widgets = {}
        for inp in self.c["inputs"]:
            k, label, default, unit = inp[:4]
            if len(inp) > 4:
                w = ComboBox()
                for val, text in inp[4]:
                    w.addItem(text, userData=val)
                w.setCurrentIndex(next((i for i, (val, _x) in enumerate(inp[4]) if val == default), 0))
                w.currentIndexChanged.connect(self.recalc)
            else:
                w = LineEdit()
                w.setText(default)
                w.setClearButtonEnabled(False)
                w.textChanged.connect(self.recalc)
            w.setMinimumWidth(110)
            self.widgets[k] = w
            form.addRow(label + (f", {unit}" if unit else ""), w)
        lay.addLayout(form)
        self.out = QLabel("")
        self.out.setWordWrap(True)
        self.out.setTextFormat(Qt.TextFormat.RichText)
        self.out.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.out)
        self._restyle()
        # метод, а не lambda: PyQt від'єднає його разом з карткою
        settings.changed.connect(self._restyle)

    def _restyle(self):
        if not theme_changed(self):
            return
        self.setStyleSheet(f"QFrame#calccard {{ background: {color('surface_alt')}; border: 1px solid {color('border')};"
                           f" border-radius: {RADIUS['lg']}px; }}")
        self.recalc()

    def values(self):
        return {k: (w.currentData() if isinstance(w, ComboBox) else w.text()) for k, w in self.widgets.items()}

    def recalc(self, *_):
        rows, note = compute(self.key, self.values())
        muted = color("text_secondary")
        lines = []
        for name, val, lvl in rows:
            if lvl.startswith("colors:"):
                val = "".join(f'<span style="background:{c}; color:{c};">&nbsp;&nbsp;&nbsp;</span>&nbsp;'
                              for c in lvl[7:].split(","))
                lvl = ""
            else:
                val = html.escape(val)
            col = kind_color(lvl) if lvl else None
            val = f'<span style="color:{col}">{val}</span>' if col else val
            lines.append(f'<span style="color:{muted}">{html.escape(name)}:</span> <b>{val}</b>')
        if note:
            lines.append(f'<span style="color:{muted}"><i>{html.escape(note)}</i></span>')
        self.out.setText("<br>".join(lines))
        self.text = "\n".join(f"{n}: {v}" for n, v, _l in rows)

    def mouseDoubleClickEvent(self, e):
        copy_text(self.text)


class CalcPanel(QScrollArea):
    """Стовпчик карток калькуляторів для поточної статті."""
    closed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumWidth(CALC_W_MIN)
        self.setMaximumWidth(CALC_W_MAX)
        self._body = QWidget()
        self._lay = QVBoxLayout(self._body)
        self._lay.setContentsMargins(SPACE["sm"], SPACE["md"], SPACE["md"], SPACE["md"])
        self._lay.setSpacing(10)
        self.setWidget(self._body)
        self.cards = {}
        self.keys = []

    def set_calcs(self, keys):
        keys = [k for k in dict.fromkeys(keys) if k in calcs()]
        if keys == self.keys:
            return
        self.keys = keys
        while self._lay.count():
            w = self._lay.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.cards = {}
        if keys:
            head = StrongBodyLabel(_T("Калькулятори до статті"))
            self._lay.addWidget(head)
        for k in keys:
            self.cards[k] = CalcCard(k)
            self._lay.addWidget(self.cards[k])
        self._lay.addStretch()
        self.setVisible(bool(keys))

    def focus_calc(self, key):
        card = self.cards.get(key)
        if card:
            self.ensureWidgetVisible(card)
            first = next(iter(card.widgets.values()), None)
            if first:
                first.setFocus()
