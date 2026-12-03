"""Проверка сценариев: сравнение с эталоном, метки качества, исключения, несколько примеров."""

import numpy as np
import openpyxl
import pandas as pd
import pytest
from helpers import bulletin as _bulletin
from helpers import etalon as _etalon

from madexcels.matcher import match_task
from madexcels.model import Q_INCOMPLETE_PERIOD, Q_MANUAL, Q_NOT_OBSERVED, ExamplePair, Task
from madexcels.ops import runtime as rt
from madexcels.synth.draft import build_draft
from madexcels.verify import MISMATCH, TOLERANCE, add_exceptions, compare_frames, propose_exceptions, verify_scenario
from madexcels.verify.report import save_report


def _et():
    return pd.DataFrame(
        {
            "год": [2025, 2025, 2025],
            "месяц": ["январь", "февраль", "март"],
            "А": [1.25, 2.5, 3.75],
            "Б": [10.0, 20.0, 30.0],
        }
    )


def test_compare_exact_tolerance_mismatch():
    res = _et().copy()
    res.loc[1, "А"] = 2.5004  # эталон с 2 знаками → допуск 0,005
    res.loc[2, "Б"] = 31.0
    cmp = compare_frames(res, _et())
    assert not cmp.ok
    assert [(m["label"], m["col"]) for m in cmp.mismatches] == [("2025 | март", "Б")]
    assert len(cmp.tolerance) == 1 and cmp.tolerance[0]["col"] == "А"
    assert cmp.cell_status[(1, 2)] == TOLERANCE and cmp.cell_status[(2, 3)] == MISMATCH


def test_compare_rows_by_keys_and_warnings():
    res = _et().iloc[[2, 0]].rename(columns={"Б": "B"})
    res = pd.concat([res, pd.DataFrame({"год": [2025], "месяц": ["апрель"], "А": [5.0], "B": [50.0]})])
    cmp = compare_frames(res, _et())
    assert cmp.aligned_by == "подписям строк"
    assert cmp.missing_rows == ["2025 | февраль"] and cmp.extra_rows == ["2025 | апрель"]
    assert any("другом порядке" in w for w in cmp.warnings)
    assert any("«Б»" in w and "«B»" in w for w in cmp.warnings)
    assert not cmp.mismatches


@pytest.fixture
def project(tmp_path):
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    prices = {m: {"А-1": 50.0 + m * 1.37, "ПТ": 60.0 + m * 0.91} for m in (1, 2, 3, 4)}
    _bulletin(tmp_path / "raw" / "b.xlsx", prices)
    _etalon(tmp_path / "examples" / "e.xlsx", prices)
    return tmp_path, prices


def test_manual_value_becomes_exception(project):
    root, prices = project
    task = Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/b.xlsx"])])
    draft = build_draft(match_task(task, root))
    assert draft.ok

    # в эталоне правят одно число вручную → сценарий его не воспроизводит
    wb = openpyxl.load_workbook(root / "examples" / "e.xlsx")
    wb.active["C4"] = 99.99
    wb.save(root / "examples" / "e.xlsx")
    rep = verify_scenario(draft.scenario, task, root)
    assert not rep.ok
    chk = rep.checks[0]
    assert len(chk.comparison.mismatches) == 1
    step = propose_exceptions(chk)
    assert step is not None and step.params["values"][0]["value"] == 99.99

    sc2 = add_exceptions(draft.scenario, step)
    assert sc2.version == draft.scenario.version + 1
    rep2 = verify_scenario(sc2, task, root)
    assert rep2.ok, rep2.text()
    kinds = {f.kind for f in rep2.checks[0].flags}
    assert Q_MANUAL in kinds
    x, js = save_report(rep2, root / "logs")
    assert x.exists() and js.exists()
    wb = openpyxl.load_workbook(x)
    assert {"Сводка", "Сравнение 1", "Расхождения", "Пометки"} <= set(wb.sheetnames)


def test_report_marks_cells(project, tmp_path):
    root, prices = project
    task = Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/b.xlsx"])])
    draft = build_draft(match_task(task, root))
    wb = openpyxl.load_workbook(root / "examples" / "e.xlsx")
    wb.active["D3"] = 1.0
    wb.save(root / "examples" / "e.xlsx")
    rep = verify_scenario(draft.scenario, task, root)
    x, _ = save_report(rep, tmp_path / "logs")
    sh = openpyxl.load_workbook(x)["Сравнение 1"]
    red = [c for row in sh.iter_rows() for c in row if c.fill.fgColor.rgb.endswith("F8CBAD")]
    assert len(red) == 1 and red[0].comment.text.startswith("Эталон: 1")


