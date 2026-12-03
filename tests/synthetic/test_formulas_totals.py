"""Формулы эталона и итоговые строки: распознаются и пересчитываются сценарием."""

import numpy as np
import pandas as pd
import pytest
from helpers import add_formulas
from helpers import write_rows as write

from madexcels.matcher import match_task
from madexcels.matcher.totals import detect_totals
from madexcels.model import ExamplePair, Task
from madexcels.synth.draft import build_draft

MONTHS = [
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
]


@pytest.fixture
def finance(tmp_path):
    for d in ("raw", "examples"):
        (tmp_path / d).mkdir()
    rng = np.random.default_rng(1)
    months = pd.date_range("2025-01-01", "2025-08-01", freq="MS")
    rev = np.round(rng.uniform(100, 200, len(months)), 2)
    cost = np.round(rev * rng.uniform(0.5, 0.8, len(months)), 2)
    write(tmp_path / "raw" / "f.xlsx", list(zip(months, rev, cost)), ["Месяц", "Выручка", "Затраты"])
    rows = []
    for d, a, b in zip(months, rev, cost):
        rows.append([d, float(a), float(b), round(a - b, 2), round((a - b) / a * 100 + 1e-12, 1)])
    ta, tb = float(rev.sum()), float(cost.sum())
    rows.append(["Итого", ta, tb, round(ta - tb, 2), round((ta - tb) / ta * 100, 1)])
    write(tmp_path / "examples" / "e.xlsx", rows, ["Месяц", "Выручка", "Затраты", "Маржа", "Рентабельность, %"])
    n = len(rows) + 1
    f = {}
    for r in range(2, n + 1):
        f[f"D{r}"] = f"B{r}-C{r}"
        f[f"E{r}"] = f"ROUND((B{r}-C{r})/B{r}*100,1)"
    f[f"B{n}"] = f"SUM(B2:B{n - 1})"
    f[f"C{n}"] = f"SUM(C2:C{n - 1})"
    add_formulas(tmp_path / "examples" / "e.xlsx", f)
    return tmp_path, Task("fin", examples=[ExamplePair("examples/e.xlsx", ["raw/f.xlsx"])])


def test_formulas_become_steps_and_totals_recomputed(finance):
    root, task = finance
    rep = match_task(task, root)
    assert set(rep.derived) == {"Маржа", "Рентабельность, %"}
    assert rep.derived["Маржа"] == "{Выручка}-{Затраты}"
    assert rep.totals is not None and rep.totals.label == "Итого" and rep.totals.by is None
    assert rep.totals.funcs == {"Выручка": "sum", "Затраты": "sum"}
    assert rep.columns["Маржа"].best.method == "formula"
    d = build_draft(rep, root, search_time=20)
    assert d.ok, (d.reason, d.attempts, d.verify and d.verify.text())
    ops = [s.op for s in d.scenario.steps]
    assert ops.index("add_totals") < ops.index("formula_column") < ops.index("select_columns")
    res = d.verify.checks[0].result
    assert res["_итоговая_строка"].sum() == 1


def test_formula_only_hint_without_values(tmp_path):
    """Если в эталоне формула ссылается на другие строки, она описывается, но в шаг не переводится."""
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    write(tmp_path / "raw" / "r.xlsx", [["a", 1.0], ["b", 2.0], ["c", 3.0]], ["k", "v"])
    write(tmp_path / "examples" / "e.xlsx", [["a", 1.0, 1.0], ["b", 2.0, 3.0], ["c", 3.0, 6.0]], ["k", "v", "нараст"])
    add_formulas(tmp_path / "examples" / "e.xlsx", {"C3": "C2+B3", "C4": "C3+B4"})
    rep = match_task(Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/r.xlsx"])]), tmp_path)
    assert "нараст" not in rep.derived
    fi = rep.columns["нараст"].formula
    assert fi.n_formulas == 2 and fi.expr is None


@pytest.fixture
def yearly(tmp_path):
    for d in ("raw", "examples"):
        (tmp_path / d).mkdir()
    rng = np.random.default_rng(2)
    months = pd.date_range("2024-01-01", "2025-12-01", freq="MS")
    a = np.round(rng.uniform(50, 60, len(months)), 3)
    b = np.round(rng.uniform(70, 80, len(months)), 3)
    write(tmp_path / "raw" / "p.xlsx", list(zip(months, a, b)), ["Дата", "А-1", "ПТ"])
    rows = []
    for y in (2024, 2025):
        idx = [i for i, d in enumerate(months) if d.year == y]
        for i in idx:
            rows.append([y if i == idx[0] else None, MONTHS[months[i].month - 1], float(a[i]), float(b[i])])
        rows.append([y, "в среднем за год", float(np.mean(a[idx])), float(np.mean(b[idx]))])
    write(tmp_path / "examples" / "e.xlsx", rows, [None, None, "А-1", "ПТ"])
    return tmp_path, Task("y", examples=[ExamplePair("examples/e.xlsx", ["raw/p.xlsx"])])


def test_yearly_subtotals_mean(yearly):
    root, task = yearly
    rep = match_task(task, root)
    t = rep.totals
    assert t is not None and t.by == "[A]" and t.label == "в среднем за год"
    assert t.funcs == {"А-1": "mean", "ПТ": "mean"} and t.position == "bottom"
    assert len(rep.target.frame) == 24 and len(rep.etalon.frame) == 26
    d = build_draft(rep, root, search_time=20)
    assert d.ok, (d.reason, d.attempts, d.verify and d.verify.text())
    st = next(s for s in d.scenario.steps if s.op == "add_totals")
    assert st.params["by"] == "год" and st.params["label_col"] == "месяц"


def test_detect_totals_none_for_plain_table(finance):
    root, task = finance
    rep = match_task(task, root)
    plain = rep.etalon.reduced([], rep.totals.rows)
    assert detect_totals(plain) is None


def test_script_with_formulas_and_totals_runs_standalone(finance, tmp_path):
    import subprocess
    import sys

    from madexcels.codegen import save_scenario

    root, task = finance
    d = build_draft(match_task(task, root), root, search_time=20)
    _, py = save_scenario(d.scenario, root / "scenarios")
    text = py.read_text(encoding="utf-8")
    assert "def eval_formula" in text and "def add_totals" in text
    subprocess.run([sys.executable, "-I", str(py)], check=True, cwd=tmp_path, capture_output=True)
    got = pd.read_excel(root / "output" / "fin.xlsx")
    assert len(got) == 9 and got.iloc[-1, 0] == "Итого"
    et = pd.read_excel(root / "examples" / "e.xlsx")
    assert np.allclose(got.iloc[:, 1:].to_numpy(float), et.iloc[:, 1:].to_numpy(float))
