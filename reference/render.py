"""Статті довідника → HTML для QTextBrowser: «журнальний» вигляд у межах того, що вміє Qt rich text.

Підтримується підмножина Markdown, якою написані статті:
  # Назва (показується в шапці), ## / ### розділи (зміст будується з ##),
  абзаци (кожен рядок — новий рядок), - / * / 1. списки (вкладеність відступом), | таблиці |,
  ```мова блоки коду```, > цитати й виноски > [!TIP] / [!NOTE] / [!WARNING] / [!DANGER],
  `код`, **жирний**, *курсив*, [посилання](url), [інша стаття](article:id), ---.

Блоки коду отримують посилання act:copy:N / act:paste:N / act:run:N — їх обробляє сторінка.
Без віджетів Qt (лише QColor у core.theme) — щоб тестувати."""
import html
import re

from core.i18n import _T, _TF
from core.theme import AA_CONTRAST, contrast, mix, tok
from .highlight import colors as code_colors, kinds_per_char, norm_lang

WORDS_PER_MIN = 160          # технічний текст з таблицями читається повільніше за звичайний

CALLOUTS = {   # тип: (іконка, назва, ключ кольору)
    "TIP": ("💡", "Порада", "ok"),
    "NOTE": ("ℹ️", "Примітка", "info"),
    "WARNING": ("⚠️", "Увага", "warn"),
    "DANGER": ("⛔", "Небезпечно", "err"),
}

CATEGORY_ICONS = {
    "Інтерфейси": "🔌", "Interfaces": "🔌",
    "Мікроконтролери": "🧠", "Microcontrollers": "🧠",
    "Одноплатні комп'ютери": "📟", "Single-board computers": "📟",
    "Електроніка": "⚡", "Electronics": "⚡",
    "Програмне": "💻", "Software": "💻",
    "Мережі": "🌐", "Networking": "🌐",
    "Протоколи": "📡", "Protocols": "📡",
    "Налагодження": "🔍", "Debugging": "🔍",
    "Живлення": "🔋", "Power": "🔋",
    "Датчики": "🌡", "Sensors": "🌡",
    "Embedded Linux": "🐧",
    "ROS 2": "🐢",
    "Дрони": "🚁", "Drones": "🚁",
    "Мої статті": "✍", "My articles": "✍",
}


def category_icon(cat):
    return CATEGORY_ICONS.get(cat, "📄")


def short_title(article):
    """Коротка назва для дерева: «UART: швидкості…» → «UART»; якщо префікс = категорія — те, що після двокрапки."""
    head, sep, rest = article.title.partition(":")
    if not sep:
        return article.title
    if head.strip().lower() == (article.category or "").strip().lower() and rest.strip():
        rest = rest.strip()
        return rest[:1].upper() + rest[1:]
    return head.strip()


def _legible(fg, bg, toward):
    """Підсвітити/притемнити fg у бік toward, доки текст на bg не стане читабельним (WCAG AA)."""
    out, step = fg, 0.0
    while contrast(out, bg) < AA_CONTRAST and step < 1.0:
        step += 0.1
        out = mix(fg, toward, step)
    return out


def theme(dark, accent="#0078d4"):
    """Палітра HTML статті з дизайн-токенів core.theme. Rich text Qt не розуміє rgba() в bgcolor, тому м'які
    відтінки змішуються з тлом аркуша в непрозорі кольори."""
    k = tok(dark, accent)
    page, text = k["surface"], k["text"]
    toward = "#ffffff" if dark else "#000000"
    soft = 0.14 if dark else 0.07
    t = {"dark": dark, "accent": _legible(k["accent_text"], page, toward), "page": page, "desk": page,
         "text": text, "muted": k["text_secondary"], "heading": mix(text, toward, 0.5),
         "border": k["border"], "code_bg": k["surface_alt"], "code_head": mix(k["surface_alt"], k["border_strong"], 0.45),
         "inline_bg": k["surface_alt"], "inline_fg": _legible(mix(text, k["danger"], 0.6), k["surface_alt"], toward),
         "th_bg": k["surface_alt"], "zebra": mix(page, k["surface_alt"], 0.5), "card": k["surface_alt"],
         "chip_bg": k["surface_alt"], "toc_bg": k["surface_alt"]}
    for key, name in (("ok", "success"), ("info", "info"), ("warn", "warning"), ("err", "danger")):
        t[key + "_bg"] = mix(page, k[name], soft)
        t[key] = _legible(k[name], t[key + "_bg"], toward)
    return t


