"""Язык веб-интерфейса: переводы полные, в шаблонах нет русского текста вне _(), все страницы открываются на всех языках."""

import ast
import json
import re
from pathlib import Path

import pytest

flask = pytest.importorskip("flask")

from helpers import bulletin, etalon  # noqa: E402

from madexcels.web import create_app, i18n  # noqa: E402

WEB = Path(i18n.__file__).parent
PKG = WEB.parent
CYR = re.compile(r"[А-Яа-яЁё]")
CALL = re.compile(r"""\b_\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""")
PLACEHOLDER = re.compile(r"\{[A-Za-z_]\w*(?:[!:][^{}]*)?\}")  # подстановки str.format
PSEUDO = re.compile(r"\{[^{}]*[А-Яа-яЁё][^{}]*\}")  # «{старое имя: новое}» — текст, а не подстановка
# русский текст, который не показывается как подпись: служебные проверки и имена файлов
ALLOWED = {"распознаны", "проверка_", "да"}
# не переводятся: копируется в скрипты (runtime, codegen) и сам переводчик
NOT_TRANSLATED = {"i18n.py", "runtime.py"}


def _py_keys(f: Path) -> list[str]:
    keys = []
    for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
        if (
            isinstance(n, ast.Call)
            and getattr(n.func, "id", "") in ("_", "N_", "gettext")
            and n.args
            and isinstance(n.args[0], ast.Constant)
            and isinstance(n.args[0].value, str)
        ):
            keys.append(n.args[0].value)
    return keys


def all_keys() -> list[str]:
    """Все строки для перевода: _()/N_() в коде и шаблонах, словари Labels, описания операций."""
    import importlib
    import pkgutil

    import madexcels
    from madexcels import i18n as core
    from madexcels.ops import registry

    for m in pkgutil.walk_packages(madexcels.__path__, "madexcels."):
        if not m.name.endswith("__main__"):
            importlib.import_module(m.name)
    keys = []
    for f in sorted(PKG.rglob("*.py")):
        if f.name not in NOT_TRANSLATED and "codegen" not in f.parts:
            keys += _py_keys(f)
    for f in sorted(WEB.glob("templates/*.html")):
        for m in CALL.finditer(f.read_text(encoding="utf-8")):
            keys.append((m.group(1) if m.group(1) is not None else m.group(2)).replace('\\"', '"').replace("\\'", "'"))
    for lab in core.ALL_LABELS:
        keys += list(dict.values(lab))
    for spec in registry.REGISTRY.values():
        if spec.group != "Словарь":  # свои операции пользователя не переводятся
            keys += [spec.title, spec.group] + [doc for doc, _req in spec.params.values()]
    keys += i18n.DYNAMIC
    return [k for k in dict.fromkeys(keys) if CYR.search(k)]


def _keys() -> list[str]:
    return all_keys()


@pytest.mark.parametrize("lang", [code for code in i18n.LANGS if code != i18n.DEFAULT])
def test_catalog_complete(lang):
    cat = json.loads((i18n.FOLDER / f"{lang}.json").read_text(encoding="utf-8"))
    keys = _keys()
    assert [k for k in keys if not cat.get(k)] == [], "нет перевода"
    assert [k for k in cat if k not in keys] == [], "лишние строки в каталоге — удалите их"
    for k, v in cat.items():
        if not PSEUDO.search(k):
            assert set(PLACEHOLDER.findall(v)) == set(PLACEHOLDER.findall(k)), (k, v)


def test_templates_have_no_untranslated_text():
    for f in WEB.glob("templates/*.html"):
        text = re.sub(r"\{#.*?#\}", "", CALL.sub("", f.read_text(encoding="utf-8")), flags=re.S)
        left = {w for w in re.findall(r"[А-Яа-яЁё][А-Яа-яЁё_]*", text)} - ALLOWED
        assert not left, f"{f.name}: русский текст вне _(): {sorted(left)[:10]}"


def test_translator_not_shadowed():
    """Переменная `_` в функции перекрывает переводчик: `x, _ = …` ломает `_("…")` ниже (TypeError).
    Внутри генераторов списков `_` своя и не мешает."""
    bad = []
    for f in PKG.rglob("*.py"):
        src = f.read_text(encoding="utf-8")
        if not re.search(r"^from \S*i18n import .*\b_\b", src, re.M):
            continue  # модуль не пользуется переводчиком
        tree = ast.parse(src)
        comps = {
            id(n)
            for c in ast.walk(tree)
            if isinstance(c, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp))
            for n in ast.walk(c)
        }
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                for n in ast.walk(fn):
                    if isinstance(n, ast.Name) and n.id == "_" and isinstance(n.ctx, ast.Store) and id(n) not in comps:
                        bad.append(f"{f.relative_to(PKG)}:{n.lineno}")
    assert not bad, f"переменная _ перекрывает переводчик: {sorted(set(bad))}"


