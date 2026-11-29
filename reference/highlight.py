"""Проста підсвітка коду (bash, python, C) для редакторів і блоків коду в статтях."""
import re

from PyQt6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat

from core.ui import is_dark

KEYWORDS = {
    "bash": r"\b(if|then|else|elif|fi|for|while|do|done|case|esac|in|function|return|export|local|sudo|echo|cd|"
            r"exit|source)\b",
    "python": r"\b(def|class|import|from|as|return|if|elif|else|for|while|in|not|and|or|with|try|except|finally|"
              r"raise|lambda|yield|None|True|False|pass|break|continue|global|async|await)\b",
    "c": r"\b(if|else|for|while|do|switch|case|default|break|continue|return|static|const|volatile|inline|struct|"
         r"typedef|enum|union|void|int|char|bool|float|double|unsigned|signed|long|short|sizeof|extern|"
         r"u?int(8|16|32|64)_t|size_t|true|false|NULL)\b",
}
COMMENT = {"bash": r"(?<![\w$])#(?!!).*$", "python": r"#.*$", "c": r"//.*$"}
LANG_ALIASES = {"sh": "bash", "shell": "bash", "console": "bash", "": "bash", "py": "python", "cpp": "c", "h": "c",
                "c++": "c", "ino": "c", "dts": "c", "gdb": "bash", "text": "bash"}


def norm_lang(lang):
    lang = (lang or "").lower().strip()
    return LANG_ALIASES.get(lang, lang if lang in KEYWORDS else "bash")


def _fmt(color, bold=False, italic=False):
    f = QTextCharFormat()
    f.setForeground(QColor(color))
    if bold:
        f.setFontWeight(QFont.Weight.Bold)
    f.setFontItalic(italic)
    return f


COLORS = {  # вид: (темна, світла, жирний, курсив)
    "kw": ("#c678dd", "#8250df", True, False),
    "str": ("#98c379", "#0a7d33", False, False),
    "num": ("#d19a66", "#b35900", False, False),
    "com": ("#7f848e", "#6e7781", False, True),
    "var": ("#61afef", "#0550ae", False, False),
    "ph": ("#e5c07b", "#9a6700", True, False),
    "pre": ("#e06c75", "#cf222e", False, False),
}


def colors(dark):
    """{вид: (колір, жирний, курсив)} — спільне для редакторів і HTML-рендеру статей."""
    return {k: (d if dark else li, b, i) for k, (d, li, b, i) in COLORS.items()}


def palette():
    return {k: _fmt(c, bold=b, italic=i) for k, (c, b, i) in colors(is_dark()).items()}


def kinds_per_char(line, lang):
    """Вид для кожного символу рядка (пізніші правила перекривають ранні — як у QSyntaxHighlighter)."""
    out = [None] * len(line)
    for start, length, kind in spans(line, lang):
        out[start:start + length] = [kind] * length
    return out


def rules(lang):
    lang = norm_lang(lang)
    r = [("kw", r"(?<![\w=/.-])(?:" + KEYWORDS[lang] + r")(?![=\w.-])"),
         ("num", r"\b(0x[0-9A-Fa-f]+|\d+(\.\d+)?)\b"),
         ("str", r"\"([^\"\\]|\\.)*\"|'([^'\\]|\\.)*'")]
    if lang == "bash":
        r.insert(1, ("var", r"\$\{?\w+\}?|(?<=\s)--?[\w-]+"))
    if lang == "c":
        r.insert(0, ("pre", r"^\s*#\s*\w+"))
    r.append(("ph", r"(?<![<\w])<[A-Za-z][\w.\-/ ]{0,30}>(?!>)"))
    r.append(("com", COMMENT[lang]))
    if lang == "c":
        r.append(("com", r"/\*.*?\*/"))
    return [(k, re.compile(p)) for k, p in r]


def spans(line, lang):
    """[(start, length, kind)] — без Qt, щоб можна було тестувати."""
    out = []
    for kind, rx in rules(lang):
        for m in rx.finditer(line):
            if m.end() > m.start():
                out.append((m.start(), m.end() - m.start(), kind))
    return out


class CodeHighlighter(QSyntaxHighlighter):
    """Для QPlainTextEdit з кодом однієї мови."""

    def __init__(self, document, lang="bash"):
        super().__init__(document)
        self.lang = lang
        self.fmts = palette()

    def set_lang(self, lang):
        self.lang = lang
        self.rehighlight()

    def highlightBlock(self, text):
        for start, length, kind in spans(text, self.lang):
            self.setFormat(start, length, self.fmts[kind])
