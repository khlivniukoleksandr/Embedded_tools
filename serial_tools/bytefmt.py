"""Копіювання наборів байтів у різних форматах і спільне контекстне меню «копіювати / надіслати знову»."""
import base64

from core.i18n import _T, _TF

# ключ → назва; функція отримує список кадрів (bytes) і повертає текст
FORMATS = [
    ("hex", "HEX  AA 55 01"),
    ("hex0", "HEX  AA5501"),
    ("hex0x", "0xAA, 0x55, 0x01"),
    ("c", "C  uint8_t data[] = {…}"),
    ("py", "Python  b'\\xaa\\x55\\x01'"),
    ("b64", "Base64"),
    ("esc", _T("Текст з \\xNN (для поля відправки)")),
    ("dec", _T("Десяткові  170 85 1")),
    ("bin", _T("Двійкові  10101010 …")),
]


def _c_array(frames):
    out = []
    for i, f in enumerate(frames):
        name = "data" if len(frames) == 1 else f"data{i}"
        rows = [", ".join(f"0x{b:02X}" for b in f[k:k + 12]) for k in range(0, len(f), 12)]
        body = ",\n    ".join(rows)
        out.append(f"const uint8_t {name}[{len(f)}] = {{\n    {body}\n}};")
    return "\n".join(out)


def escape_text(data):
    """Байти → рядок для поля «Текст» (\\n, \\r, \\t, \\xNN), який escape_text_to_bytes перетворить назад."""
    out = []
    for b in data:
        if b == 0x5C:
            out.append("\\\\")
        elif b == 0x0A:
            out.append("\\n")
        elif b == 0x0D:
            out.append("\\r")
        elif b == 0x09:
            out.append("\\t")
        elif 32 <= b < 127:
            out.append(chr(b))
        else:
            out.append(f"\\x{b:02X}")
    return "".join(out)


def fmt(frames, key):
    if isinstance(frames, (bytes, bytearray)):
        frames = [bytes(frames)]
    if key == "hex":
        return "\n".join(f.hex(" ").upper() for f in frames)
    if key == "hex0":
        return "\n".join(f.hex().upper() for f in frames)
    if key == "hex0x":
        return "\n".join(", ".join(f"0x{b:02X}" for b in f) for f in frames)
    if key == "c":
        return _c_array(frames)
    if key == "py":
        return "\n".join(repr(bytes(f)) for f in frames)
    if key == "b64":
        return "\n".join(base64.b64encode(f).decode() for f in frames)
    if key == "esc":
        return "\n".join(escape_text(f) for f in frames)
    if key == "dec":
        return "\n".join(" ".join(str(b) for b in f) for f in frames)
    if key == "bin":
        return "\n".join(" ".join(f"{b:08b}" for b in f) for f in frames)
    raise KeyError(key)


def fill_menu(menu, frames, send=None, to_input=None):
    """Додати в QMenu пункти: копіювати в кожному форматі; надіслати знову; вставити в поле відправки.
    frames — список bytes або функція, що його повертає."""
    from core.ui import copy_text
    get = frames if callable(frames) else (lambda: frames)
    n = len(get())
    total = sum(len(f) for f in get())
    hdr = menu.addAction(_TF("{0} кадр(ів), {1} байт", n, total) if n != 1 else _TF("{0} байт", total))
    hdr.setEnabled(False)
    menu.addAction(_T("📋 Копіювати HEX"), lambda: copy_text(fmt(get(), "hex")))
    sub = menu.addMenu(_T("📋 Копіювати як…"))
    for k, title in FORMATS:
        sub.addAction(title, lambda k=k: copy_text(fmt(get(), k)))
    if send is not None:
        menu.addSeparator()
        menu.addAction(_T("📤 Надіслати знову в порт"), lambda: [send(f) for f in get()])
    if to_input is not None:
        menu.addAction(_T("✎ У поле відправки (HEX)"), lambda: to_input(b"".join(get())))
    return menu