# ------------------------------------------------------------------ inline
_CODE_RE = re.compile(r"`([^`]+)`")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_ITALIC_RE = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")


def inline(text, t, mono="monospace"):
    """Інлайн-розмітка рядка → HTML (усе інше екранується)."""
    stash = []

    def keep(s):
        stash.append(s)
        return f"\x00{len(stash) - 1}\x00"

    text = _CODE_RE.sub(lambda m: keep(
        f'<span style="font-family:\'{mono}\'; background-color:{t["inline_bg"]}; color:{t["inline_fg"]};">'
        f'&#8202;{html.escape(m.group(1))}&#8202;</span>'), text)
    text = _LINK_RE.sub(lambda m: keep(
        f'<a href="{html.escape(m.group(2), quote=True)}" style="color:{t["accent"]}; text-decoration:none;">'
        f'{html.escape(m.group(1))}</a>'), text)
    text = html.escape(text, quote=False)
    text = _BOLD_RE.sub(lambda m: f'<b style="color:{t["heading"]};">{m.group(1)}</b>', text)
    text = _ITALIC_RE.sub(r"<i>\1</i>", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: stash[int(m.group(1))], text)


def plain(text):
    """Текст рядка без розмітки (для змісту, описів, підрахунку слів)."""
    text = _LINK_RE.sub(r"\1", text)
    return text.replace("**", "").replace("`", "").replace("*", "").strip()


# ------------------------------------------------------------------ код
def code_html(code, lang, t, mono):
    pal = code_colors(t["dark"])
    out = []
    for line in code.split("\n"):
        kinds = kinds_per_char(line, lang)
        i = 0
        while i < len(line):
            j = i
            while j < len(line) and kinds[j] == kinds[i]:
                j += 1
            chunk = html.escape(line[i:j], quote=False)
            k = kinds[i]
            if k:
                c, b, it = pal[k]
                st = f"color:{c};" + ("font-weight:600;" if b else "") + ("font-style:italic;" if it else "")
                chunk = f'<span style="{st}">{chunk}</span>'
            out.append(chunk)
            i = j
        out.append("\n")
    return "".join(out).rstrip("\n")


SHELL_TAGS = ("", "sh", "bash", "shell", "console")       # лише такі блоки можна відправити в термінал
LANG_LABELS = {"bash": "SHELL", "python": "PYTHON", "c": "C / C++"}


def code_block(idx, code, lang_tag, t, mono, actions=True):
    lang = norm_lang(lang_tag)
    label = (lang_tag or "").upper() if lang_tag and lang_tag.lower() not in ("sh", "shell", "console", "bash") \
        else LANG_LABELS.get(lang, lang.upper())
    links = ""
    if actions:
        def pill(act, text):
            return (f'<a href="act:{act}:{idx}" style="color:{t["accent"]}; text-decoration:none;">'
                    f'<span style="background-color:{t["page"]};">&nbsp;{text}&nbsp;</span></a>')
        links = pill("copy", f'📋 {_T("Копіювати")}')
        if (lang_tag or "").lower() in SHELL_TAGS:
            links += "&nbsp; " + pill("paste", f'⌨ {_T("В термінал")}') + "&nbsp; " + pill("run", f'▶ {_T("Виконати")}')
    return (f'<table width="100%" cellspacing="0" cellpadding="0" border="0" '
            f'style="margin-top:6px; margin-bottom:10px;">'
            f'<tr><td bgcolor="{t["code_head"]}" style="padding:5px 12px;">'
            f'<span style="color:{t["muted"]}; font-size:small; font-weight:600;">● {html.escape(label)}</span></td>'
            f'<td bgcolor="{t["code_head"]}" align="right" style="padding:5px 10px; font-size:small;">{links}</td></tr>'
            f'<tr><td colspan="2" bgcolor="{t["code_bg"]}" style="padding:12px 16px;">'
            f'<pre style="font-family:\'{mono}\'; margin:0; white-space:pre-wrap;">{code_html(code, lang, t, mono)}</pre>'
            f'</td></tr></table>')


