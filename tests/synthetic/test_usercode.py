"""Сценарии из кода: проверка кода, запуск process(files), промпт для ИИ, скрипт, веб и командная строка."""

import json
import subprocess
import sys

import pandas as pd
import pytest

from madexcels import usercode as uc
from madexcels.config import Paths

CODE = """
def process(files):
    df = pd.read_excel(files["sales"])
    print("строк:", len(df))
    return df.groupby("Регион", as_index=False)["Сумма"].sum()
"""


@pytest.fixture
def root(tmp_path):
    for d in ("raw", "examples", "output", "logs"):
        (tmp_path / d).mkdir()
    pd.DataFrame({"Регион": ["Север", "Юг", "Север"], "Сумма": [1.0, 2.0, 3.0]}).to_excel(
        tmp_path / "raw" / "продажи.xlsx", index=False
    )
    pd.DataFrame({"Регион": ["Юг"], "Сумма": [10.0]}).to_excel(tmp_path / "raw" / "new.xlsx", index=False)
    return tmp_path


def scenario(code=CODE):
    return uc.CodeScenario(
        name="sales",
        title="Продажи",
        goal="Сумма по регионам",
        code=code,
        inputs=[uc.InputFile("sales", "raw/продажи.xlsx")],
    )


def test_check_code():
    assert uc.check_code(CODE) == []
    assert "строке 1" in uc.check_code("def process(files)\n    return 1")[0]
    assert "process(files)" in uc.check_code("def main(files):\n    pass")[0]
    assert uc.check_code("def process():\n    pass")


def test_default_key():
    assert uc.default_key("Sales 2025.xlsx", set()) == "sales_2025"
    assert uc.default_key("продажи.xlsx", set()) == "file"
    assert uc.default_key("продажи.xlsx", {"file"}) == "file2"
    assert uc.default_key("a.xlsx", {"a", "a2"}) == "a3"


def test_run_and_save(root):
    sc = scenario()
    run = uc.run_code(sc, root)
    assert run.ok, run.error
    df = run.sheets[uc.RESULT_SHEET]
    assert df.set_index("Регион")["Сумма"].to_dict() == {"Север": 4.0, "Юг": 2.0}
    assert "строк: 3" in run.stdout
    uc.save_run(run, sc, Paths(root))
    out = pd.read_excel(root / "output" / run.output, sheet_name=None)
    assert list(out) == [uc.RESULT_SHEET] and len(out[uc.RESULT_SHEET]) == 2
    log = json.loads((root / "logs" / run.log).read_text(encoding="utf-8"))
    assert log["успешно"] and log["файлы"]["sales"]["путь"] == "raw/продажи.xlsx" and "sha256" in log["файлы"]["sales"]
    assert not (root / "raw" / "продажи.xlsx").read_bytes() == b""  # исходник на месте


def test_override_input_and_sheets(root):
    code = "def process(files):\n    df = pd.read_excel(files['sales'])\n    return {'a/b': df, 'b': df['Сумма']}\n"
    run = uc.run_code(scenario(code), root, {"sales": "raw/new.xlsx", "unknown": "x"})
    assert run.ok, run.error
    assert run.files == {"sales": "raw/new.xlsx"}
    assert list(run.sheets) == ["a_b", "b"] and run.sheets["a_b"]["Сумма"].tolist() == [10.0]


def test_errors_are_readable(root):
    run = uc.run_code(scenario("def process(files):\n    x = 1\n    return x / 0\n"), root)
    assert not run.ok and "строка 3" in run.error and "ZeroDivisionError" in run.error
    assert "madexcels" not in run.error  # трассировка только по коду пользователя
    run = uc.run_code(scenario("def process(files):\n    return 42\n"), root)
    assert not run.ok and "int" in run.error
    sc = scenario()
    sc.inputs = [uc.InputFile("sales", "raw/нет.xlsx")]
    run = uc.run_code(sc, root)
    assert not run.ok and "raw/нет.xlsx" in run.error
    uc.save_run(run, sc, Paths(root))
    assert run.output is None and run.log


