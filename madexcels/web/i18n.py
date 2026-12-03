"""Язык веб-интерфейса: кнопка RU / EN / KY в шапке, выбор — в cookie браузера.

Переводчик общий для всей программы — madexcels/i18n.py, переводы — madexcels/translations/.
Здесь только: язык из cookie на каждый запрос и `_()` для шаблонов, который возвращает Markup
(текст каталога доверенный и может содержать <b>, подстановки экранируются).
"""

from __future__ import annotations

from flask import request
from markupsafe import Markup

from .. import i18n as core
from .. import knowledge as kn
from ..quality import KIND_TEXT
from ..runner.checks import LEVEL_TEXT

LANGS, SHORT, DEFAULT = core.LANGS, core.SHORT, core.DEFAULT
COOKIE = "lang"
FOLDER = core.FOLDER

# Тексты из модулей ниже веба, которые страницы переводят при показе (ключи — сами тексты)
DYNAMIC = [
    *LEVEL_TEXT.values(),
    *KIND_TEXT.values(),
    *kn.SHEETS,
    *{c for cols in kn.SHEETS.values() for c in cols},
    *kn.HELP.values(),
]


def from_request() -> str:
    lang = request.cookies.get(COOKIE, DEFAULT)
    return lang if lang in LANGS else DEFAULT


def current() -> str:
    return core.get_language()


def gettext(text: str, /, **kw) -> Markup:
    s = core.translate(text)
    return Markup(s).format(**kw) if kw else Markup(s)
