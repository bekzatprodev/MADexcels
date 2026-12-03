"""Запуск на новых данных: проверки структуры, проверки результата, режим обновления."""

import json

import numpy as np
import openpyxl
import pandas as pd
import pytest
from helpers import MONTHS
from helpers import bulletin as _bulletin
from helpers import etalon as _etalon

from madexcels.matcher import match_task
from madexcels.model import ExamplePair, Task
from madexcels.runner import latest_output, read_result, run_with_checks, save_baseline
from madexcels.runner.checks import ERROR, INFO, WARNING
from madexcels.synth.draft import build_draft


def _codes(checks, level=None):
    return [c.code for c in checks if level is None or c.level == level]


def _add_month_sheet(path, m, prices, drop_block=None, value_factor=1.0):
    """Дописать в бюллетень лист за месяц m (как это делает источник каждый месяц)."""
    wb = openpyxl.load_workbook(path)
    name = MONTHS[m - 1] if m <= 4 else ["май", "июнь"][m - 5]
    ws = wb.create_sheet(f"{name}_2025", 0)
    prev = MONTHS[m - 2] if m - 2 < 4 else "май"
    ws.append([f"Цены в {name} 2025 года"])
    ws.append([None, f"Средняя цена за {prev} 2025", f"1 {name}", f"28 {name}", f"Средняя цена за {name} 2025"])
    for block, key in (("Товар марки А-1", "А-1"), ("Товар марки А-3", None), ("Прочие товары", "ПТ")):
        if key and key == drop_block:
            continue
        ws.append([block])
        v = prices[key] * value_factor if key else 35.0
        ws.append(["Республика", v - 1, v - 0.1, v + 0.1, v])
        ws.append(["г. Альфа", 10.0, 20.0, 30.0, 40.0])
    wb.save(path)


@pytest.fixture
def bulletin(tmp_path):
    for d in ("raw", "examples", "output", "logs", "scenarios"):
        (tmp_path / d).mkdir()
    prices = {m: {"А-1": 50.0 + m * 1.37, "ПТ": 60.0 + m * 0.91} for m in (1, 2, 3, 4)}
    _bulletin(tmp_path / "raw" / "b.xlsx", prices)
    _etalon(tmp_path / "examples" / "e.xlsx", prices)
    task = Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/b.xlsx"])])
    d = build_draft(match_task(task, tmp_path))
    assert d.ok
    save_baseline(d.scenario, tmp_path)
    return tmp_path, task, d.scenario


def test_first_run_saves_output_and_log(bulletin):
    root, task, sc = bulletin
    rep = run_with_checks(sc, root, task)
    assert rep.ok and not rep.errors
    assert rep.output.name.startswith("t_v1_") and rep.output.exists()
    log = json.loads(rep.log.read_text(encoding="utf-8"))
    assert log["files"]["SRC_B"]["exists"] and len(log["files"]["SRC_B"]["sha256"]) == 16
    assert "no_previous" in _codes(rep.post)


def test_new_month_is_expected_change(bulletin):
    root, task, sc = bulletin
    run_with_checks(sc, root, task)
    _add_month_sheet(root / "raw" / "b.xlsx", 5, {"А-1": 57.0, "ПТ": 64.6})
    rep = run_with_checks(sc, root, task)
    assert rep.ok and not rep.errors, rep.text()
    assert {"sheets_new", "periods_new"} <= set(_codes(rep.pre, INFO))
    assert "rows_new" in _codes(rep.post, INFO)
    assert len(rep.result) == 5


def test_missing_block_stops_run(bulletin):
    root, task, sc = bulletin
    _add_month_sheet(root / "raw" / "b.xlsx", 5, {"А-1": 57.0, "ПТ": 64.6}, drop_block="ПТ")
    rep = run_with_checks(sc, root, task)
    assert rep.stopped and rep.output is None
    assert "grid_missing" in _codes(rep.pre, ERROR)
    assert "ПТ за 2025-05" in rep.text()
    forced = run_with_checks(sc, root, task, force=True)
    assert forced.ok and "gaps" in _codes(forced.post, WARNING)