# ------------------------------------------------------------------ блоки
_TABLE_SEP = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_LIST_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_CALLOUT_RE = re.compile(r"^\[!(\w+)\]\s*(.*)$")


def _cells(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in line.split("|")]


def _table(rows, t, mono):
    head, body = rows[0], rows[1:]
    out = [f'<table width="100%" cellspacing="0" cellpadding="7" border="1" '
           f'style="margin-top:6px; margin-bottom:12px; border-collapse:collapse; border-color:{t["border"]};">', "<tr>"]
    out += [f'<th bgcolor="{t["th_bg"]}" align="left" style="color:{t["heading"]};">{inline(c, t, mono)}</th>'
            for c in head]
    out.append("</tr>")
    for i, r in enumerate(body):
        bg = f' bgcolor="{t["zebra"]}"' if i % 2 else ""
        r = (r + [""] * len(head))[:len(head)]
        out.append("<tr>" + "".join(f"<td{bg}>{inline(c, t, mono)}</td>" for c in r) + "</tr>")
    out.append("</table>")
    return "".join(out)


def _list(items, t, mono):
    """items: [(відступ, нумерований, текст)] → вкладені ul/ol."""
    out, stack = [], []
    for indent, ordered, text in items:
        while stack and (indent < stack[-1][0] or (indent == stack[-1][0] and ordered != stack[-1][1])):
            out.append("</ol>" if stack.pop()[1] else "</ul>")
        if not stack or indent > stack[-1][0]:
            stack.append((indent, ordered))
            out.append('<ol style="margin-top:2px; margin-bottom:8px;">' if ordered
                       else '<ul style="margin-top:2px; margin-bottom:8px;">')
        out.append(f'<li style="margin-bottom:4px; line-height:135%;">{inline(text, t, mono)}</li>')
    while stack:
        out.append("</ol>" if stack.pop()[1] else "</ul>")
    return "".join(out)


def _callout(lines, t, mono):
    kind, title = None, ""
    m = _CALLOUT_RE.match(lines[0].strip()) if lines else None
    if m and m.group(1).upper() in CALLOUTS:
        kind, title, lines = m.group(1).upper(), m.group(2), lines[1:]
    if kind:
        icon, name, ck = CALLOUTS[kind]
        names = {"TIP": _T("Порада"), "NOTE": _T("Примітка"), "WARNING": _T("Увага"), "DANGER": _T("Небезпечно")}
        head = f'<b style="color:{t[ck]};">{icon} {html.escape(title) if title else names[kind]}</b><br>'
        stripe, bg = t[ck], t[ck + "_bg"]
    else:
        head, stripe, bg = "", t["border"], t["toc_bg"]
    body = "<br>".join(inline(x, t, mono) for x in lines if x.strip())
    return (f'<table width="100%" cellspacing="0" cellpadding="0" style="margin-top:6px; margin-bottom:12px;">'
            f'<tr><td width="4" bgcolor="{stripe}"></td>'
            f'<td bgcolor="{bg}" style="padding:10px 14px;">{head}{body}</td></tr></table>')


_DIRECTIVE_RE = re.compile(r"^:::(calc|pinout|wizard)\s+([\w.-]+)\s*$", re.I)


def directives(md, name):
    """Аргументи рядків «:::name арг» у тексті (без коду)."""
    return [d[1] for k, d in parse(md) if k == "directive" and d[0] == name]


