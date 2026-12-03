"""Перебор цепочек (A*) на искусственных задачах разных видов."""

import time

import numpy as np
import pandas as pd
from helpers import write_frame as write

from madexcels.matcher import match_task
from madexcels.model import ExamplePair, Task
from madexcels.synth.draft import build_draft
from madexcels.synth.search import search

MONTHS = ["январь", "февраль", "март", "апрель", "май", "июнь"]


def project(tmp_path, files: dict, etalons: list[tuple[str, list[str]]]):
    for d in ("raw", "examples"):
        (tmp_path / d).mkdir(exist_ok=True)
    for name, df in files.items():
        write(tmp_path / name, df)
    return Task("t", examples=[ExamplePair(e, s) for e, s in etalons])


def sales_data(seed, start, end):
    rng = np.random.default_rng(seed)
    dates = pd.date_range(start, end, freq="D")
    rows = [(d, r, float(rng.integers(1, 100))) for d in dates for r in ("Север", "Юг", "Запад") if rng.random() < 0.7]
    return pd.DataFrame(rows, columns=["Дата", "Регион", "Сумма"])


def monthly_wide(src):
    m = src.assign(p=src["Дата"].dt.to_period("M")).pivot_table(
        index="p", columns="Регион", values="Сумма", aggfunc="sum"
    )
    et = pd.DataFrame({"год": [p.year for p in m.index], "месяц": [MONTHS[p.month - 1] for p in m.index]})
    for r in ("Север", "Юг", "Запад"):
        et[r] = m[r].values
    return et


def test_sales_resample_and_pivot(tmp_path):
    src = sales_data(0, "2025-01-01", "2025-06-30")
    task = project(
        tmp_path, {"raw/s.xlsx": src, "examples/e.xlsx": monthly_wide(src)}, [("examples/e.xlsx", ["raw/s.xlsx"])]
    )
    rep = match_task(task, tmp_path)
    d = build_draft(rep, tmp_path, search_time=30)
    assert d.ok, (d.reason, d.attempts)
    ops = [s.op for s in d.scenario.steps]
    assert "pivot_wide" in ops and ("resample_period" in ops or "group_aggregate" in ops)
    assert any("перебор" in a for a in d.attempts)


def test_two_examples_must_both_match(tmp_path):
    s1 = sales_data(1, "2025-01-01", "2025-03-31")
    s2 = sales_data(2, "2024-01-01", "2024-04-30")
    task = project(
        tmp_path,
        {
            "raw/s1.xlsx": s1,
            "raw/s2.xlsx": s2,
            "examples/e1.xlsx": monthly_wide(s1),
            "examples/e2.xlsx": monthly_wide(s2),
        },
        [("examples/e1.xlsx", ["raw/s1.xlsx"]), ("examples/e2.xlsx", ["raw/s2.xlsx"])],
    )
    d = build_draft(match_task(task, tmp_path), tmp_path, search_time=30)
    assert d.ok and len(d.verify.checks) == 2 and all(c.ok for c in d.verify.checks)


def test_join_and_ratio(tmp_path):
    a = pd.DataFrame({"Регион": ["Север", "Юг", "Запад", "Восток"], "Население": [1200.0, 3400.0, 560.0, 890.0]})
    b = pd.DataFrame({"Регион": ["Юг", "Север", "Восток", "Запад"], "ВВП": [68.0, 30.0, 17.8, 11.2]})
    m = a.merge(b, on="Регион")
    et = pd.DataFrame({"Регион": m["Регион"], "ВВП на душу": m["ВВП"] / m["Население"] * 1000})
    task = project(
        tmp_path,
        {"raw/pop.xlsx": a, "raw/gdp.xlsx": b, "examples/e.xlsx": et},
        [("examples/e.xlsx", ["raw/pop.xlsx", "raw/gdp.xlsx"])],
    )
    res = search(match_task(task, tmp_path), tmp_path, time_limit=30)
    assert len(res.solutions) == 1  # A⋈B и B⋈A — одно решение
    ops = [s.op for s in res.solutions[0].scenario.steps]
    assert "join_tables" in ops and "calc_column" in ops and "scale_values" in ops


