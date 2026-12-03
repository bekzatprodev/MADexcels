"""Язык сообщений программы: русский (исходный), английский, кыргызский.

- Текст пишется по-русски внутри `_("…")`; подстановки — `_("совпало {n} из {m}", n=3, m=4)`.
- Строки, которые задаются при загрузке модуля (названия операций, подписи), помечаются `N_("…")`:
  они остаются русскими в коде и переводятся там, где показываются, — `_(OPS[x].title)`.
- Переводы — translations/<язык>.json («русский текст → перевод»); нет перевода — русский текст.
- Текущий язык — переменная контекста: веб ставит её на каждый запрос (cookie), командная строка —
  по ключу --lang или переменной окружения MADEXCELS_LANG.

Не переводятся данные: имена служебных столбцов, столбцы результата («период», «блок»),
листы «Знаний», словари распознавания (месяцы, «итого» и т. п.) — на них опираются сценарии.
ops/runtime.py тоже не переводится: он копируется в скрипты, которые работают без программы.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from pathlib import Path

LANGS = {"ru": "Русский", "en": "English", "ky": "Кыргызча"}
SHORT = {"ru": "RU", "en": "EN", "ky": "KY"}
DEFAULT = "ru"
FOLDER = Path(__file__).parent / "translations"


def _env_language() -> str:
    lang = os.environ.get("MADEXCELS_LANG", DEFAULT)
    return lang if lang in LANGS else DEFAULT


_LANG: ContextVar[str] = ContextVar("madexcels_lang", default=_env_language())  # noqa: B039 — строка неизменяема


@cache
def catalog(lang: str) -> dict[str, str]:
    p = FOLDER / f"{lang}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def get_language() -> str:
    return _LANG.get()


def set_language(lang: str) -> None:
    _LANG.set(lang if lang in LANGS else DEFAULT)


@contextmanager
def use_language(lang: str) -> Iterator[None]:
    token = _LANG.set(lang if lang in LANGS else DEFAULT)
    try:
        yield
    finally:
        _LANG.reset(token)


def translate(text: str) -> str:
    """Перевод без подстановок (для готовых подписей, например названий операций)."""
    lang = _LANG.get()
    return text if lang == DEFAULT else catalog(lang).get(text) or text


def _(text: str, /, **kw) -> str:
    """Перевод на текущий язык; подстановки — по именам, как в str.format."""
    s = translate(text)
    return s.format(**kw) if kw else s


def N_(text: str) -> str:
    """Пометка «перевести при показе»: строка остаётся русской, тест находит её для каталога."""
    return text


ALL_LABELS: list[Labels] = []


class Labels(dict):
    """Словарь подписей «код → русский текст», который отдаёт текст на текущем языке.

    `LEVEL_TEXT["error"]` → «ошибка» / «error» / «ката». `.values()` и `.items()` возвращают
    русский текст (ключи каталога) — по ним тест проверяет, что перевод есть.
    """

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        ALL_LABELS.append(self)

    def __getitem__(self, key):
        return translate(super().__getitem__(key))

    def get(self, key, default=None):
        return translate(super().__getitem__(key)) if key in self else default
