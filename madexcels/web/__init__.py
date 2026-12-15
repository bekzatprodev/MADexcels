"""Локальный веб-интерфейс (Flask): «Штаб» и два режима — сценарий по примерам
(задачи → источники → сценарий → запуск) и сценарий из кода пользователя.

Запуск:  python -m madexcels web          (откроется браузер, адрес http://127.0.0.1:5000)
В Jupyter:  from madexcels.web import run; run()

Сервер слушает только 127.0.0.1 и работает офлайн: ни шрифтов, ни скриптов
из интернета. Исходные файлы не изменяются; загрузка файлов не перезаписывает
существующие.

Устройство:
- i18n.py            — язык интерфейса (RU / EN / KY) из cookie; переводчик и переводы — madexcels/i18n.py, translations/;
- state.py           — пути, кэш долгих операций и общие помощники (WebState);
- pages_tasks.py     — «Задачи»: список, новая задача, загрузка файлов;
- pages_match.py     — «Источники»: гипотезы, выбор пользователя, сохранение сценария;
- pages_scenario.py  — «Сценарий» и «Запуск»;
- pages_dictionary.py — «Словарь»: знания о данных;
- pages_code.py      — «Из кода»: сценарии из кода пользователя (функция process(files), промпт для ИИ);
- templates/, static/ — шаблоны страниц и стили.
"""

from __future__ import annotations

import threading
import webbrowser
from pathlib import Path

from flask import Flask, redirect, request, url_for

from .. import i18n as core_i18n
from ..config import default_settings
from ..quality import KIND_TEXT
from ..verify import EXACT, MISMATCH, TOLERANCE
from . import i18n, pages_code, pages_dictionary, pages_info, pages_match, pages_scenario, pages_tasks
from .state import WebState, fmt


def create_app(root: str | Path | None = None) -> Flask:
    st = WebState(default_settings(root))
    app = Flask(__name__)
    app.secret_key = "madexcels-local"  # только для сообщений flash на локальной машине
    app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
    app.extensions["madexcels"] = st

    @app.context_processor
    def _globals():
        return {
            "fmt": fmt,
            "KIND_TEXT": KIND_TEXT,
            "EXACT": EXACT,
            "TOLERANCE": TOLERANCE,
            "MISMATCH": MISMATCH,
            "lang": i18n.current(),
            "LANGS": i18n.LANGS,
            "LANG_SHORT": i18n.SHORT,
        }

    app.jinja_env.globals["_"] = i18n.gettext

    @app.before_request
    def _language():
        core_i18n.set_language(i18n.from_request())

    @app.get("/lang/<code>")
    def set_lang(code: str):
        """Сменить язык интерфейса и вернуться на ту же страницу."""
        back = request.referrer if request.referrer and request.referrer.startswith(request.host_url) else None
        resp = redirect(back or url_for("index"))
        if code in i18n.LANGS:
            resp.set_cookie(i18n.COOKIE, code, max_age=365 * 24 * 3600, samesite="Lax")
        return resp

    for page in (pages_tasks, pages_match, pages_scenario, pages_dictionary, pages_code, pages_info):
        page.register(app, st)
    return app


def run(root: str | Path | None = None, port: int = 5000, open_browser: bool = True) -> None:
    app = create_app(root)
    url = f"http://127.0.0.1:{port}/"
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    print(f"MADexcels: {url}  (остановить — Ctrl+C)")
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)