def test_growth_year_over_year(tmp_path):
    rng = np.random.default_rng(3)
    d = pd.date_range("2023-01-01", "2025-12-01", freq="MS")
    v = np.round(100 * np.cumprod(1 + rng.normal(0.01, 0.02, len(d))), 2)
    s = pd.Series(v, index=d)
    et = pd.DataFrame(
        {"Месяц": d[12:], "Индекс": v[12:], "Рост г/г, %": np.round(((s / s.shift(12) - 1) * 100).values[12:], 1)}
    )
    task = project(
        tmp_path,
        {"raw/i.xlsx": pd.DataFrame({"Месяц": d, "Индекс": v}), "examples/e.xlsx": et},
        [("examples/e.xlsx", ["raw/i.xlsx"])],
    )
    res = search(match_task(task, tmp_path), tmp_path, time_limit=30)
    assert res.solutions
    ts = next(s for s in res.solutions[0].scenario.steps if s.op == "time_shift")
    assert ts.params["step"] == {"years": 1} and ts.params["kind"] == "pct"


def test_unpivot_years(tmp_path):
    src = pd.DataFrame(
        {"Регион": ["Север", "Юг", "Запад"], "2021": [1.5, 2.5, 3.5], "2022": [1.6, 2.7, 3.1], "2023": [1.9, 2.2, 3.3]}
    )
    et = src.melt(id_vars="Регион", var_name="год", value_name="значение")
    et["год"] = et["год"].astype(int)
    task = project(tmp_path, {"raw/w.xlsx": src, "examples/e.xlsx": et}, [("examples/e.xlsx", ["raw/w.xlsx"])])
    res = search(match_task(task, tmp_path), tmp_path, time_limit=30)
    assert res.solutions and "unpivot" in [s.op for s in res.solutions[0].scenario.steps]


def test_filter_and_group(tmp_path):
    rng = np.random.default_rng(4)
    rows = [
        (r, p, float(rng.integers(1, 50))) for r in ("Север", "Юг", "Запад") for p in ("A", "B", "C") for _ in range(4)
    ]
    src = pd.DataFrame(rows, columns=["Регион", "Товар", "Количество"])
    g = src[src["Товар"].isin(["A", "B"])].groupby("Регион", sort=False)["Количество"].sum()
    et = pd.DataFrame({"Регион": g.index, "Товары A и B": g.values})
    task = project(tmp_path, {"raw/q.xlsx": src, "examples/e.xlsx": et}, [("examples/e.xlsx", ["raw/q.xlsx"])])
    # подсказка для фильтра — значения A и B упоминаются в эталоне (в названии столбца)
    res = search(match_task(task, tmp_path), tmp_path, time_limit=30)
    assert res.solutions, res.partial_text
    ops = [s.op for s in res.solutions[0].scenario.steps]
    assert ops.index("filter_rows") < ops.index("group_aggregate")


def test_no_solution_reports_partial_and_respects_time(tmp_path):
    rng = np.random.default_rng(9)
    src = pd.DataFrame({"Регион": ["Север", "Юг", "Запад"], "Показатель": [1.0, 2.0, 3.0]})
    et = pd.DataFrame({"Регион": ["Север", "Юг", "Запад"], "Другое": rng.uniform(100, 200, 3)})
    task = project(tmp_path, {"raw/a.xlsx": src, "examples/e.xlsx": et}, [("examples/e.xlsx", ["raw/a.xlsx"])])
    rep = match_task(task, tmp_path)
    t0 = time.perf_counter()
    d = build_draft(rep, tmp_path, search_time=5)
    assert time.perf_counter() - t0 < 15
    assert not d.ok and "перебор не нашёл решения" in d.reason
    assert "строки эталона найдены на 100%" in d.reason
