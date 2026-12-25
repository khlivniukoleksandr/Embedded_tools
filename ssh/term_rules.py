"""Правила підсвічування й тригери SSH-термінала — ядро без Qt (модель правила, збіги, захист від циклів).

Модель правила — та сама, що в тригерах Serial-монітора (serial_tools/triggers.py): id, name, enabled, cond, text,
action + also, payload, cooldown. Додано: збіг цілим словом і регістр (case), стиль підсвічування
(style / color / mode / bold), «лише раз» (once), підтвердження команди (confirm) і ліміт команд за хвилину.

Підсвічування — накладка поверх кольорів віддаленої сторони: результат кешується за текстом рядка, тож при
перемальовці пошук іде лише для рядків, що змінились. Тригери перевіряють тільки нові рядки з потоку (інкрементно,
з урахуванням незавершеного рядка й ANSI-послідовностей, розрізаних між пакетами)."""

import codecs
import re
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from core.i18n import _T

try:  # розбір regex для перевірки на катастрофічний перебір; приватний модуль — з запасним варіантом
    from re import _constants as _re_const
    from re import _parser as _re_parser
except ImportError:  # pragma: no cover - інші версії Python
    _re_parser = None

# ліміт правил разом (вбудовані + глобальні + профілю): кожне правило — це regex на кожен новий рядок
MAX_RULES = 100
# довший незавершений рядок обрізаємо з початку (захист від потоку без переводів рядка)
MAX_LINE_CHARS = 4096
# кеш підсвічування: стільки різних рядків тексту пам'ятаємо (≈ кілька екранів прокрутки)
HIGHLIGHT_CACHE = 4096
# захист від циклу «команда → її вивід знову запускає правило»: не більше стількох команд за хвилину на правило
DEFAULT_MAX_PER_MIN = 4
# і стільки — усіма правилами термінала разом
TOTAL_SENDS_PER_MIN = 12
DEFAULT_COOLDOWN_S = 2.0
# захист від ReDoS: довжина шаблону і скільки символів одного пакета перевіряють тригери
MAX_PATTERN_LEN = 300
MAX_BLOCK_CHARS = 65536

MATCH_KINDS = ("contains", "word", "regex")
STYLE_KINDS = ("err", "warn", "ok", "info", "accent", "dim", "custom")
ACTIONS = ("notify", "sound", "marker", "send", "copy")
SETTINGS_KEYS = (
    "ssh_term_rules",
    "ssh_term_rules_profiles",
    "ssh_term_rules_builtin",
    "ssh_term_rules_builtin_off",
)

# CSI, OSC (до BEL / ST), DCS/PM/APC, вибір кодування G0–G3 і двобайтові ESC-команди
ANSI_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[PX^_][^\x1b]*\x1b\\|[()*+].|[ -/]*[0-~])"
)
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# незавершена ESC-послідовність у кінці незавершеного рядка (решта прийде наступним пакетом)
INCOMPLETE_ESC_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*|\][^\x07\x1b]*\x1b?|[PX^_][^\x1b]*\x1b?|[()*+]|[ -/]*)?\Z"
)


def new_rule(**kw) -> dict:
    """Нове правило з усіма полями за замовчуванням; kw перекривають поля (невідомі ключі зберігаються)."""
    r = {
        "id": uuid.uuid4().hex[:8],
        "name": "",
        "enabled": True,
        "cond": "contains",
        "text": "",
        "case": False,
        "style": "",
        "color": "",
        "mode": "fg",
        "bold": False,
        "action": "",
        "also": [],
        "payload": "",
        "confirm": True,
        "cooldown": DEFAULT_COOLDOWN_S,
        "once": False,
        "max_per_min": DEFAULT_MAX_PER_MIN,
    }
    r.update(kw)
    if not r.get("id"):
        r["id"] = uuid.uuid4().hex[:8]
    return r


def rule_actions(rule: dict) -> list[str]:
    """Усі дії правила (action + also) без повторів і невідомих назв."""
    out: list[str] = []
    for a in [rule.get("action")] + list(rule.get("also") or []):
        if a in ACTIONS and a not in out:
            out.append(a)
    return out


def has_style(rule: dict) -> bool:
    return rule.get("style") in STYLE_KINDS and (
        rule.get("style") != "custom" or bool(rule.get("color"))
    )


_pattern_cache: dict[tuple[str, str, bool], re.Pattern | None] = {}