def test_page_modules_translate_messages():
    """Строки с русским текстом в pages_*.py и state.py — только внутри _() (кроме служебных)."""
    for f in [*WEB.glob("pages_*.py"), WEB / "state.py"]:
        tree = ast.parse(f.read_text(encoding="utf-8"))
        inside = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_":
                inside |= {id(n) for n in ast.walk(node)}
            if isinstance(node, (ast.FunctionDef, ast.Module, ast.ClassDef)) and ast.get_docstring(node):
                inside.add(id(node.body[0].value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and CYR.search(node.value):
                if id(node) not in inside and not any(a in node.value for a in ALLOWED):
                    raise AssertionError(f"{f.name}:{node.lineno}: строка без перевода: {node.value!r}")


@pytest.fixture
def client(tmp_path):
    for d in ("raw", "examples", "tasks", "scenarios", "output", "logs"):
        (tmp_path / d).mkdir()
    prices = {m: {"А-1": 50.0 + m * 1.37, "ПТ": 60.0 + m * 0.91} for m in (1, 2, 3, 4)}
    bulletin(tmp_path / "raw" / "b.xlsx", prices)
    etalon(tmp_path / "examples" / "e.xlsx", prices)
    app = create_app(tmp_path)
    app.testing = True
    return app.test_client()


@pytest.mark.parametrize(
    "lang, words",
    [
        ("en", ["Tasks", "Apply choice", "Save scenario", "Run on the current files", "Checks before the run"]),
        ("ky", ["Тапшырмалар", "Тандоону колдонуу", "Сценарийди сактоо", "Учурдагы файлдарда иштетүү"]),
        ("ru", ["Задачи", "Применить выбор", "Сохранить сценарий", "Запустить на текущих файлах"]),
    ],
)
def test_all_pages_in_language(client, lang, words):
    r = client.get(f"/lang/{lang}", headers={"Referer": "http://localhost/dictionary"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/dictionary")
    client.post(
        "/tasks/new", data={"name": "demo", "etalon": "e.xlsx", "sources": ["b.xlsx"], "update_mode": "rebuild"}
    )
    pages = [client.get(u) for u in ("/", "/tasks/new", "/dictionary", "/task/demo")]
    client.post("/task/demo/save")
    pages += [client.get("/scenario/demo"), client.post("/scenario/demo/run")]
    assert all(p.status_code == 200 for p in pages), [p.status_code for p in pages]
    html = " ".join(p.get_data(as_text=True) for p in pages)
    assert f'<html lang="{lang}">' in html
    for w in words:
        assert w in html, w
    if lang != "ru":
        for ru in ("Применить выбор", "Проверки до запуска", "Новая задача"):
            assert ru not in html, ru


def test_unknown_language_ignored(client):
    client.get("/lang/xx")
    assert '<html lang="ru">' in client.get("/").get_data(as_text=True)


def test_command_line_language(capsys):
    from madexcels import cli
    from madexcels import i18n as core

    try:
        assert cli.main(["--lang", "en", "ops", "-v"]) == 0
        out = capsys.readouterr().out
        assert "Read tables from sheets" in out and "Running total" in out
        assert "Чтение таблиц с листов" not in out
        assert cli.main(["--lang", "ky", "ops"]) == 0
        assert "Барактардан таблицаларды окуу" in capsys.readouterr().out
    finally:
        core.set_language(core.DEFAULT)


def test_messages_follow_language():
    from madexcels import i18n as core
    from madexcels.runner.checks import LEVEL_TEXT

    with core.use_language("en"):
        assert LEVEL_TEXT["error"] == "error"
        assert core._("совпало {matched} из {total}", matched=3, total=4) == "matched 3 of 4"
    with core.use_language("ky"):
        assert LEVEL_TEXT["error"] == "ката"
    assert LEVEL_TEXT["error"] == "ошибка"


def test_script_always_russian():
    """Сгенерированный скрипт не зависит от языка программы."""
    from test_codegen import scenario

    from madexcels.codegen import generate_script
    from madexcels.i18n import use_language

    sc = scenario()
    strip = lambda t: re.sub(r"Сгенерирован программой .*", "", t)  # noqa: E731
    ru = strip(generate_script(sc))
    for lang in ("en", "ky"):
        with use_language(lang):
            assert strip(generate_script(sc)) == ru