def test_two_examples_bind_sources_and_period(tmp_path):
    """Сценарий, найденный на примере 1, проверяется на примере 2 со своими файлами и периодом."""
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    p1 = {m: {"А-1": 50.0 + m * 1.37, "ПТ": 60.0 + m * 0.91} for m in (1, 2, 3, 4)}
    p2 = {m: {"А-1": 70.0 + m * 2.11, "ПТ": 80.0 + m * 0.53} for m in (1, 2, 3, 4)}
    _bulletin(tmp_path / "raw" / "b1.xlsx", p1)
    _bulletin(tmp_path / "raw" / "b2.xlsx", p2)
    _etalon(tmp_path / "examples" / "e1.xlsx", p1)
    _etalon(tmp_path / "examples" / "e2.xlsx", {m: v for m, v in p2.items() if m >= 3})
    task = Task(
        "t",
        examples=[ExamplePair("examples/e1.xlsx", ["raw/b1.xlsx"]), ExamplePair("examples/e2.xlsx", ["raw/b2.xlsx"])],
    )
    d = build_draft(match_task(task, tmp_path))
    assert d.ok, d.verify.text()
    assert len(d.verify.checks) == 2 and d.verify.checks[1].comparison.n_rows == (2, 2)


def _rates(path, dates, vals):
    wb = openpyxl.Workbook()
    del wb["Sheet"]
    ws = wb.create_sheet("2024")
    ws.append(["дата*", "USD"])
    for d, v in zip(dates, vals):
        ws.append([d.to_pydatetime(), float(v)])
    wb.save(path)


def _eop_etalon(path, dates, vals, months):
    daily = pd.Series(vals, index=dates).reindex(pd.date_range(dates[0], dates[-1])).ffill()
    eop = daily.groupby(daily.index.to_period("M")).last()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["month", "eop"])
    for per in months:
        ws.append([pd.Period(per, "M").to_timestamp().to_pydatetime(), float(eop[pd.Period(per, "M")])])
    wb.save(path)


def test_second_example_rejects_coincidence(tmp_path):
    """На примере 1 «последнее наблюдение месяца» и «последнее по календарю» совпадают.
    Пример 2 с месяцем без наблюдений отсеивает первый вариант."""
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    d1 = pd.date_range("2024-01-02", "2024-04-29", freq="7D")
    v1 = np.round(80 + np.arange(len(d1)) * 0.1, 4)
    d2 = pd.DatetimeIndex(
        ["2024-01-05", "2024-01-20", "2024-03-10", "2024-04-02", "2024-04-25"]
    )  # в феврале курс не менялся
    v2 = [81.0, 81.5, 82.0, 82.4, 82.9]
    _rates(tmp_path / "raw" / "r1.xlsx", d1, v1)
    _rates(tmp_path / "raw" / "r2.xlsx", d2, v2)
    _eop_etalon(tmp_path / "examples" / "e1.xlsx", d1, v1, ["2024-01", "2024-02", "2024-03", "2024-04"])
    _eop_etalon(tmp_path / "examples" / "e2.xlsx", d2, v2, ["2024-01", "2024-02", "2024-03", "2024-04"])
    task = Task(
        "r",
        examples=[ExamplePair("examples/e1.xlsx", ["raw/r1.xlsx"]), ExamplePair("examples/e2.xlsx", ["raw/r2.xlsx"])],
    )
    d = build_draft(match_task(task, tmp_path))
    assert d.ok, (d.attempts, d.reason)
    assert d.attempts and "отвергнут" in d.attempts[0]
    rs = next(s for s in d.scenario.steps if s.op == "resample_period")
    assert rs.params.get("fill") == "ffill_calendar"


def test_quality_flags_incomplete_and_not_observed(tmp_path):
    (tmp_path / "raw").mkdir()
    wb = openpyxl.Workbook()
    del wb["Sheet"]
    ws = wb.create_sheet("март_2025")
    ws.append([None, "Средняя цена за февраль 2025", "3 марта", "Средняя цена за март 2025"])
    ws.append(["Товар А-1"])
    ws.append(["г. Альфа", 49.0, 50.0, 50.5])
    ws.append(["Республика", 50.0, 51.0, "-"])
    wb.save(tmp_path / "raw" / "b.xlsx")
    df = rt.extract_labeled(tmp_path / "raw" / "b.xlsx", {"А-1": "А-1"}, "Республика")
    assert df["_нет_наблюдения"].tolist() == [True]
    assert df["_неполный_период"].tolist() == [True]  # на листе только 3 марта
    assert np.isnan(df["значение"].iloc[0])  # «-» — не ноль
    from madexcels.quality import flags_from_result

    kinds = [f.kind for f in flags_from_result(df)]
    assert Q_NOT_OBSERVED in kinds and Q_INCOMPLETE_PERIOD in kinds
