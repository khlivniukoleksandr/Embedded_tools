"""Пункти меню без емодзі: провідний емодзі в тексті (ключі перекладу лишаються старими) замінюється
Fluent-іконкою в кольорі поточної теми. Меню будуються щоразу перед показом, тож колір завжди актуальний."""

import re

from PyQt6.QtGui import QAction
from qfluentwidgets import FluentIcon as FIF

# провідний емодзі → іконка; невідомий емодзі просто прибирається
EMOJI_ICONS = {
    "🔌": FIF.LINK,
    "✏": FIF.EDIT,
    "📈": FIF.PIE_SINGLE,
    "⭐": FIF.HEART,
    "☆": FIF.HEART,
    "📄": FIF.DOCUMENT,
    "📁": FIF.FOLDER,
    "📂": FIF.FOLDER,
    "🗑": FIF.DELETE,
    "🛠": FIF.SETTING,
    "➕": FIF.ADD,
    "🔎": FIF.SEARCH,
    "⬇": FIF.DOWNLOAD,
    "⬆": FIF.UP,
    "📝": FIF.EDIT,
    "⌨": FIF.COMMAND_PROMPT,
    "📋": FIF.COPY,
    "🔐": FIF.CERTIFICATE,
    "▶": FIF.PLAY,
    "⏹": FIF.PAUSE,
    "🔄": FIF.SYNC,
    "♻": FIF.SYNC,
    "📜": FIF.HISTORY,
    "🚀": FIF.PLAY,
    "⚙": FIF.SETTING,
    "🧩": FIF.APPLICATION,
    "📟": FIF.CONNECT,
    "🌐": FIF.GLOBE,
    "📊": FIF.TILES,
    "🗂": FIF.FOLDER,
    "🐳": FIF.APPLICATION,
    "💾": FIF.SAVE,
    "🔁": FIF.SYNC,
    "⏻": FIF.POWER_BUTTON,
    "📦": FIF.ZIP_FOLDER,
    "🧹": FIF.BROOM,
    "🔍": FIF.SEARCH,
    "💿": FIF.ALBUM,
    "🖥": FIF.COMMAND_PROMPT,
    "＋": FIF.ADD,
    "⏸": FIF.PAUSE,
    "📥": FIF.DOWNLOAD,
    "📤": FIF.SHARE,
    "🧪": FIF.DEVELOPER_TOOLS,
    "📨": FIF.SEND,
    "📌": FIF.PIN,
    "🔑": FIF.FINGERPRINT,
    "✅": FIF.ACCEPT,
    "🚫": FIF.CANCEL,
    "⛔": FIF.CANCEL,
    "✔": FIF.ACCEPT,
    "🧯": FIF.BROOM,
    "↺": FIF.SYNC,
    "🧙": FIF.ROBOT,
    "ℹ": FIF.INFO,
    "📶": FIF.WIFI,
    "🏷": FIF.TAG,
    "🕘": FIF.HISTORY,
    "🕒": FIF.HISTORY,
}
# «ℹ» Unicode вважає літерою (\w), тому його перелічено явно
_LEAD = re.compile(r"^(?:ℹ|[^\w«(\[/.<])+")


def split_emoji(text):
    """«🔌 Підключитись» → (FluentIcon | None, «Підключитись»); текст без емодзі повертається як є."""
    match = _LEAD.match(text or "")
    if not match:
        return None, text
    lead = match.group(0).replace("\ufe0f", "").strip()
    icon = next(
        (ic for emoji, ic in EMOJI_ICONS.items() if lead.startswith(emoji)), None
    )
    rest = text[match.end() :].strip()
    return icon, rest or text


def plain(text):
    """Текст без провідного емодзі та хвостової стрілки «▾»."""
    return split_emoji(text)[1].removesuffix("▾").strip()


def menu_action(text, parent, slot=None):
    """QAction для QMenu: текст без емодзі, іконка — відповідна Fluent-іконка (якщо відома)."""
    icon, rest = split_emoji(text)
    action = QAction(rest, parent)
    if icon is not None:
        action.setIcon(icon.icon())
    if slot is not None:
        action.triggered.connect(slot)
    return action


def icon_button(text, cls=None, tip=""):
    """Кнопка qfluentwidgets із тексту виду «🔄 Оновити»: емодзі → Fluent-іконка, текст без нього.
    cls — клас кнопки (за замовчуванням PushButton)."""
    from qfluentwidgets import PushButton

    cls = cls or PushButton
    icon, rest = split_emoji(text)
    button = cls(icon, rest) if icon is not None else cls(rest)
    if tip:
        button.setToolTip(tip)
    return button
