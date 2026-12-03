"""Пользовательский словарь dictionary/*.py: загрузка, самопроверка, перебор, скрипт."""

import subprocess
import sys

import pandas as pd
from helpers import write_frame as _write

from madexcels.codegen import save_scenario
from madexcels.dictionary import LOAD_ERRORS, PLUGINS, check_example, load_dictionary
from madexcels.matcher import match_task
from madexcels.model import ExamplePair, Task
from madexcels.ops import registry
from madexcels.synth.draft import build_draft


def test_sample_pattern_loaded_and_example_ok():
    assert "sum_columns" in PLUGINS and "sum_columns" in registry.REGISTRY
    assert check_example(PLUGINS["sum_columns"])[0]


def test_search_uses_dictionary_and_script_runs(tmp_path):
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    src = pd.DataFrame(
        {
            "Регион": ["Север", "Юг", "Запад", "Восток"],
            "Зерно": [12.5, 30.0, 7.25, 9.0],
            "Овощи": [3.0, 8.5, 1.75, 2.0],
            "Фрукты": [1.0, 4.0, 0.5, 6.0],
        }
    )
    et = pd.DataFrame({"Регион": src["Регион"], "Всего": src["Зерно"] + src["Овощи"] + src["Фрукты"]})
    _write(tmp_path / "raw/s.xlsx", src)
    _write(tmp_path / "examples/e.xlsx", et)
    task = Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/s.xlsx"])])
    d = build_draft(match_task(task, tmp_path), tmp_path, search_time=30)
    assert d.ok, (d.reason, d.attempts)
    assert "sum_columns" in [s.op for s in d.scenario.steps]

    sc = d.scenario
    for k, e in sc.params.items():
        if isinstance(e, dict) and e.get("kind") == "path":
            e["value"] = str(tmp_path / "out.xlsx") if k == "OUTPUT" else str(tmp_path / e["value"])
    _, py = save_scenario(sc, tmp_path / "scenarios")
    text = py.read_text(encoding="utf-8")
    assert (
        "def sum_columns(" in text
        and "@operation" not in text
        and "madexcels" not in text.split("def ")[0].split("import")[-1]
    )
    subprocess.run([sys.executable, "-I", str(py)], check=True, cwd=tmp_path, capture_output=True)
    got = pd.read_excel(tmp_path / "out.xlsx")
    assert got.iloc[:, 1].tolist() == et["Всего"].tolist()


def test_broken_and_wrong_patterns_are_reported(tmp_path):
    (tmp_path / "broken.py").write_text("this is not python", encoding="utf-8")
    (tmp_path / "wrong.py").write_text(
        "from madexcels.dictionary import operation\n"
        "@operation(title='Неверный пример', params={'k': 'множитель'},\n"
        "           example=dict(table={'x': [1.0]}, params={'k': 2}, expect={'x': [5.0]}))\n"
        "def wrong_example_op(df, k=1):\n"
        "    return df.copy()\n",
        encoding="utf-8",
    )
    added = load_dictionary(tmp_path)
    assert added == ["wrong_example_op"]
    assert any("broken.py" in e for e in LOAD_ERRORS)
    ok, msg = check_example(PLUGINS["wrong_example_op"])
    assert not ok and "ожидалось 5.0" in msg