def _repeat_problem(items, in_repeat: bool) -> str:
    """Обхід розібраного regex: зворотні посилання й квантифікатор без межі всередині іншого квантифікатора
    ((a+)+, (\\w+\\s?)*, (.*a){10}) дають експоненційний / поліноміальний перебір на чужому виводі."""
    c = _re_const
    for op, av in items:
        if op in (c.GROUPREF, c.GROUPREF_EXISTS):
            return _T("зворотні посилання (\\1) не підтримуються")
        if op in (c.MAX_REPEAT, c.MIN_REPEAT, c.POSSESSIVE_REPEAT):
            _lo, hi, sub = av
            if in_repeat and hi == c.MAXREPEAT:
                return _T(
                    "вкладені квантифікатори на кшталт (a+)+ можуть «підвісити» термінал"
                )
            subs = [sub]
            nested = in_repeat or hi > 1
        elif op == c.SUBPATTERN:
            subs, nested = [av[-1]], in_repeat
        elif op == c.BRANCH:
            subs, nested = list(av[1]), in_repeat
        elif op in (c.ASSERT, c.ASSERT_NOT):
            subs, nested = [av[1]], in_repeat
        elif op == c.ATOMIC_GROUP:
            subs, nested = [av], in_repeat
        else:
            continue
        for sub_items in subs:
            problem = _repeat_problem(sub_items, nested)
            if problem:
                return problem
    return ""


def pattern_problem(text: str) -> str:
    """Чому regex не можна використати ("" — можна): синтаксис, довжина, небезпечний перебір."""
    if len(text) > MAX_PATTERN_LEN:
        return _T("шаблон задовгий (не більше 300 символів)")
    try:
        re.compile(text)
    except re.error as e:
        return str(e)
    if _re_parser is None:
        if re.search(r"\\[1-9]|\([^()]*[+*][^()]*\)[+*{]", text):
            return _T(
                "вкладені квантифікатори на кшталт (a+)+ можуть «підвісити» термінал"
            )
        return ""
    return _repeat_problem(_re_parser.parse(text), False)


def compile_rule(rule: dict) -> re.Pattern | None:
    """Скомпільований шаблон правила (з кешем) або None — порожній / задовгий текст, помилковий чи небезпечний regex."""
    cond = rule.get("cond") if rule.get("cond") in MATCH_KINDS else "contains"
    text = rule.get("text") or ""
    if not isinstance(text, str) or len(text) > MAX_PATTERN_LEN:
        return None
    case = bool(rule.get("case"))
    key = (cond, text, case)
    if key in _pattern_cache:
        return _pattern_cache[key]
    rx = None
    if text:
        if cond == "regex":
            src = "" if pattern_problem(text) else text
        elif cond == "word":
            src = r"(?<!\w)" + re.escape(text) + r"(?!\w)"
        else:
            src = re.escape(text)
        try:
            # MULTILINE: «^ $» працюють і для окремого рядка, і для блоку рядків (див. TriggerEngine.feed_text)
            rx = (
                re.compile(src, re.MULTILINE if case else re.MULTILINE | re.IGNORECASE)
                if src
                else None
            )
        except re.error:
            rx = None
    if len(_pattern_cache) > 2048:
        _pattern_cache.clear()
    _pattern_cache[key] = rx
    return rx


def rule_error(rule: dict) -> str:
    """Чому шаблон правила не працюватиме — для редактора й імпорту ("" — усе гаразд)."""
    text = rule.get("text")
    if not text:
        return ""
    if not isinstance(text, str):
        return _T("шаблон має бути текстом")
    if rule.get("cond") == "regex":
        return pattern_problem(text)
    if len(text) > MAX_PATTERN_LEN:
        return _T("шаблон задовгий (не більше 300 символів)")
    return ""


_CONTROL_NAMES = {
    "\r": "[Enter]",
    "\n": "[LF]",
    "\t": "[Tab]",
    "\x1b": "[Esc]",
    "\x7f": "[Del]",
    "\x00": "[NUL]",
}


def show_controls(text: str) -> str:
    """Керуючі символи — видимими позначками ([Enter], [Ctrl+C], [Esc]…), щоб у вікні підтвердження було видно,
    що саме піде в термінал."""
    out = []
    for ch in text:
        code = ord(ch)
        if ch in _CONTROL_NAMES:
            out.append(_CONTROL_NAMES[ch])
        elif 1 <= code <= 26:
            out.append(f"[Ctrl+{chr(code + 64)}]")
        elif code < 0x20:
            out.append(f"[0x{code:02X}]")
        else:
            out.append(ch)
    return "".join(out)