def test_removed_sheet_stops_run(bulletin):
    root, task, sc = bulletin
    wb = openpyxl.load_workbook(root / "raw" / "b.xlsx")
    del wb["февраль_2025"]
    wb.save(root / "raw" / "b.xlsx")
    rep = run_with_checks(sc, root, task)
    assert rep.stopped and "sheets_missing" in _codes(rep.pre, ERROR)


def test_outlier_and_revision_warnings(bulletin):
    root, task, sc = bulletin
    run_with_checks(sc, root, task)
    # новый месяц с ошибкой ×10 и тихо исправленное старое значение
    _add_month_sheet(root / "raw" / "b.xlsx", 5, {"А-1": 57.0, "ПТ": 64.6}, value_factor=10)
    wb = openpyxl.load_workbook(root / "raw" / "b.xlsx")
    ws = wb["январь_2025"]
    for row in ws.iter_rows():
        if row[0].value == "Республика" and isinstance(row[4].value, float) and row[4].value < 60:
            row[4].value = row[4].value + 0.5
            break
    wb.save(root / "raw" / "b.xlsx")
    rep = run_with_checks(sc, root, task)
    assert rep.ok
    assert "outlier" in _codes(rep.post, WARNING), rep.text()
    assert "revised" in _codes(rep.post, WARNING)
    assert "2025 | январь" in next(c.message for c in rep.post if c.code == "revised")


def test_baseline_accepts_new_structure(bulletin):
    root, task, sc = bulletin
    wb = openpyxl.load_workbook(root / "raw" / "b.xlsx")
    del wb["февраль_2025"]
    wb.save(root / "raw" / "b.xlsx")
    assert run_with_checks(sc, root, task).stopped
    save_baseline(sc, root)
    assert not run_with_checks(sc, root, task).stopped


# ---------------------------------------------------------------------------
# Курсы: смена формата дат, переименование столбца, режим обновления
# ---------------------------------------------------------------------------


def _rates_file(path, dates, vals, header="USD", as_text=False):
    wb = openpyxl.Workbook()
    del wb["Sheet"]
    for year in sorted({d.year for d in dates}):
        ws = wb.create_sheet(str(year))
        ws.append(["дата*", "EUR", header])
        for d, v in zip(dates, vals):
            if d.year == year:
                ws.append([d.strftime("%Y/%m/%d") if as_text else d.to_pydatetime(), v + 10, float(v)])
        ws.append(["* - курсы действуют с указанной даты"])
    wb.save(path)


def _monthly(dates, vals):
    daily = pd.Series(vals, index=dates).reindex(pd.date_range(dates[0], dates[-1])).ffill()
    g = daily.groupby(daily.index.to_period("M"))
    return g.mean().round(4), g.last()


@pytest.fixture
def rates(tmp_path):
    for d in ("raw", "examples", "output", "logs", "scenarios"):
        (tmp_path / d).mkdir()
    rng = np.random.default_rng(5)
    d_old = pd.date_range("2023-01-04", "2023-12-28", freq="7D")
    d_new = pd.date_range("2024-01-01", "2024-06-20", freq="2D")
    v_old = np.round(80 + np.cumsum(rng.normal(0, 0.2, len(d_old))), 4)
    v_new = np.round(v_old[-1] + np.cumsum(rng.normal(0, 0.2, len(d_new))), 4)
    _rates_file(tmp_path / "raw" / "old.xlsx", d_old, v_old)
    _rates_file(tmp_path / "raw" / "new.xlsx", d_new, v_new)
    dates, vals = d_old.append(d_new), np.concatenate([v_old, v_new])
    avg, eop = _monthly(dates, vals)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["month", "avg", "eop"])
    for p in avg.index:
        ws.append([p.to_timestamp().to_pydatetime(), float(avg[p]), float(eop[p])])
    wb.save(tmp_path / "examples" / "m.xlsx")
    task = Task(
        "r",
        examples=[ExamplePair("examples/m.xlsx", ["raw/old.xlsx", "raw/new.xlsx"])],
        update_mode="update",
        latest_source="raw/new.xlsx",
    )
    d = build_draft(match_task(task, tmp_path))
    assert d.ok, (d.reason, d.attempts)
    save_baseline(d.scenario, tmp_path)
    return tmp_path, task, d.scenario, (d_new, v_new)