def _directive(name, arg, t):
    a = f'style="color:{t["accent"]}; text-decoration:none;"'
    if name == "pinout":
        from .pinouts import BOARDS, board_name
        if arg not in BOARDS:
            return ""
        theme_tag = "dark" if t["dark"] else "light"
        return (f'<p align="center" style="margin-top:10px; margin-bottom:2px;">'
                f'<a href="pinout:{arg}"><img src="pinout:{arg}@{theme_tag}"></a></p>'
                f'<p align="center" style="color:{t["muted"]}; font-size:small; margin-top:0px;">'
                f'📌 {html.escape(board_name(arg))} &nbsp;·&nbsp; '
                f'<a href="pinout:{arg}" {a}>{_T("відкрити інтерактивну розпіновку")}</a></p>')
    if name == "calc":
        from serial_tools.devtools.calcs import CALCS
        c = next((x for x in CALCS if x["key"] == arg), None)
        if not c:
            return ""
        title, hint, link = c["name"], _T("Порахуйте для своїх значень — калькулятор відкриється праворуч."), \
            _T("Відкрити калькулятор")
    elif name == "wizard":
        from .troubleshoot import WIZARDS
        w = WIZARDS.get(arg)
        if not w:
            return ""
        title, hint, link = f'{w["icon"]} {w["title"]}', w["summary"], _T("Знайти причину крок за кроком")
        name = "ts"
    else:
        return ""
    return (f'<table width="100%" cellspacing="0" cellpadding="0" style="margin-top:6px; margin-bottom:12px;">'
            f'<tr><td width="4" bgcolor="{t["accent"]}"></td>'
            f'<td bgcolor="{t["toc_bg"]}" style="padding:10px 14px;"><b>{html.escape(title)}</b><br>'
            f'<span style="color:{t["muted"]};">{html.escape(hint)}</span><br>'
            f'<a href="{name}:{arg}" {a}><b>▸ {link}</b></a></td></tr></table>')


def parse(md):
    """Markdown → список блоків (вид, дані). H1 повертається окремим блоком «title»."""
    lines = md.replace("\r\n", "\n").split("\n")
    blocks, i = [], 0
    para = []

    def flush():
        if para:
            blocks.append(("p", list(para)))
            para.clear()

    while i < len(lines):
        ln = lines[i]
        s = ln.strip()
        if s.startswith("<!--") and s.endswith("-->"):
            i += 1
            continue
        dm = _DIRECTIVE_RE.match(s)
        if dm:
            flush()
            blocks.append(("directive", (dm.group(1).lower(), dm.group(2))))
            i += 1
            continue
        if s.startswith("```"):
            flush()
            lang = s[3:].strip()
            i += 1
            buf = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            blocks.append(("code", (lang, "\n".join(buf))))
            i += 1
            continue
        if not s:
            flush()
            i += 1
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", s)
        if m:
            flush()
            blocks.append(({1: "title", 2: "h2", 3: "h3"}.get(len(m.group(1)), "h3"), m.group(2).strip()))
            i += 1
            continue
        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", s):
            flush()
            blocks.append(("hr", None))
            i += 1
            continue
        if s.startswith("|") and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1].strip()):
            flush()
            rows = [_cells(s)]
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            blocks.append(("table", rows))
            continue
        if s.startswith(">"):
            flush()
            buf = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip()[1:].strip())
                i += 1
            blocks.append(("quote", buf))
            continue
        lm = _LIST_RE.match(ln)
        if lm:
            flush()
            items = []
            while i < len(lines):
                lm = _LIST_RE.match(lines[i])
                if lm:
                    items.append((len(lm.group(1).expandtabs(4)), lm.group(2)[0].isdigit(), lm.group(3)))
                elif lines[i].startswith(("   ", "\t")) and lines[i].strip() and items:
                    ind, o, txt = items[-1]
                    items[-1] = (ind, o, txt + " " + lines[i].strip())
                else:
                    break
                i += 1
            blocks.append(("list", items))
            continue
        para.append(s)
        i += 1
    flush()
    return blocks


def toc(md):
    """[(номер, назва)] розділів ## — для змісту."""
    return [(n, plain(d)) for n, d in enumerate((d for k, d in parse(md) if k == "h2"), 1)]


def word_count(md):
    return len(re.findall(r"\w+", plain(re.sub(r"```.*?```", " ", md, flags=re.S))))


def reading_minutes(md):
    code_lines = sum(b.count("\n") + 1 for b in re.findall(r"```.*?```", md, flags=re.S))
    return max(1, round(word_count(md) / WORDS_PER_MIN + code_lines / 30))


