"""Глобальний пошук (Ctrl+K): розділи, вкладки, дії, SSH-профілі й сервіси, Docker-контейнери, Serial-порти,
статті й шпаргалки довідника, Wake-on-LAN. Будується щоразу заново — завжди актуальний."""
from core.i18n import _T, _TF

from PyQt6.QtWidgets import QTabWidget

from core.app_settings import settings
from core.icons import BY_KEY, EMOJI_TO_KEY
from core.ui import is_dark
from ssh.quick_switcher import Entry

KEY_EMOJI = {v: k for k, v in EMOJI_TO_KEY.items()}
KEY_EMOJI["home"] = "🏠"


def _tab_titles(page):
    tabs = getattr(page, "tabs", None)
    if not isinstance(tabs, QTabWidget):
        return []
    return [tabs.tabText(i) for i in range(tabs.count())]


def remember_tabs(key, page):
    """Сторінку створено → запам'ятати назви її вкладок, щоб палітра знаходила їх, не створюючи сторінку."""
    from core import i18n
    titles = _tab_titles(page)
    cache = dict(settings.get("palette_tabs_cache") or {})
    ck = f"{i18n.LANG}:{key}"
    if cache.get(ck) != titles:
        cache[ck] = titles
        settings.put(palette_tabs_cache=cache)


def _section_tabs(win, key):
    """Вкладки сторінки (якщо вона має .tabs: QTabWidget) → [(індекс, назва)]. Сторінка, якої ще не відкривали,
    не створюється — назви беруться з кешу."""
    pages = win.pages
    if hasattr(pages, "is_built") and not pages.is_built(key):
        from core import i18n
        titles = (settings.get("palette_tabs_cache") or {}).get(f"{i18n.LANG}:{key}") or []
    else:
        titles = _tab_titles(pages.get(key))
    return list(enumerate(titles))


def _go_tab(win, key, idx):
    win.go(key)
    win.pages[key].tabs.setCurrentIndex(idx)


def _clean(text):
    """Назва вкладки без емодзі та лічильників «(3)»."""
    import re
    text = re.sub(r"\s*\(\d+\)$", "", text)
    return re.sub(r"^[^\w«(]+", "", text).strip() or text


