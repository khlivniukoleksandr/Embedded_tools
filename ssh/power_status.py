"""Розшифрування `vcgencmd get_throttled` (Raspberry Pi): живлення, тротлінг, перегрів."""

# біти "зараз"
from core.i18n import _T
NOW = {
    0: (_T("Недостатня напруга"), _T("Блок живлення/кабель не тягне навантаження (напруга < 4.63 В). Найчастіша причина збоїв і зависань.")),
    1: (_T("Обмежена частота ARM"), _T("Процесор працює на зниженій частоті.")),
    2: (_T("Тротлінг"), _T("Частота знижується через напругу або температуру.")),
    3: (_T("М'яке обмеження температури"), _T("Плата наближається до перегріву (≈60 °C+).")),
}
# біти "траплялось з моменту завантаження"
HIST = {
    16: _T("Недостатня напруга траплялась"),
    17: _T("Частоту ARM обмежували"),
    18: _T("Тротлінг траплявся"),
    19: _T("М'яке обмеження температури траплялось"),
}


def parse_hex(text):
    try:
        return int(str(text).strip(), 16)
    except Exception:
        return None


def decode(v):
    if v is None:
        return None
    return {
        "now": [(b, *NOW[b]) for b in NOW if v & (1 << b)],
        "hist": [(b, HIST[b]) for b in HIST if v & (1 << b)],
        "undervolt": bool(v & 1),
        "throttled": bool(v & 0b1110),
        "undervolt_hist": bool(v & (1 << 16)),
    }


def short(v):
    """Короткий статус для таблиці: (текст, стан ok | warn | err | None)."""
    if v is None:
        return "—", None
    if v & 1:
        return _T("⚡ Недостатня напруга"), "err"
    if v & 0b1110:
        return _T("🔥 Тротлінг"), "warn"
    if v & 0xF0000:
        return _T("⚠ Були просідання"), "warn"
    return _T("✔ ОК"), "ok"