def rename_profile_rules(old: str, new: str) -> None:
    """Профіль перейменовано: його правила переходять до нової назви (викликає ssh.profiles_io.upsert)."""
    from core.app_settings import settings

    profiles = settings.get("ssh_term_rules_profiles")
    if not old or old == new or not isinstance(profiles, dict) or old not in profiles:
        return
    profiles = dict(profiles)
    moved = profiles.pop(old)
    profiles[new] = list(profiles.get(new) or []) + list(moved or [])
    settings.update(ssh_term_rules_profiles=profiles)


def drop_profile_rules(names: Iterable[str]) -> None:
    """Профілі видалено — прибрати їхні правила (викликає ssh.profiles_io.delete)."""
    from core.app_settings import settings

    profiles = settings.get("ssh_term_rules_profiles")
    if not isinstance(profiles, dict):
        return
    left = {k: v for k, v in profiles.items() if k not in set(names)}
    if len(left) != len(profiles):
        settings.update(ssh_term_rules_profiles=left)


def builtin_rules() -> list[dict]:
    """Вбудований набір підсвічування (вмикається одним перемикачем, окремі правила — по id)."""
    ipv4 = r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
    return [
        new_rule(
            id="b_err",
            name="error / fail / panic",
            cond="regex",
            style="err",
            bold=True,
            cooldown=0,
            text=r"\b(?:errors?|fail(?:s|ed|ure)?|fatal|panic|segfault|segmentation fault|critical)\b",
        ),
        new_rule(
            id="b_warn",
            name="warning",
            cond="regex",
            style="warn",
            cooldown=0,
            text=r"\bwarn(?:ing)?s?\b",
        ),
        new_rule(
            id="b_ok",
            name="ok / success / done",
            cond="regex",
            style="ok",
            cooldown=0,
            text=r"\b(?:ok|success(?:ful(?:ly)?)?|done|passed)\b",
        ),
        new_rule(
            id="b_ip",
            name="IPv4",
            cond="regex",
            style="accent",
            cooldown=0,
            text=rf"(?<![\d.]){ipv4}(?:\.{ipv4}){{3}}(?:/\d{{1,2}})?(?![\d.]*\d)",
        ),
        new_rule(
            id="b_mac",
            name="MAC",
            cond="regex",
            style="accent",
            cooldown=0,
            text=r"(?<![0-9a-f:])[0-9a-f]{2}(?::[0-9a-f]{2}){5}(?![0-9a-f:])",
        ),
        new_rule(
            id="b_time",
            name="timestamps",
            cond="regex",
            style="dim",
            cooldown=0,
            text=r"^\[\s*\d+\.\d+\]|\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\b|\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b",
        ),
    ]


def sanitize_rules(items: object) -> list[dict]:
    """Список правил з налаштувань / JSON-імпорту: лише словники, доповнені полями за замовчуванням."""
    if not isinstance(items, list):
        return []
    return [new_rule(**r) for r in items if isinstance(r, dict)][:MAX_RULES]


def effective_rules(
    global_rules: Iterable[dict],
    profile_rules: Iterable[dict],
    builtin_on: bool,
    builtin_off: Iterable[str],
) -> list[dict]:
    """Порядок пріоритету при перетині підсвічувань: профіль → глобальні → вбудовані. Не більше MAX_RULES."""
    off = set(builtin_off or ())
    out = [r for r in profile_rules if r.get("enabled", True)]
    out += [r for r in global_rules if r.get("enabled", True)]
    if builtin_on:
        out += [r for r in builtin_rules() if r["id"] not in off]
    return out[:MAX_RULES]


def _visible_after_cr(line: str) -> str:
    line = line.rstrip("\r")
    return line.rsplit("\r", 1)[1] if "\r" in line else line


def clean_text(raw: str) -> str:
    """Текст потоку (один чи кілька рядків через \\n) → видимий текст: без ANSI, керуючих символів і
    перезаписаного через \\r (прогрес-бари). Регулярні вирази йдуть по всьому блоку одразу — швидко і на `yes`."""
    if "\x1b" in raw:
        raw = ANSI_RE.sub("", raw)
    if "\r" in raw:
        raw = "\n".join(_visible_after_cr(line) for line in raw.split("\n"))
    return CONTROL_RE.sub("", raw)