def build_entries(win):
    cur = next((k for k, h in win._holders.items() if win.stack.currentWidget() is h), "home")
    entries = []

    # ---- SSH: профілі, дії, сервіси поточної вкладки (з самого розділу SSH)
    ssh_entries = []
    try:
        for e in win.ssh._switcher_entries():
            cb = e.callback
            e.callback = (lambda cb=cb: (win.go("ssh"), cb() if cb else None))
            e.detail = ("SSH · " + e.detail) if e.detail else "SSH"
            ssh_entries.append(e)
    except Exception:
        pass
    if cur == "ssh":
        entries += ssh_entries

    # ---- розділи
    for key, (_icon, title, desc, _col) in BY_KEY.items():
        entries.append(Entry(title, _T("розділ"), f"{desc} {key} section", lambda k=key: win.go(k),
                             icon=KEY_EMOJI.get(key, "▸")))

    # ---- робочі сесії
    try:
        from shell import work_sessions as ws
        entries.append(Entry(_T("Зберегти робочу сесію…"), _T("сесії"), "session save workspace сесія зберегти",
                             lambda: win.sessions_menu.save_dialog(), icon="💾"))
        for name, sess in ws.load_all().items():
            label = _T("Як при останньому виході") if name == ws.LAST else name
            entries.append(Entry(_TF("Відновити сесію: {0}", label), ws.describe(sess),
                                 f"session restore сесія відновити {name}",
                                 lambda n=name: win.sessions_menu.restore(n), icon="💼"))
    except Exception:
        pass

    # ---- загальні дії
    def report():
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        from core import crash_report
        QDesktopServices.openUrl(QUrl(crash_report.issue_url("", "")))

    def crash_log():
        import os
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        from core.app_paths import data_file
        p = data_file("crash.log")
        if not os.path.exists(p):
            open(p, "a").close()
        QDesktopServices.openUrl(QUrl.fromLocalFile(p))

    dark = is_dark()
    entries += [
        Entry(_T("Налаштування"), "", _T("налаштування параметри мова тема settings preferences"), win.open_settings,
              icon="⚙️"),
        Entry(_T("Центр сповіщень"), "Ctrl+Shift+N", _T("сповіщення історія події notifications center"),
              win.open_notifications, icon="🔔"),
        Entry(_T("Світла тема") if dark else _T("Темна тема"), _T("перемкнути"), "theme light dark тема",
              lambda: settings.update(theme="light" if dark else "dark"), icon="🌓"),
        Entry(_T("Перевірити оновлення"), "", _T("оновлення версія update upgrade"),
              lambda: win.check_updates(manual=True), icon="🔄"),
        Entry(_T("Повідомити про проблему"), "GitHub", _T("помилка баг issue bug report"), report, icon="🐞"),
        Entry(_T("Журнал збоїв"), "crash.log", "crash log журнал", crash_log, icon="📄", hidden_until_match=True),
        Entry(_T("Згорнути / розгорнути навігацію"), "", "sidebar navigation навігація панель",
              lambda: win.set_collapsed(not win._collapsed), icon="◀", hidden_until_match=True),
        Entry(_T("Нова нотатка"), _T("Довідник"), "note нотатка записати",
              lambda: (win.go("reference"), win.reference._new_note()), icon="📝", hidden_until_match=True),
        Entry(_T("Нова шпаргалка"), _T("Довідник"), "snippet шпаргалка команда",
              lambda: (win.go("reference"), win.reference._snippet_from("")), icon="⌨", hidden_until_match=True),
        Entry(_T("Знайти пристрої в мережі"), _T("IoT і мережа"), "lan scan network devices сканер мережа ip mac",
              lambda: _scan_lan(win), icon="🔎", hidden_until_match=True),
    ]

    # ---- категорії налаштувань («Налаштування › Сповіщення»)
    from shell.settings_page import categories
    for key, _icon, title, desc in categories():
        entries.append(Entry(f"{_T('Налаштування')} › {title}", desc, f"settings налаштування {key} {desc}",
                             lambda k=key: win.open_settings(k), icon="⚙️", hidden_until_match=True))

    # ---- вкладки розділів («Інструменти › Калькулятори»)
    for key in win.pages:
        if key == "settings":                 # категорії налаштувань — вище
            continue
        title = BY_KEY.get(key, (None, key))[1]
        for idx, text in _section_tabs(win, key):
            entries.append(Entry(f"{title} › {_clean(text)}", _T("вкладка"), f"{text} {key} tab",
                                 lambda k=key, i=idx: _go_tab(win, k, i), icon=KEY_EMOJI.get(key, "▸"),
                                 hidden_until_match=True))

    if cur != "ssh":
        entries += ssh_entries

    # ---- Docker-контейнери поточної SSH-вкладки
    try:
        page = win.ssh._current_page()
        dp = getattr(page, "docker_panel", None) if page else None
        for c in (dp.conts if dp else []):
            def show(c=c, page=page, dp=dp):
                win.go("ssh")
                page.tab_widget.setCurrentIndex(3)
                dp._select(c.name)
                dp._on_selection()
            entries.append(Entry(_TF("Контейнер {0}", c.name), f"Docker · {c.state} · {c.image}",
                                 f"docker container контейнер {c.project} {c.service}", show, icon="🐳",
                                 hidden_until_match=True))
            entries.append(Entry(_TF("Перезапустити контейнер {0}", c.name), "Docker",
                                 "docker restart перезапустити", lambda c=c, dp=dp: dp.action("restart", c.name),
                                 icon="🔁", hidden_until_match=True))
    except Exception:
        pass

    # ---- Serial-порти
    try:
        from serial_tools.ports import list_serial_ports
        for p in list_serial_ports(include_virtual=False):
            desc = p.chip or p.product or p.description
            entries.append(Entry(_TF("Відкрити {0}", p.device), " · ".join(x for x in (_T("Serial-монітор"), desc) if x),
                                 f"serial uart port порт монітор {p.manufacturer} {p.family}",
                                 lambda d=p.device: win.open_serial(d), icon="📟"))
    except Exception:
        pass

    # ---- довідник
    try:
        icons = {"article": "📖", "snippet": "⌨", "note": "📝"}
        kinds = {"article": _T("стаття"), "snippet": _T("шпаргалка"), "note": _T("нотатка")}
        for title, cat, iid, kind in win.reference.search_entries():
            entries.append(Entry(title, f"{_T('Довідник')} · {kinds[kind]}" + (f" · {cat}" if cat else ""),
                                 f"{cat} {kind} довідник reference",
                                 lambda k=kind, i=iid: (win.go("reference"), win.reference.open_item(k, i)),
                                 icon=icons[kind], hidden_until_match=True))
    except Exception:
        pass

    # ---- Wake-on-LAN
    for d in settings.get("wol_targets") or []:
        entries.append(Entry(_TF("Розбудити {0}", d.get("name") or d.get("mac")), f"Wake-on-LAN · {d.get('mac')}",
                             "wake wol розбудити увімкнути", lambda d=d: _wake(win, d), icon="⏰",
                             hidden_until_match=True))
    return entries


def _scan_lan(win):
    win.go("iot")
    net = win.iot.net
    win.iot.tabs.setCurrentIndex(win.iot.tabs.indexOf(net.tab_scan))
    if not (net.sc_job and net.sc_job.isRunning()):
        net._scan_toggle()


def _wake(win, d):
    from iot import netutils as nu
    try:
        nu.wake(d["mac"])
        win.notifier.show_message("Wake-on-LAN", _TF("Magic packet → {0}", d.get("name") or d["mac"]), "success")
    except (OSError, ValueError) as e:
        win.notifier.show_message("Wake-on-LAN", str(e), "warn")
