"""Інструмент перекладу.

    python i18n/extract.py              — звіт: скільки рядків _T/_TF у коді, скільки перекладено в en.json
    python i18n/extract.py --missing    — вивести неперекладені рядки (JSON {"рядок": ""}) для доповнення en.json
    python i18n/extract.py --prune      — прибрати з en.json рядки, яких уже немає в коді

Нові рядки інтерфейсу в коді пишіть так: _T("Текст") або _TF("Знайдено {0} пристроїв", n)."""
import ast
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP = {"build", "dist", "tests", "packaging", "i18n", "docs", "__pycache__"}
PLACEHOLDER = re.compile(r"\{[^{}]*\}|%[-+#0]*\d*(?:\.\d+)?[sdifxXr]")


def messages():
    """→ {рядок: [файл:рядок, …]} у порядку першої появи."""
    out = {}
    for r, ds, fs in os.walk(ROOT):
        ds[:] = sorted(d for d in ds if d not in SKIP and not d.startswith("."))
        for f in sorted(fs):
            if not f.endswith(".py"):
                continue
            p = os.path.join(r, f)
            rel = os.path.relpath(p, ROOT)
            tree = ast.parse(open(p, encoding="utf-8").read())
            for n in ast.walk(tree):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("_T", "_TF") \
                        and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                    out.setdefault(n.args[0].value, []).append(f"{rel}:{n.lineno}")
    return out


def placeholders(s):
    return sorted(PLACEHOLDER.findall(s.replace("{{", "").replace("}}", "")))


def check(catalog, msgs):
    """→ (неперекладені, з помилками плейсхолдерів)."""
    missing = [m for m in msgs if not catalog.get(m)]
    bad = [m for m in msgs if catalog.get(m) and placeholders(m) != placeholders(catalog[m])]
    return missing, bad


def main():
    msgs = messages()
    path = os.path.join(ROOT, "i18n", "en.json")
    cat = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    missing, bad = check(cat, msgs)
    if "--missing" in sys.argv:
        print(json.dumps({m: "" for m in missing}, ensure_ascii=False, indent=1))
        return
    if "--prune" in sys.argv:
        cat = {k: v for k, v in cat.items() if k in msgs}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cat, f, ensure_ascii=False, indent=1, sort_keys=True)
    print(f"рядків у коді: {len(msgs)}, перекладено: {len(msgs) - len(missing)}, "
          f"бракує: {len(missing)}, помилки плейсхолдерів: {len(bad)}")
    for m in bad[:20]:
        print("  плейсхолдери не збігаються:", repr(m), "→", repr(cat[m]))


if __name__ == "__main__":
    main()