def clean_line(raw: str) -> str:
    """Один рядок потоку → видимий текст (див. clean_text)."""
    return clean_text(raw)


class Highlighter:
    """Шукає збіги правил з підсвічуванням у тексті рядка. Перетин: перемагає правило, що раніше в списку."""

    def __init__(self, rules: Iterable[dict] = ()):
        self.set_rules(rules)

    def set_rules(self, rules: Iterable[dict]) -> None:
        self.rules = [r for r in rules if r.get("enabled", True) and has_style(r)]
        self._items = [
            (i, rx)
            for i, r in enumerate(self.rules)
            if (rx := compile_rule(r)) is not None
        ]
        self._cache: dict[str, tuple[tuple[int, int, int], ...]] = {}

    def __bool__(self) -> bool:
        return bool(self._items)

    def spans(self, text: str) -> tuple[tuple[int, int, int], ...]:
        """((початок, кінець, індекс правила в self.rules), ...) без перетинів, за зростанням початку."""
        hit = self._cache.get(text)
        if hit is not None:
            return hit
        out: list[tuple[int, int, int]] = []
        taken = bytearray(len(text))
        for idx, rx in self._items:
            for m in rx.finditer(text):
                s, e = m.span()
                if s == e:
                    continue
                j = s
                while j < e:
                    while j < e and taken[j]:
                        j += 1
                    k = j
                    while k < e and not taken[k]:
                        k += 1
                    if k > j:
                        out.append((j, k, idx))
                        taken[j:k] = b"\x01" * (k - j)
                    j = k
        result = tuple(sorted(out))
        if len(self._cache) >= HIGHLIGHT_CACHE:
            self._cache.clear()
        self._cache[text] = result
        return result


@dataclass
class Fire:
    """Спрацювання тригера: rule — правило, line — видимий рядок, match — текст збігу,
    lines_after — скільки завершених рядків цього ж пакета йде після нього (для позначки в прокрутці),
    partial — збіг у ще не завершеному рядку (запрошення «login:», «Password:»)."""

    rule: dict
    line: str
    match: str
    lines_after: int
    partial: bool = False


