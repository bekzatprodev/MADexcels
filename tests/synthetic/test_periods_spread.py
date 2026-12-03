"""Подписи периодов без года, многоуровневая шапка, растягивание месяца на дни, нули вместо данных."""

import numpy as np
import openpyxl
import pandas as pd

from madexcels.matcher import match_task
from madexcels.model import ExamplePair, Task
from madexcels.ops import runtime as rt
from madexcels.synth.draft import build_draft
from madexcels.synth.search import evaluate, make_spec, search


def test_periods_from_labels_carry_year():
    vals = ["Январь'2002", "Февраль", "Декабрь", "Январь", "Март*", None, "* сноска", "Январь 2010 г.", "Май"]
    got = rt.periods_from_labels(vals)
    exp = ["2002-01-01", "2002-02-01", "2002-12-01", "2003-01-01", "2003-03-01", None, None, "2010-01-01", "2010-05-01"]
    assert [None if pd.isna(x) else x.strftime("%Y-%m-%d") for x in got] == exp


def test_spread_to_days():
    df = pd.DataFrame({"d": pd.to_datetime(["2024-02-01", "2024-03-01"]), "v": [1.0, 2.0]})
    out = rt.spread_to_days(df, "d", "M")
    assert len(out) == 29 + 31
    assert out["d"].iloc[0] == pd.Timestamp("2024-02-01") and out["d"].iloc[-1] == pd.Timestamp("2024-03-31")
    assert (out[out["d"].dt.month == 2]["v"] == 1.0).all() and (out[out["d"].dt.month == 3]["v"] == 2.0).all()


def test_blank_zero_rows():
    df = pd.DataFrame({"a": [1.0, 0.0, 0.0], "b": [2.0, 0.0, 5.0]})
    out = rt.blank_zero_rows(df, ["a", "b"])
    assert out["a"].isna().tolist() == [False, True, False]  # 0 в одном столбце — не «нет данных»
    assert out["_нет_наблюдения"].tolist() == [False, True, False]


def _bulletin(path, rows, header=(("Показатель", None), ("Валовые", "Ликвидные"))):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Таблица 1 (млн)"])
    ws.append([])
    ws.append([None, header[0][0], header[0][1]])
    ws.append([None, header[1][0], header[1][1]])
    ws.merge_cells("B3:C3")
    for r in rows:
        ws.append(list(r))
    ws.append(["* предварительные данные"])
    wb.save(path)


def test_load_sheets_multirow_header(tmp_path):
    _bulletin(tmp_path / "b.xlsx", [("Январь'2024", 1.0, 0.5), ("Февраль", 2.0, 1.5)])
    df = rt.load_sheets(
        tmp_path / "b.xlsx",
        {"[A]": "период", "Показатель | Ликвидные": "x"},
        header_row=[3, 4],
        periods=["период"],
        dropna=["период"],
    )
    assert df["период"].dt.strftime("%Y-%m").tolist() == ["2024-01", "2024-02"]
    assert df["x"].tolist() == [0.5, 1.5]


def test_search_spreads_monthly_to_days(tmp_path):
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    months = [
        "Январь",
        "Февраль",
        "Март",
        "Апрель",
        "Май",
        "Июнь",
        "Июль",
        "Август",
        "Сентябрь",
        "Октябрь",
        "Ноябрь",
        "Декабрь",
    ]
    rows, vals = [], {}
    for i in range(18):
        y, m = 2024 + i // 12, i % 12 + 1
        v = 100.0 + i * 3.25
        vals[(y, m)] = v
        rows.append((months[m - 1] + (f"'{y}" if m == 1 else ""), v, v - 7.0))
    _bulletin(tmp_path / "raw" / "r.xlsx", rows)
    days = pd.date_range("2024-03-01", "2025-06-30", freq="D")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([None, "Остатки"])
    for d in days:
        ws.append([d.to_pydatetime(), vals[(d.year, d.month)]])
    wb.save(tmp_path / "examples" / "e.xlsx")
    task = Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/r.xlsx"])])
    rep = match_task(task, tmp_path)
    assert rep.columns["Остатки"].hypotheses[0].method == "spread"
    d = build_draft(rep, tmp_path, search_time=30)
    assert d.ok, (d.reason, d.attempts)
    assert "spread_to_days" in [s.op for s in d.scenario.steps]


def test_heuristic_is_admissible(tmp_path):
    """Дневной ряд → среднее за месяц решается одной операцией (цена 1.2):
    оценка остатка у стартовой таблицы не должна быть больше."""
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    rng = np.random.default_rng(3)
    dates = pd.date_range("2025-01-01", "2025-06-30", freq="D")
    src = pd.DataFrame({"Дата": dates, "Курс": np.round(rng.uniform(80, 90, len(dates)), 4)})
    m = src.groupby(src["Дата"].dt.to_period("M"))["Курс"].mean()
    et = pd.DataFrame({"Дата": [p.to_timestamp() for p in m.index], "Средний": m.values})
    for path, df in (("raw/s.xlsx", src), ("examples/e.xlsx", et)):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(list(df.columns))
        for r in df.itertuples(index=False):
            ws.append([r[0].to_pydatetime(), float(r[1])])
        wb.save(tmp_path / path)
    task = Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/s.xlsx"])])
    rep = match_task(task, tmp_path)
    assert evaluate(pd.read_excel(tmp_path / "raw/s.xlsx"), make_spec(rep.target)).h <= 1.2
    res = search(rep, tmp_path, time_limit=30)
    assert res.solutions
    ops = [s.op for s in res.solutions[0].scenario.steps if s.op not in ("load_sheets", "select_columns")]
    assert ops.count("resample_period") == 1


def test_flow_shown_for_hypotheses(tmp_path):
    """У варианта есть путь: файл › лист › ячейки → операции → эталон › лист › ячейки."""
    from madexcels.matcher.flow import endpoint

    cells = pd.DataFrame({"file": ["a.xls"] * 3, "sheet": ["Л"] * 3, "r": [4, 5, 6], "c": [1, 1, 1]})
    assert endpoint(cells) == [{"file": "a.xls", "sheet": "Л", "cells": "B5:B7"}]
    many = pd.DataFrame({"file": ["a.xls"] * 3, "sheet": ["2024", "2025", "2026"], "r": [9, 9, 9], "c": [3, 3, 3]})
    assert endpoint(many)[0]["cells"] == "D10 на каждом листе"