def summary(md, limit=140):
    """Перший змістовний рядок тексту — якщо в статті немає summary."""
    for kind, data in parse(md):
        if kind == "p":
            text = plain(" ".join(data))
        elif kind == "list":
            text = plain(data[0][2])
        else:
            continue
        return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"
    return ""


def render_body(md, t, mono="monospace", actions=True, with_toc=False):
    """→ (html, [код блоків]). Номери act:*:N — індекси в цьому списку."""
    blocks = parse(md)
    codes, out = [], []
    h2n = 0
    heads = [d for k, d in blocks if k == "h2"]
    toc_done = not (with_toc and len(heads) >= 3)
    for kind, data in blocks:
        if kind == "title":
            continue
        if kind == "h2":
            if not toc_done:
                out.append(toc_html(heads, t, mono))
                toc_done = True
            h2n += 1
            out.append(f'<a name="s{h2n}"></a><h2 style="color:{t["heading"]}; margin-top:26px; margin-bottom:8px;'
                       f' font-size:15pt; font-weight:600;"><span style="color:{t["accent"]};">▍</span>'
                       f'{inline(data, t, mono)}</h2>')
        elif kind == "h3":
            out.append(f'<h3 style="color:{t["heading"]}; margin-top:14px; margin-bottom:4px; font-size:12pt;">'
                       f'{inline(data, t, mono)}</h3>')
        elif kind == "p":
            out.append('<p style="margin-top:4px; margin-bottom:10px; line-height:145%;">'
                       + "<br>".join(inline(x, t, mono) for x in data) + "</p>")
        elif kind == "code":
            lang, code = data
            codes.append(code)
            out.append(code_block(len(codes) - 1, code, lang, t, mono, actions))
        elif kind == "table":
            out.append(_table(data, t, mono))
        elif kind == "list":
            out.append(_list(data, t, mono))
        elif kind == "quote":
            out.append(_callout(data, t, mono))
        elif kind == "hr":
            out.append(f'<hr style="background-color:{t["border"]};">')
        elif kind == "directive":
            if not toc_done:           # велика картинка до першого розділу — після змісту, а не перед ним
                out.append(toc_html(heads, t, mono))
                toc_done = True
            out.append(_directive(data[0], data[1], t))
    return "".join(out), codes


def toc_html(heads, t, mono):
    a = f'style="color:{t["accent"]}; text-decoration:none;"'
    items = [f'<a href="#s{n}" {a}>{n}. {html.escape(plain(h))}</a>' for n, h in enumerate(heads, 1)]
    half = (len(items) + 1) // 2
    col = lambda xs: "<br>".join(xs)   # noqa: E731
    return (f'<table width="100%" cellspacing="0" cellpadding="0" style="margin-top:4px; margin-bottom:8px;">'
            f'<tr><td bgcolor="{t["toc_bg"]}" style="padding:10px 16px;" colspan="2">'
            f'<span style="color:{t["muted"]}; font-size:small; font-weight:600;">{_T("ЗМІСТ")}</span></td></tr>'
            f'<tr><td bgcolor="{t["toc_bg"]}" width="50%" style="padding:0px 16px 10px 16px;">{col(items[:half])}</td>'
            f'<td bgcolor="{t["toc_bg"]}" width="50%" style="padding:0px 16px 10px 16px;">{col(items[half:])}</td>'
            f'</tr></table>')


def chip(text, t, color=None, bold=False):
    w = " font-weight:600;" if bold else ""
    return (f'<span style="background-color:{t["chip_bg"]}; color:{color or t["muted"]}; font-size:small;{w}">'
            f'&nbsp;{html.escape(text).replace(" ", "&nbsp;")}&nbsp;</span>')      # чіп не розривається між рядками