def test_prompt(root):
    text = uc.ai_prompt(scenario(), root, rows=5)
    assert 'files["sales"]' in text and "process(files)" in text and "# input sales: продажи.xlsx" in text
    assert "Север" in text and "Регион" in text  # первые строки файла
    assert "ТЕКУЩИЙ КОД" in text
    assert text.rstrip().endswith("Сумма по регионам")  # задача — в конце, пользователь дописывает её там
    text0 = uc.ai_prompt(scenario(uc.TEMPLATE), root, rows=0)
    assert "Север" not in text0 and "ТЕКУЩИЙ КОД" not in text0 and "строк ×" in text0


ANSWER = """Вот код:

```python
# name: Sales Summary
# title: Продажи по регионам
# input sales: продажи.xlsx
def process(files):
    df = pd.read_excel(files["sales"])
    return df.groupby("Регион", as_index=False)["Сумма"].sum()
```

Если нужно что-то ещё — пишите.
"""


def test_parse_answer():
    files = ["raw/продажи.xlsx", "raw/new.xlsx"]
    a = uc.parse_answer(ANSWER, files)
    assert a.problems == [] and a.name == "sales_summary" and a.title == "Продажи по регионам"
    assert a.inputs == [uc.InputFile("sales", "raw/продажи.xlsx")]
    assert a.code.startswith("# name:") and "Если нужно" not in a.code
    # без шапки: ключи из кода становятся входами без файла — файл выбирают на странице задачи
    bare = "def process(files):\n    a = pd.read_excel(files['x'])\n    b = pd.read_excel(files['y'])\n    return a\n"
    a = uc.parse_answer(bare, files)
    assert a.problems == [] and a.name == "script"
    assert a.inputs == [uc.InputFile("x", ""), uc.InputFile("y", "")]
    # файла из шапки ещё нет — запоминается как raw/<имя>, задача всё равно сохраняется
    a = uc.parse_answer("# input s: C:/docs/нет.xlsx\ndef process(files):\n    return files\n", files)
    assert a.problems == [] and a.inputs == [uc.InputFile("s", "raw/нет.xlsx")]
    assert uc.parse_answer("просто текст", files).problems


def test_save_load_and_standalone_script(root):
    sc = scenario()
    p = uc.scenario_path(Paths(root), "sales")
    sc.save(p)
    back = uc.CodeScenario.load(p)
    assert back.code == CODE and back.inputs == sc.inputs and back.created
    script = root / "custom" / "sales.py"
    script.write_text(uc.standalone_script(sc), encoding="utf-8")
    r = subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    outs = list((root / "custom").glob("sales_*.xlsx"))
    assert len(outs) == 1 and len(pd.read_excel(outs[0])) == 2


# ---------------------------------------------------------------------------
# Веб и командная строка
# ---------------------------------------------------------------------------

flask = pytest.importorskip("flask")


@pytest.fixture
def client(root):
    from madexcels.web import create_app

    app = create_app(root)
    app.testing = True
    return app.test_client()


