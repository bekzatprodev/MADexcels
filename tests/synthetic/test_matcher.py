"""Сопоставление и черновик сценария на искусственных примерах."""

import numpy as np
import openpyxl
import pandas as pd
import pytest
from helpers import MONTHS  # noqa: F401  (нужен тестам ниже)
from helpers import bulletin as _bulletin
from helpers import etalon as _etalon

from madexcels.matcher import match_task
from madexcels.matcher.formulas import relative
from madexcels.model import ExamplePair, Task
from madexcels.synth.draft import build_draft


@pytest.fixture
def bulletin_project(tmp_path):
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    prices = {m: {"А-1": 50.0 + m * 1.37, "ПТ": 60.0 + m * 0.91} for m in (1, 2, 3, 4)}
    _bulletin(tmp_path / "raw" / "b.xlsx", prices)
    # эталон — только с февраля
    _etalon(tmp_path / "examples" / "e.xlsx", {m: v for m, v in prices.items() if m >= 2})
    task = Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/b.xlsx"])])
    return tmp_path, task


def test_bulletin_rule_and_draft(bulletin_project):
    root, task = bulletin_project
    rep = match_task(task, root)
    for col in ("А-1", "ПТ"):
        best = rep.columns[col].best
        assert best.method == "exact" and best.coverage == 1.0
    assert rep.labeled is not None
    assert rep.labeled.blocks == {"А-1": "А-1", "ПТ": "Прочие товары"} or rep.labeled.blocks["А-1"] == "А-1"
    assert rep.labeled.row_contains == "Республика"
    d = build_draft(rep)
    assert d.ok, (d.reason, d.comparison and d.comparison.mismatches)
    assert d.scenario.params["PERIOD_FROM"]["value"] == "2025-02-01"


def test_name_hypothesis_needs_confirmation_when_values_fail(tmp_path):
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    _bulletin(tmp_path / "raw" / "b.xlsx", {1: {"А-1": 51.0, "ПТ": 61.0}, 2: {"А-1": 52.0, "ПТ": 62.0}})
    # значения эталона нигде не встречаются
    _etalon(tmp_path / "examples" / "e.xlsx", {1: {"А-1": 12.345, "ПТ": 1.0}, 2: {"А-1": 23.456, "ПТ": 2.0}})
    rep = match_task(Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/b.xlsx"])]), tmp_path)
    h = rep.columns["А-1"].hypotheses
    assert h and all(x.method == "name" and x.needs_confirmation for x in h)
    assert "Товар марки А-1" in h[0].explanation
    assert build_draft(rep).scenario is None


def _rates_project(tmp_path, with_rounding=True):
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    rng = np.random.default_rng(7)
    # курс «действует с даты»: меняется не каждый день
    dates = pd.date_range("2024-01-03", "2024-04-20", freq="3D")
    vals = np.round(80 + np.cumsum(rng.normal(0, 0.3, len(dates))), 4)
    wb = openpyxl.Workbook()
    del wb["Sheet"]
    ws = wb.create_sheet("2024")
    ws.append(["дата*", "EUR", "USD"])
    for d, v in zip(dates, vals):
        ws.append([d.to_pydatetime(), v + 10, v])
    ws.append(["* - курсы действуют с указанной даты"])
    wb.save(tmp_path / "raw" / "rates.xlsx")
    daily = pd.Series(vals, index=dates).reindex(pd.date_range(dates[0], dates[-1])).ffill()
    avg = daily.groupby(daily.index.to_period("M")).mean()
    eop = daily.groupby(daily.index.to_period("M")).last()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["month", "avg", "eop"])
    for p in avg.index:
        a = round(float(avg[p]), 4) if with_rounding else float(avg[p])
        ws.append([p.to_timestamp().to_pydatetime(), a, float(eop[p])])
    wb.save(tmp_path / "examples" / "m.xlsx")
    return Task("r", examples=[ExamplePair("examples/m.xlsx", ["raw/rates.xlsx"])])


