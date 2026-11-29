"""Проста підсвітка коду (bash, python, C) для редакторів і блоків коду в статтях."""
import re

from PyQt6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat, QTextFormat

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
                "c++": "c", "ino": "c"}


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


def palette():
    dark = is_dark()
    return {"kw": _fmt("#c678dd" if dark else "#8250df", bold=True),
            "str": _fmt("#98c379" if dark else "#0a7d33"),
            "num": _fmt("#d19a66" if dark else "#b35900"),
            "com": _fmt("#7f848e" if dark else "#6e7781", italic=True),
            "var": _fmt("#61afef" if dark else "#0550ae"),
            "ph": _fmt("#e5c07b" if dark else "#9a6700", bold=True),
            "pre": _fmt("#e06c75" if dark else "#cf222e")}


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


def shade_code_blocks(document):
    """Фон для блоків коду в markdown-документі (QTextBrowser.setMarkdown)."""
    from PyQt6.QtGui import QTextCursor
    bg = QColor("#262b33" if is_dark() else "#f3f4f6")
    b = document.begin()
    while b.isValid():
        bf = b.blockFormat()
        if bf.hasProperty(QTextFormat.Property.BlockCodeFence) or bf.hasProperty(QTextFormat.Property.BlockCodeLanguage):
            bf.setBackground(bg)
            bf.setLeftMargin(6)
            QTextCursor(b).setBlockFormat(bf)
        b = b.next()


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


class MarkdownCodeHighlighter(QSyntaxHighlighter):
    """Для QTextBrowser з setMarkdown: підсвічує лише блоки ```коду``` (мова з огорожі)."""

    def __init__(self, document):
        super().__init__(document)
        self.fmts = palette()

    def highlightBlock(self, text):
        bf = self.currentBlock().blockFormat()
        if not bf.hasProperty(QTextFormat.Property.BlockCodeFence) and \
                not bf.hasProperty(QTextFormat.Property.BlockCodeLanguage):
            return
        lang = bf.stringProperty(QTextFormat.Property.BlockCodeLanguage)
        for start, length, kind in spans(text, lang):
            self.setFormat(start, length, self.fmts[kind])