def test_web_flow(client, root):
    html = client.get("/").get_data(as_text=True)
    assert "Задач пока нет" in html and "Как создать задачу из кода ИИ" in html

    html = client.get("/code").get_data(as_text=True)
    assert "# input sales:" in html and "прикреплены к этому сообщению" in html and 'type="file"' not in html

    r = client.post("/code", data={"answer": ""})
    assert r.status_code == 400
    r = client.post("/code", data={"answer": ANSWER}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "готово" in html and "Север" in html, html[:3000]
    assert "Править код" in html and "Скачать .py" not in html
    sc = uc.CodeScenario.load(root / "custom" / "sales_summary.json")
    assert sc.title == "Продажи по регионам" and sc.inputs == [uc.InputFile("sales", "raw/продажи.xlsx")]
    assert (root / "custom" / "sales_summary.py").exists()
    assert len(list((root / "output").glob("sales_summary_v1_*.xlsx"))) == 1
    client.post("/code", data={"answer": ANSWER})  # то же имя — новая задача, старая не затёрта
    assert (root / "custom" / "sales_summary_2.json").exists()

    html = client.get("/").get_data(as_text=True)
    assert "Продажи по регионам" in html and "Задач пока нет" not in html and "создана" in html

    # ответ без шапки: задача сохраняется, но не запускается, пока не выбран файл
    bare = "def process(files):\n    return pd.read_excel(files['data'])\n"
    r = client.post("/code", data={"answer": bare}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "Не хватает файлов для входов: data" in html and "готово" not in html

    r = client.post(
        "/code/sales_summary/save",
        data={
            "code": "def process(files):\n    return 1/0\n",
            "key": ["sales"],
            "file": ["raw/new.xlsx"],
            "then": "run",
        },
    )
    html = r.get_data(as_text=True)
    assert "ZeroDivisionError" in html and "Исправить с помощью ИИ" in html
    sc = uc.CodeScenario.load(root / "custom" / "sales_summary.json")
    assert sc.version == 2 and sc.inputs[0].file == "raw/new.xlsx"
    html = client.get("/code/sales_summary/edit").get_data(as_text=True)
    assert "ZeroDivisionError" in html and "Код упал с ошибкой" in html and "return 1/0" in html

    assert client.get("/code/sales_summary/download/py").get_data(as_text=True).startswith('"""Продажи')
    assert client.get("/code/sales_summary/download/zip").status_code == 404
    assert client.get("/code/..%2Fx").status_code == 404

    r = client.post("/code/sales_summary/delete")
    assert r.status_code == 302 and not (root / "custom" / "sales_summary.json").exists()


def test_guide_and_about_pages(client):
    for u in ("/guide", "/guide/code", "/guide/examples", "/guide/dictionary", "/about"):
        assert client.get(u).status_code == 200, u
    assert client.get("/guide/nope").status_code == 404
    html = client.get("/guide").get_data(as_text=True)
    assert "Сохранить как PDF" in html and "Что такое словарь" in html
    assert "Как работает сценарий по примерам" in client.get("/tasks/new").get_data(as_text=True)
    assert "Что такое словарь" in client.get("/dictionary").get_data(as_text=True)
    assert "лицензия MIT" in client.get("/about").get_data(as_text=True)


def test_web_code_pages_in_english(client):
    from madexcels import i18n as core

    try:
        client.get("/lang/en")
        client.post("/code", data={"answer": ANSWER})
        pages = [client.get(u) for u in ("/", "/code", "/code/sales_summary", "/code/sales_summary/edit", "/about")]
        assert all(p.status_code == 200 for p in pages)
        html = " ".join(p.get_data(as_text=True) for p in pages)
        for w in (
            "My tasks",
            "From code",
            "AI prompt",
            "AI answer",
            "Save and run",
            "Write a Python function process(files)",
            "Edit code",
            "About",
        ):
            assert w in html, w
        for ru in ("Мои задачи", "Промпт для ИИ", "Сохранить и запустить"):
            assert ru not in html, ru
    finally:
        core.set_language(core.DEFAULT)  # язык запроса остаётся в потоке теста


def test_cli(root, capsys):
    from madexcels import cli

    sc = scenario()
    sc.save(uc.scenario_path(Paths(root), "sales"))
    assert cli.main(["--root", str(root), "code", "list"]) == 0
    assert "sales" in capsys.readouterr().out
    assert cli.main(["--root", str(root), "code", "prompt", "sales", "--rows", "2"]) == 0
    assert "Север" in capsys.readouterr().out
    assert cli.main(["--root", str(root), "code", "run", "sales", "--input", "sales=raw/new.xlsx", "--rows", "5"]) == 0
    out = capsys.readouterr().out
    assert "Юг" in out and "output/sales_v1_" in out
    assert cli.main(["--root", str(root), "code", "run", "sales", "--input", "bad"]) == 2
    assert cli.main(["--root", str(root), "code", "run", "nope"]) == 1
