"""Сгенерированный скрипт работает сам по себе и даёт тот же результат, что и программа."""

import subprocess
import sys

import openpyxl
import pandas as pd
import pytest

from madexcels.codegen import generate_script, save_scenario
from madexcels.model import Scenario, Step
from madexcels.ops.engine import run_scenario


@pytest.fixture
def project(tmp_path):
    """Мини-проект: raw/ с файлом из двух листов-лет."""
    (tmp_path / "raw").mkdir()
    wb = openpyxl.Workbook()
    del wb["Sheet"]
    for year, vals in ((2024, [1.0, 2.0, 3.0]), (2025, [4.0, 6.0, 8.0])):
        ws = wb.create_sheet(str(year))
        ws.append(["дата*", "10 BEF", "Регион", "Сумма"])
        for i, v in enumerate(vals):
            ws.append(
                [
                    pd.Timestamp(year, i + 1, 15).to_pydatetime(),
                    v * 10,
                    "С" if i % 2 else "Ю",
                    f"{v:.1f}".replace(".", ","),
                ]
            )
        ws.append(["* - примечание"])
    wb.save(tmp_path / "raw" / "data.xlsx")
    return tmp_path


def scenario() -> Scenario:
    return Scenario(
        name="demo",
        title="Проверка: годовые суммы по регионам",
        params={
            "SRC": {"value": "raw/data.xlsx", "kind": "path", "comment": "источник"},
            "OUTPUT": {"value": "output/demo.xlsx", "kind": "path"},
            "MIN_YEAR": {"value": 2024},
        },
        steps=[
            Step(
                "load_sheets",
                "raw",
                [],
                {
                    "file": {"$param": "SRC"},
                    "sheet_pattern": r"^\d{4}$",
                    "columns": {"дата": "дата", "10 BEF": "10 BEF", "Регион": "регион", "Сумма": "сумма"},
                    "dates": ["дата"],
                    "dropna": ["дата"],
                },
                "проверка чтения",
            ),
            Step("split_multiplier_columns", "unit", ["raw"], {}),
            Step("add_period_columns", "yr", ["unit"], {"period": "дата", "month": None}),
            Step("filter_rows", "flt", ["yr"], {"column": "год", "cond": "ge", "value": {"$param": "MIN_YEAR"}}),
            Step(
                "group_aggregate",
                "agg",
                ["flt"],
                {"by": ["год", "регион"], "aggs": {"сумма": ["сумма", "sum"], "BEF": ["BEF", "mean"]}},
            ),
            Step("share_of_total", "share", ["agg"], {"column": "сумма", "out": "доля", "by": "год", "percent": True}),
            Step("round_values", "res", ["share"], {"columns": ["доля"], "digits": 2}),
        ],
    )


def test_engine_result(project):
    res = run_scenario(scenario(), project).result
    assert res["сумма"].tolist() == [4.0, 2.0, 12.0, 6.0]
    assert res["BEF"].tolist() == [2.0, 2.0, 6.0, 6.0]
    assert res["доля"].tolist() == [66.67, 33.33, 66.67, 33.33]
    # month=None задано явно: столбца месяца нет
    yr = run_scenario(scenario(), project, stop_after=3).tables["yr"]
    assert "месяц" not in yr.columns


def test_script_is_standalone_and_equivalent(project, tmp_path):
    sc = scenario()
    _, py = save_scenario(sc, project / "scenarios")
    text = py.read_text(encoding="utf-8")
    assert "madexcels" not in text.split('"""', 2)[2]  # не импортирует программу
    assert "def load()" in text and "def transform(" in text and "def save(" in text
    assert "# Шаг 5." in text and "Почему: проверка чтения" in text

    # запускаем в «чистом» Python из чужой папки
    subprocess.run(
        [sys.executable, "-I", "-W", "error::SyntaxWarning", str(py)], check=True, cwd=tmp_path, capture_output=True
    )
    got = pd.read_excel(project / "output" / "demo.xlsx")
    want = run_scenario(sc, project).result
    pd.testing.assert_frame_equal(got.reset_index(drop=True), want.reset_index(drop=True), check_dtype=False)


def test_params_are_editable_in_script(project):
    text = generate_script(scenario())
    assert "MIN_YEAR = 2024" in text
    assert "SRC = BASE / 'raw/data.xlsx'  # источник" in text


def test_scenario_json_roundtrip(tmp_path):
    sc = scenario()
    sc.save(tmp_path / "s.json")
    back = Scenario.load(tmp_path / "s.json")
    assert back.steps[0].params["file"] == {"$param": "SRC"}
    assert (
        generate_script(back).split("Сгенерирован")[1].split("\n", 1)[1]
        == generate_script(sc).split("Сгенерирован")[1].split("\n", 1)[1]
    )