def test_date_format_change_stops(rates):
    root, task, sc, (d_new, v_new) = rates
    _rates_file(root / "raw" / "new.xlsx", d_new, v_new, as_text=True)
    rep = run_with_checks(sc, root, task, mode="rebuild")
    assert rep.stopped, rep.text()
    assert "не распознана" in rep.text()


def test_renamed_column_stops(rates):
    root, task, sc, (d_new, v_new) = rates
    _rates_file(root / "raw" / "new.xlsx", d_new, v_new, header="Доллар США")
    rep = run_with_checks(sc, root, task, mode="rebuild")
    assert rep.stopped and "load_failed" in _codes(rep.pre, ERROR)
    assert "нет столбца «USD»" in rep.text()


def test_update_mode_uses_previous_result(rates):
    root, task, sc, (d_new, v_new) = rates
    first = run_with_checks(sc, root, task)  # прошлого нет → всё заново
    assert first.ok and any("строится заново" in n for n in first.notes)
    full = first.result

    # старый файл больше не нужен; актуальный файл продлился до июля
    (root / "raw" / "old.xlsx").unlink()
    more = pd.date_range("2024-06-22", "2024-07-30", freq="2D")
    v_more = np.round(v_new[-1] + np.arange(1, len(more) + 1) * 0.01, 4)
    _rates_file(root / "raw" / "new.xlsx", d_new.append(more), np.concatenate([v_new, v_more]))
    rep = run_with_checks(sc, root, task)
    assert rep.ok, rep.text()
    assert any("пересчитываются только периоды" in n for n in rep.notes)
    assert any("не нужен для обновления" in n for n in rep.notes)
    res = rep.result
    assert len(res) == len(full) + 1
    # строки 2023 года взяты из прошлого результата без изменений
    old_rows = res[res["month"] < "2024-01-01"].reset_index(drop=True)
    pd.testing.assert_frame_equal(
        old_rows[["month", "avg", "eop"]],
        full[full["month"] < "2024-01-01"].reset_index(drop=True)[["month", "avg", "eop"]],
        check_dtype=False,
    )
    # пометки неполного периода у старых строк сохранились (из листа «Пометки»)
    assert bool(res.loc[res["month"] == "2023-01-01", "_неполный_период"].iloc[0])
    assert "revised" not in _codes(rep.post)


def test_rebuild_mode_requires_all_files(rates):
    root, task, sc, _ = rates
    (root / "raw" / "old.xlsx").unlink()
    rep = run_with_checks(sc, root, task, mode="rebuild")
    assert rep.stopped and "file_missing" in _codes(rep.pre, ERROR)


def test_read_result_restores_flags(rates):
    root, task, sc, _ = rates
    rep = run_with_checks(sc, root, task)
    back = read_result(latest_output(root / "output", sc.name))
    assert back["_неполный_период"].sum() == rep.result["_неполный_период"].sum() >= 1


def test_rename_suggestion():
    from madexcels.runner.checks import compare_profiles, suggest_renames

    pairs = suggest_renames(["г. Альфа", "г. Бета"], ["Альфа ш.", "Бета ш.", "Дельта"])
    assert ("г. Альфа", "Альфа ш.") == pairs[0][:2]
    base = {
        "loads": {
            "t": {
                "rows": 3,
                "columns": {"город": {"kind": "text", "na_share": 0, "categories": ["г. Альфа", "Эпсилон"]}},
            }
        }
    }
    new = {
        "loads": {
            "t": {
                "rows": 3,
                "columns": {"город": {"kind": "text", "na_share": 0, "categories": ["Альфа ш.", "Эпсилон"]}},
            }
        }
    }
    checks = compare_profiles(base, new)
    assert [c.code for c in checks] == ["category_missing", "renamed", "category_new"]