def test_series_aggregation_and_draft(tmp_path):
    task = _rates_project(tmp_path)
    rep = match_task(task, tmp_path)
    avg = rep.columns["avg"].best
    assert avg.method == "aggregate" and avg.coverage == 1.0
    assert avg.params["fill"] == "ffill_calendar" and avg.params["func"] == "mean"
    assert avg.params["rounding"]["digits"] == 4
    assert "USD" in avg.params["series"]
    d = build_draft(rep)
    assert d.ok, (d.reason, d.comparison and d.comparison.summary())
    res_flags = d.scenario.steps[-1].params["columns"]
    assert "_неполный_период" in res_flags


def test_calc_between_columns(tmp_path):
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["месяц", "выручка", "затраты"])
    data = [(pd.Timestamp(2025, m, 1), 100.0 + 7 * m, 60.0 + 3 * m) for m in range(1, 13)]
    for d, a, b in data:
        ws.append([d.to_pydatetime(), a, b])
    wb.save(tmp_path / "raw" / "src.xlsx")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["месяц", "выручка", "затраты", "маржа", "рентабельность, %"])
    for d, a, b in data:
        ws.append([d.to_pydatetime(), a, b, a - b, round((a - b) / a * 100, 2)])
    wb.save(tmp_path / "examples" / "e.xlsx")
    rep = match_task(Task("c", examples=[ExamplePair("examples/e.xlsx", ["raw/src.xlsx"])]), tmp_path)
    assert rep.columns["выручка"].best.method == "exact"
    marg = rep.columns["маржа"].best
    assert marg.method == "calc" and marg.params["op"] == "sub"
    assert marg.params["left"] == "выручка" and marg.params["right"] == "затраты"


def test_scale_hypothesis(tmp_path):
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["регион", "население"])
    rows = [("Север", 1234567.0), ("Юг", 2345678.0), ("Запад", 345678.0)]
    for r in rows:
        ws.append(list(r))
    wb.save(tmp_path / "raw" / "p.xlsx")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["регион", "население, тыс."])
    for name, v in rows:
        ws.append([name, v / 1000])
    wb.save(tmp_path / "examples" / "e.xlsx")
    rep = match_task(Task("s", examples=[ExamplePair("examples/e.xlsx", ["raw/p.xlsx"])]), tmp_path)
    best = rep.columns["население, тыс."].best
    assert best.method == "scale" and best.params["factor"] == 0.001 and best.coverage == 1.0


def test_no_false_positive_on_random_target(tmp_path):
    task = _rates_project(tmp_path)
    wb = openpyxl.load_workbook(tmp_path / "examples" / "m.xlsx")
    ws = wb.active
    rng = np.random.default_rng(3)
    for r in range(2, ws.max_row + 1):
        ws.cell(r, 2, float(rng.uniform(70, 90)))
        ws.cell(r, 3, float(rng.uniform(70, 90)))
    wb.save(tmp_path / "examples" / "m.xlsx")
    rep = match_task(task, tmp_path)
    for cr in rep.columns.values():
        assert all(h.method == "name" for h in cr.hypotheses)


def test_formula_hypothesis(tmp_path):
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["k", "a"])
    ws.append(["x", 1.5])
    wb.save(tmp_path / "raw" / "r.xlsx")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["k", "a", "b"])
    for i in range(2, 6):
        ws.append([f"r{i}", i * 1.0, f"=B{i}*2"])
    wb.save(tmp_path / "examples" / "e.xlsx")
    rep = match_task(Task("f", examples=[ExamplePair("examples/e.xlsx", ["raw/r.xlsx"])]), tmp_path)
    fi = rep.columns["b"].formula
    assert fi.n_formulas == 4 and len(fi.patterns) == 1
    assert "одна формула на весь столбец" in fi.describe()


def test_relative_formula():
    assert relative("=B5*2", 4, 2) == relative("=B6*2", 5, 2)
    assert relative("=SUM('Лист 2'!$A$1:A3)", 0, 0).startswith("=SUM('Лист 2'!R1C1")