class TriggerEngine:
    """Інкрементна перевірка нових рядків потоку термінала: cooldown, «лише раз», ліміт команд за хвилину."""

    def __init__(
        self, rules: Iterable[dict] = (), clock: Callable[[], float] = time.monotonic
    ):
        self.clock = clock
        self.counts: dict[str, int] = {}
        self.last: dict[str, float] = {}
        self.fired_once: set[str] = set()
        self.tripped: set[str] = set()
        self._sends: dict[str, deque] = {}
        self._sends_total: deque = deque()
        self.set_rules(rules)
        self.reset()

    def set_rules(self, rules: Iterable[dict]) -> None:
        self.rules = [r for r in rules if r.get("enabled", True) and rule_actions(r)]
        self._items = [
            (r, rx) for r in self.rules if (rx := compile_rule(r)) is not None
        ]
        self.tripped.clear()

    def __bool__(self) -> bool:
        return bool(self._items)

    def reset(self) -> None:
        """Нова сесія: забути незавершений рядок і стан «лише раз»."""
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._partial = ""
        self._partial_checked = ""
        self._partial_fired: set[str] = set()
        self.fired_once.clear()

    def skip(self, data: bytes) -> None:
        """Пропустити байти без перевірки (повноекранна програма: vim, htop). Декодер UTF-8 отримує їх, щоб не
        збитись на багатобайтовому символі, розрізаному між пакетами; незавершений рядок забуваємо."""
        self._decoder.decode(data)
        self._partial = ""
        self._partial_checked = ""
        self._partial_fired = set()

    def feed(self, data: bytes) -> list[Fire]:
        """Нові байти з термінала → спрацювання (у порядку рядків)."""
        if not self._items:
            return []
        return self.feed_text(self._decoder.decode(data))

    def feed_text(self, text: str) -> list[Fire]:
        if not self._items or not text:
            return []
        head, sep, partial = (self._partial + text).rpartition("\n")
        if len(partial) > MAX_LINE_CHARS:
            partial = partial[-MAX_LINE_CHARS:]
        if (
            len(head) > MAX_BLOCK_CHARS
        ):  # величезний пакет: перевіряємо лише його кінець
            cut = head.find("\n", len(head) - MAX_BLOCK_CHARS)
            head = head[cut + 1 :] if cut >= 0 else head[-MAX_BLOCK_CHARS:]
            self._partial_fired = set()  # перший рядок — уже не колишній незавершений
        now = self.clock()
        fires: list[tuple[int, Fire]] = []
        lines: list[str] = []
        if sep:
            block = clean_text(head)
            lines = block.split("\n")
            skip_first = self._partial_fired
            for rule, rx in self._items:
                if not rx.search(
                    block
                ):  # швидка перевірка всього пакета — зазвичай збігів немає
                    continue
                for i, line in enumerate(lines):
                    if i == 0 and rule["id"] in skip_first:
                        continue
                    m = rx.search(line)
                    if m and self._may_fire(rule, now):
                        fires.append(
                            (i, Fire(rule, line, m.group(0), len(lines) - 1 - i))
                        )
            self._partial_fired = set()
            self._partial_checked = ""
        self._partial = partial
        clean = clean_line(INCOMPLETE_ESC_RE.sub("", partial)) if partial else ""
        if clean and clean != self._partial_checked:
            self._partial_checked = clean
            for rule, rx in self._items:
                if rule["id"] in self._partial_fired:
                    continue
                m = rx.search(clean)
                if m and self._may_fire(rule, now):
                    self._partial_fired.add(rule["id"])
                    fires.append(
                        (len(lines), Fire(rule, clean, m.group(0), 0, partial=True))
                    )
        fires.sort(key=lambda f: f[0])
        return [f for _, f in fires]

    def _may_fire(self, rule: dict, now: float) -> bool:
        rid = rule["id"]
        if rid in self.tripped or (rule.get("once") and rid in self.fired_once):
            return False
        if now - self.last.get(rid, -1e9) < float(rule.get("cooldown") or 0):
            return False
        self.last[rid] = now
        self.counts[rid] = self.counts.get(rid, 0) + 1
        if rule.get("once"):
            self.fired_once.add(rid)
        return True

    def forget(self, rule: dict) -> None:
        """Скасувати останнє спрацювання (користувач відмовився виконувати команду): cooldown і «лише раз» не
        витрачаються."""
        rid = rule["id"]
        self.last.pop(rid, None)
        self.fired_once.discard(rid)

    def allow_send(self, rule: dict) -> bool:
        """Чи можна зараз виконати команду правила. False — ліміт за хвилину вичерпано: правило вимикається до
        наступного збереження правил (self.tripped), щоб команда, вивід якої знову збігається, не крутилась без кінця."""
        now = self.clock()
        rid = rule["id"]
        q = self._sends.setdefault(rid, deque())
        for d in (q, self._sends_total):
            while d and now - d[0] > 60.0:
                d.popleft()
        limit = max(1, int(rule.get("max_per_min") or DEFAULT_MAX_PER_MIN))
        if len(q) >= limit or len(self._sends_total) >= TOTAL_SENDS_PER_MIN:
            self.tripped.add(rid)
            return False
        q.append(now)
        self._sends_total.append(now)
        return True


PRESETS = {
    "build": {
        "name": "Build finished",
        "cond": "regex",
        "text": r"make.*Error|BUILD SUCCESSFUL|BUILD FAILED",
        "action": "notify",
        "also": ["marker"],
        "cooldown": 5,
    },
    "oops": {
        "name": "Kernel oops",
        "cond": "regex",
        "style": "err",
        "mode": "bg",
        "bold": True,
        "text": r"Oops:|Kernel panic|BUG: unable to handle|Unable to handle kernel|Call Trace:",
        "action": "notify",
        "also": ["marker", "sound"],
        "cooldown": 10,
    },
    "oom": {
        "name": "Out of memory",
        "cond": "regex",
        "style": "err",
        "mode": "bg",
        "text": r"Out of memory|oom-killer|Killed process \d+",
        "action": "notify",
        "also": ["marker"],
        "cooldown": 10,
    },
    "login": {
        "name": "Login prompt",
        "cond": "regex",
        "style": "info",
        "text": r"(?:login|Password):\s*$",
        "action": "notify",
        "cooldown": 5,
    },
}


def preset_rule(key: str) -> dict:
    """Нове правило з шаблону PRESETS за ключем (KeyError — невідомий ключ)."""
    return new_rule(**PRESETS[key])