def render_article(article, t, mono="monospace", related=(), prev=None, nxt=None, favorite=False, actions=True,
                   with_toc=True):
    """Повна сторінка статті: шапка, зміст, текст, схожі статті, попередня/наступна.
    with_toc=False — коли зміст показано окремою панеллю поруч зі статтею."""
    body, codes = render_body(article.body, t, mono, actions=actions, with_toc=with_toc)
    mins = reading_minutes(article.body)
    star = f' &nbsp;<span style="color:{t["warn"]};">★</span>' if favorite else ""
    head = (f'<p style="margin-top:6px; margin-bottom:6px;">'
            + chip(f'{category_icon(article.category)}  {article.category.upper()}', t, t["accent"], bold=True)
            + '</p>'
            f'<h1 style="color:{t["heading"]}; font-size:24pt; font-weight:700; margin-top:2px; margin-bottom:8px;">'
            f'{html.escape(article.title)}{star}</h1>')
    if article.summary:
        head += (f'<p style="color:{t["muted"]}; font-size:12.5pt; margin-top:0px; margin-bottom:10px;'
                 f' line-height:125%;">{inline(article.summary, t, mono)}</p>')
    meta = [f'⏱ {_TF("{0} хв читання", mins)}']
    if codes:
        meta.append(f'⌨ {_TF("прикладів коду: {0}", len(codes))}')
    n_sec = sum(1 for k, _d in parse(article.body) if k == "h2")
    if n_sec:
        meta.append(f'§ {_TF("розділів: {0}", n_sec)}')
    head += (f'<p style="color:{t["muted"]}; font-size:small; margin-bottom:6px;">{" &nbsp;·&nbsp; ".join(meta)}</p>'
             f'<p style="margin-top:0px; margin-bottom:12px; line-height:170%;">'
             + " &nbsp;".join(chip("#" + tag, t) for tag in article.tags[:10]) + "</p>"
             + f'<hr style="background-color:{t["border"]};">')
    return head + body + footer(related, prev, nxt, t), codes


def footer(related, prev, nxt, t):
    a = f'style="color:{t["accent"]}; text-decoration:none;"'
    out = [f'<br><hr style="background-color:{t["border"]};">']
    if related:
        out.append(f'<p style="color:{t["muted"]}; font-size:small; font-weight:600; margin-top:10px;">'
                   f'{_T("ЧИТАЙТЕ ТАКОЖ")}</p>')
        cells = "".join(
            f'<td width="33%" bgcolor="{t["card"]}" style="padding:10px 12px;">'
            f'<span style="color:{t["muted"]}; font-size:small;">{category_icon(r.category)} '
            f'{html.escape(r.category)}</span><br>'
            f'<a href="article:{r.id}" {a}><b>{html.escape(r.title)}</b></a></td>'
            for r in related[:3])
        out.append(f'<table width="100%" cellspacing="8" cellpadding="0"><tr>{cells}</tr></table>')
    if prev or nxt:
        lt = (f'<span style="color:{t["muted"]}; font-size:small;">← {_T("Попередня")}</span><br>'
              f'<a href="article:{prev.id}" {a}>{html.escape(prev.title)}</a>') if prev else ""
        rt = (f'<span style="color:{t["muted"]}; font-size:small;">{_T("Наступна")} →</span><br>'
              f'<a href="article:{nxt.id}" {a}>{html.escape(nxt.title)}</a>') if nxt else ""
        out.append(f'<table width="100%" cellspacing="0" cellpadding="8" style="margin-top:8px;"><tr>'
                   f'<td width="50%">{lt}</td><td width="50%" align="right">{rt}</td></tr></table>')
    return "".join(out)


def reading_order(articles):
    """Порядок, як у дереві: категорії в порядку першої появи, всередині — за файлами."""
    cats = {}
    for a in articles:
        cats.setdefault(a.category, []).append(a)
    return [a for items in cats.values() for a in items]


def related_articles(article, articles, n=3):
    """Схожі: спільні теги важать найбільше, та сама категорія — трохи."""
    tags = set(article.tags)
    scored = []
    for o in articles:
        if o.id == article.id:
            continue
        s = 3 * len(tags & set(o.tags)) + (2 if o.category == article.category else 0)
        if s:
            scored.append((-s, o.id, o))
    return [o for *_k, o in sorted(scored)[:n]]


