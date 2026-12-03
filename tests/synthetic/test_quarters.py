"""Кварталы: распознавание подписей, переход к кварталам, подписи результата как в эталоне."""

import subprocess
import sys

import numpy as np
import pandas as pd
import pytest
from helpers import write_rows as _write

from madexcels import knowledge as kn
from madexcels.codegen import save_scenario
from madexcels.matcher import match_task
from madexcels.model import ExamplePair, Task
from madexcels.ops import runtime as rt
from madexcels.synth.draft import build_draft
from madexcels.synth.search import derive_period_format


@pytest.mark.parametrize(
    "text,exp",
    [
        ("I кв. 2025", (2025, 1)),
        ("2 квартал 2024 г.", (2024, 2)),
        ("IV квартал", (None, 4)),
        ("Q3 2025", (2025, 3)),
        ("2025Q1", (2025, 1)),
        ("2025-Q4", (2025, 4)),
        ("1-й кв.", (None, 1)),
        ("III чейрек 2023", (2023, 3)),
        ("2nd quarter 2020", (2020, 2)),
        ("III кв.*", (None, 3)),
        ("Январь 2025", None),
        ("2025", None),
        ("Итого", None),
        ("цена за 1 кв. м", None),
        ("2 кв.м", None),
    ],
)
def test_find_quarter(text, exp):
    assert rt.find_quarter_parts(text) == exp


def test_labels_and_format():
    got = rt.periods_from_labels(["I кв. 2024", "II кв.", "III кв.", "IV кв.", "I кв.", "Примечание"])
    assert [None if pd.isna(x) else x.strftime("%Y-%m") for x in got] == [
        "2024-01",
        "2024-04",
        "2024-07",
        "2024-10",
        "2025-01",
        None,
    ]
    assert derive_period_format(["I кв. 2025", "II кв. 2025"], ["2025-Q1", "2025-Q2"]) == "{qr} кв. {y}"
    assert derive_period_format(["2025 Q1", "2025 Q2"], ["2025-Q1", "2025-Q2"]) == "{y} Q{q}"
    assert derive_period_format(["1 квартал", "2 квартал"], ["2025-Q1", "2025-Q2"]) == "{q} квартал"
    assert derive_period_format(["I кв.", "что-то"], ["2025-Q1", "2025-Q2"]) is None


def _project(tmp_path, raw_rows, et_rows):
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    _write(tmp_path / "raw/s.xlsx", raw_rows)
    _write(tmp_path / "examples/e.xlsx", et_rows)
    return Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/s.xlsx"])])


def _solve(task, tmp_path):
    d = build_draft(match_task(task, tmp_path), tmp_path, search_time=30)
    assert d.ok, (d.reason, d.attempts)
    return d


def _script_ok(d, tmp_path):
    sc = d.scenario
    for k, e in sc.params.items():
        if isinstance(e, dict) and e.get("kind") == "path":
            e["value"] = str(tmp_path / "out.xlsx") if k == "OUTPUT" else str(tmp_path / e["value"])
    _, py = save_scenario(sc, tmp_path / "scenarios")
    subprocess.run([sys.executable, "-I", str(py)], check=True, cwd=tmp_path, capture_output=True)
    return pd.read_excel(tmp_path / "out.xlsx")


def test_monthly_to_quarter_sums_with_roman_labels(tmp_path):
    months = pd.date_range("2024-01-01", "2025-12-01", freq="MS")
    vals = [float(10 + i * 3 % 7) for i in range(len(months))]
    raw = [["Дата", "Продажи"]] + [[d, v] for d, v in zip(months, vals)]
    s = pd.Series(vals, index=months).groupby(months.to_period("Q")).sum()
    roman = {1: "I", 2: "II", 3: "III", 4: "IV"}
    et = [["Квартал", "Продажи за квартал"]] + [[f"{roman[p.quarter]} кв. {p.year}", v] for p, v in s.items()]
    task = _project(tmp_path, raw, et)
    rep = match_task(task, tmp_path)
    assert rep.target.granularity == "quarter"
    assert rep.columns["Продажи за квартал"].hypotheses[0].method == "aggregate"
    d = _solve(task, tmp_path)
    ops = [x.op for x in d.scenario.steps]
    assert "resample_period" in ops and "format_period" in ops
    got = _script_ok(d, tmp_path)
    assert got.iloc[:, 0].tolist()[:2] == ["I кв. 2024", "II кв. 2024"]


def test_daily_to_year_and_quarter_number(tmp_path):
    rng = np.random.default_rng(1)
    days = pd.date_range("2024-01-01", "2024-12-31", freq="D")
    v = np.round(rng.uniform(80, 90, len(days)), 2)
    raw = [["Дата", "Курс"]] + [[d, float(x)] for d, x in zip(days, v)]
    last = pd.Series(v, index=days).groupby(days.to_period("Q")).last()
    et = [["Год", "Квартал", "На конец квартала"]] + [[p.year, p.quarter, float(x)] for p, x in last.items()]
    d = _solve(_project(tmp_path, raw, et), tmp_path)
    steps = {x.op: x for x in d.scenario.steps}
    assert steps["add_period_columns"].params.get("quarter") or any(
        x.op == "add_period_columns" and x.params.get("quarter") for x in d.scenario.steps
    )


def test_bulletin_with_quarters_in_rows(tmp_path):
    rows = [["Таблица 5 (млн ед.)"], [], [None, "Показатель", "Показатель"], [None, "Доходы", "Расходы"]]
    labels = ["I кв. 2024", "II кв.", "III кв.", "IV кв.", "I кв. 2025", "II кв."]
    for i, lab in enumerate(labels):
        rows.append([lab, 1000.0 + 37 * i, 800.0 + 11 * i])
    rows.append(["* предварительные данные"])
    et = [["Период", "Доходы, млрд"]] + [[f"{2024 + i // 4} Q{i % 4 + 1}", (1000.0 + 37 * i) / 1000] for i in range(6)]
    d = _solve(_project(tmp_path, rows, et), tmp_path)
    got = _script_ok(d, tmp_path)
    assert got.iloc[:, 0].tolist() == [r[0] for r in et[1:]]


def test_own_quarter_names_from_knowledge(tmp_path):
    before = kn.CURRENT
    try:
        kn.apply(kn.parse_rows({"Кварталы": [["первый квартал", 1], ["второй квартал", 2], ["Плохой", 7]]}))
        assert rt.find_quarter_parts("Первый квартал 2025 г.") == (2025, 1)
        assert any("от 1 до 4" in e for e in kn.CURRENT.errors)
        assert "QUARTER_WORDS.update" in kn.script_lines()
    finally:
        kn.apply(before)