def render_home(articles, t, n_snippets=0, favorites=(), recent=(), extra=""):
    """Огляд: обране, нещодавні, далі всі статті картками за категоріями."""
    a = f'style="color:{t["accent"]}; text-decoration:none;"'
    by_id = {x.id: x for x in articles}
    total_min = sum(reading_minutes(x.body) for x in articles)
    cats = {}
    for x in articles:
        cats.setdefault(x.category, []).append(x)
    out = [f'<h1 style="color:{t["heading"]}; font-size:24pt; font-weight:700; margin-top:6px; margin-bottom:4px;">'
           f'{_T("Довідник")}</h1>'
           f'<p style="color:{t["muted"]}; font-size:12.5pt; margin-top:0px; line-height:125%;">'
           f'{_T("Короткі практичні статті про інтерфейси, плати, електроніку й інструменти — "
                 "з таблицями, схемами підключення і командами, які можна одразу запустити в терміналі.")}</p>']

    def tile(value, label):
        return (f'<td width="25%" bgcolor="{t["card"]}" style="padding:10px 14px;">'
                f'<span style="color:{t["heading"]}; font-size:17pt; font-weight:700;">{value}</span><br>'
                f'<span style="color:{t["muted"]}; font-size:small;">{html.escape(label)}</span></td>')

    out.append(f'<table width="100%" cellspacing="8" cellpadding="0" style="margin-top:4px;"><tr>'
               + tile(len(articles), _T("статей")) + tile(len(cats), _T("категорій"))
               + tile(n_snippets, _T("шпаргалок команд")) + tile(f"≈ {total_min}", _T("хв читання"))
               + '</tr></table>')
    jump = " &nbsp;".join(
        f'<a href="#c{k}" style="color:{t["text"]}; text-decoration:none;">'
        + chip(f"{category_icon(c)} {c}  {len(items)}", t, t["text"]) + '</a>'
        for k, (c, items) in enumerate(cats.items(), 1))
    out.append(f'<p style="margin-top:6px; line-height:190%;">{jump}</p>')

    def strip_list(title, ids):
        items = [by_id[i] for i in ids if i in by_id]
        if not items:
            return
        out.append(f'<p style="color:{t["muted"]}; font-size:small; font-weight:600; margin-top:14px;">{title}</p>'
                   f'<p style="margin-top:0px;">'
                   + " &nbsp;&nbsp; ".join(f'{category_icon(x.category)} <a href="article:{x.id}" {a}>'
                                           f'{html.escape(short_title(x))}</a>' for x in items[:8]) + "</p>")

    strip_list("★ " + _T("ОБРАНЕ"), favorites)
    strip_list("🕘 " + _T("НЕЩОДАВНО ВІДКРИТІ"), recent)
    out.append(extra)

    for k, (cat, items) in enumerate(cats.items(), 1):
        out.append(f'<a name="c{k}"></a><h2 style="color:{t["heading"]}; margin-top:22px; margin-bottom:2px;'
                   f' font-size:15pt;">'
                   f'{category_icon(cat)} {html.escape(cat)} '
                   f'<span style="color:{t["muted"]}; font-size:small; font-weight:400;">{len(items)}</span></h2>')
        rows = []
        for k in range(0, len(items), 2):
            pair = items[k:k + 2]
            cells = []
            for x in pair:
                star = f'<span style="color:{t["warn"]};">★</span> ' if x.id in favorites else ""
                star += "✍ " if getattr(x, "own", False) else ""
                cells.append(
                    f'<td width="50%" bgcolor="{t["card"]}" valign="top" style="padding:12px 14px;">'
                    f'{star}<a href="article:{x.id}" {a}><b style="font-size:11.5pt;">{html.escape(x.title)}</b></a>'
                    f'<br><span style="color:{t["text"]};">{html.escape(x.summary or summary(x.body))}</span>'
                    f'<br><span style="color:{t["muted"]}; font-size:small;">⏱ '
                    f'{_TF("{0} хв", reading_minutes(x.body))}</span></td>')
            if len(cells) == 1:
                cells.append('<td width="50%"></td>')
            rows.append("<tr>" + "".join(cells) + "</tr>")
        out.append(f'<table width="100%" cellspacing="8" cellpadding="0">{"".join(rows)}</table>')
    return "".join(out)
