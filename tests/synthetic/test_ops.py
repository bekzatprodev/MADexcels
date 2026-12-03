"""Операции библиотеки: каждая выполняется через исполнитель сценария."""

import numpy as np
import openpyxl
import pandas as pd
import pytest

from madexcels.model import Scenario, Step
from madexcels.ops import registry
from madexcels.ops import runtime as rt
from madexcels.ops.engine import ScenarioError, run_scenario


def run1(op, params, df, inputs=None, extra=None):
    tables = {"t": df}
    tables.update(extra or {})
    sc = Scenario(name="x", steps=[Step(op=op, output="out", inputs=inputs or ["t"], params=params)])
    return run_scenario(sc, ".", tables=tables).result


@pytest.fixture
def sales():
    return pd.DataFrame(
        {
            "регион": ["С", "С", "Ю", "Ю", "Ю"],
            "дата": pd.to_datetime(["2025-01-01", "2025-02-01", "2025-01-01", "2025-02-01", "2025-03-01"]),
            "сумма": [10.0, 20.0, 5.0, 15.0, 30.0],
            "_неполный_период": [False, True, False, False, False],
        }
    )


def test_every_op_has_description_and_params():
    assert len(registry.REGISTRY) >= 20
    for spec in registry.REGISTRY.values():
        assert spec.title and spec.params, spec.name
        for h in spec.helpers:
            assert h in rt.HELPER_DEPS, (spec.name, h)


def test_select_rename(sales):
    out = run1("select_columns", {"columns": {"регион": "Регион", "сумма": "Сумма"}}, sales)
    assert list(out.columns) == ["Регион", "Сумма"]


@pytest.mark.parametrize(
    "cond,value,n",
    [
        ("eq", "С", 2),
        ("ne", "С", 3),
        ("in", ["С", "Ю"], 5),
        ("not_in", ["С"], 3),
        ("gt", 10, 3),
        ("between", [10, 20], 3),
        ("contains", "Ю", 3),
        ("notna", None, 5),
    ],
)
def test_filter(sales, cond, value, n):
    col = "сумма" if cond in ("gt", "between") else "регион"
    p = {"column": col, "cond": cond}
    if value is not None:
        p["value"] = value
    assert len(run1("filter_rows", p, sales)) == n


def test_group_aggregate_carries_flags(sales):
    out = run1("group_aggregate", {"by": "регион", "aggs": {"итого": ["сумма", "sum"], "n": ["сумма", "count"]}}, sales)
    assert out.set_index("регион")["итого"].to_dict() == {"С": 30.0, "Ю": 50.0}
    assert out.set_index("регион")["_неполный_период"].to_dict() == {"С": True, "Ю": False}


def test_geomean():
    assert rt.geomean([2, 8]) == pytest.approx(4.0)


def test_pivot_and_unpivot(sales):
    w = run1("pivot_wide", {"index": "дата", "columns": "регион", "values": "сумма"}, sales)
    assert list(w.columns[:3]) == ["дата", "С", "Ю"]
    assert np.isnan(w.loc[w["дата"] == "2025-03-01", "С"]).all()
    assert "_неполный_период" in w.columns
    long = run1(
        "unpivot",
        {"id_vars": ["дата"], "value_vars": ["С", "Ю"], "var_name": "регион", "value_name": "сумма"},
        w.drop(columns="_неполный_период"),
    )
    assert long["сумма"].sum() == pytest.approx(80.0)


def test_join_and_concat(sales):
    names = pd.DataFrame({"регион": ["С", "Ю"], "название": ["Север", "Юг"]})
    j = run1("join_tables", {"on": "регион"}, sales, inputs=["t", "n"], extra={"n": names})
    assert j["название"].tolist() == ["Север", "Север", "Юг", "Юг", "Юг"]
    a = pd.DataFrame({"k": [1, 2], "v": [1.0, 2.0]})
    b = pd.DataFrame({"k": [2, 3], "v": [20.0, 30.0]})
    c = run1("concat_tables", {"dedupe_on": ["k"], "sort_by": ["k"]}, a, inputs=["t", "b"], extra={"b": b})
    assert c["v"].tolist() == [1.0, 20.0, 30.0]


def test_calc_share_scale(sales):
    out = run1("calc_column", {"out": "x", "op": "div", "left": "сумма", "right_value": 10}, sales)
    assert out["x"].tolist() == [1.0, 2.0, 0.5, 1.5, 3.0]
    out = run1("share_of_total", {"column": "сумма", "out": "доля", "by": "регион", "percent": True}, sales)
    assert out.groupby("регион")["доля"].sum().round(6).tolist() == [100.0, 100.0]
    out = run1("scale_values", {"columns": ["сумма"], "factor": 0.001}, sales)
    assert out["сумма"].iloc[0] == pytest.approx(0.01)


def test_time_shift_and_cumulative(sales):
    out = run1(
        "time_shift",
        {"value": "сумма", "date": "дата", "out": "прирост", "kind": "pct", "step": {"months": 1}, "by": "регион"},
        sales,
    )
    assert out["прирост"].tolist()[1] == pytest.approx(100.0)
    assert np.isnan(out["прирост"].tolist()[0])
    out = run1("cumulative_sum", {"column": "сумма", "out": "нараст", "order_by": "дата", "by": "регион"}, sales)
    assert out.set_index(["регион", "дата"])["нараст"].loc[("Ю", pd.Timestamp("2025-03-01"))] == 50.0
    yoy = pd.DataFrame({"дата": pd.to_datetime(["2024-01-01", "2025-01-01"]), "v": [100.0, 110.0]})
    out = run1("time_shift", {"value": "v", "date": "дата", "out": "г/г", "step": {"years": 1}}, yoy)
    assert out["г/г"].iloc[1] == pytest.approx(10.0)


def test_rolling_mean(sales):
    out = run1("rolling_mean", {"column": "сумма", "out": "ср", "window": 2, "order_by": "дата", "by": "регион"}, sales)
    assert out.set_index(["регион", "дата"])["ср"].loc[("Ю", pd.Timestamp("2025-03-01"))] == pytest.approx(22.5)


def test_resample_ffill_calendar_and_flags():
    df = pd.DataFrame({"d": pd.to_datetime(["2025-01-10", "2025-01-20", "2025-02-15"]), "v": [1.0, 3.0, 5.0]})
    out = run1(
        "resample_period",
        {"date": "d", "aggs": {"avg": ["v", "mean"], "eop": ["v", "last"]}, "fill": "ffill_calendar"},
        df,
    )
    # январь: 10–19 → 1, 20–31 → 3 (10 и 12 дней)
    assert out["avg"].iloc[0] == pytest.approx((10 * 1 + 12 * 3) / 22)
    assert out["eop"].tolist() == [3.0, 5.0]
    assert out["_неполный_период"].tolist() == [True, True]


def test_round_modes():
    df = pd.DataFrame({"v": [68.06045, 87.44994999999996, 2.5]})
    even = run1("round_values", {"columns": ["v"], "digits": 4}, df)["v"].tolist()
    up = run1("round_values", {"columns": ["v"], "digits": 4, "mode": "half_up"}, df)["v"].tolist()
    assert even[:2] == [68.0604, 87.45]
    assert up[:2] == [68.0605, 87.45]
    assert run1("round_values", {"columns": ["v"], "digits": 0}, df)["v"].iloc[2] == 2.0
    binary = run1("round_values", {"columns": ["v"], "digits": 4, "mode": "binary"}, pd.DataFrame({"v": [75.47295]}))[
        "v"
    ].iloc[0]
    assert binary == round(75.47295, 4)


def test_split_multipliers_and_currency():
    df = pd.DataFrame({"дата": [1, 2], "10 BEF": [12.0, 14.0], "USD": [4.0, 4.1]})
    out = run1("split_multiplier_columns", {}, df)
    assert list(out.columns) == ["дата", "BEF", "USD"] and out["BEF"].tolist() == [1.2, 1.4]
    rates = pd.DataFrame({"дата": [1, 2], "курс": [2.0, 4.0]})
    conv = run1(
        "convert_currency",
        {"on": "дата", "columns": ["USD"], "rate_col": "курс"},
        df,
        inputs=["t", "r"],
        extra={"r": rates},
    )
    assert conv["USD"].tolist() == [2.0, 1.025]


def test_lookup_fill_sort_dedupe(sales):
    out = run1("lookup_values", {"column": "регион", "mapping": {"С": "Север"}, "out": "имя"}, sales)
    assert out["имя"].tolist()[:2] == ["Север", "Север"] and pd.isna(out["имя"].iloc[2])
    out = run1("fill_missing", {"columns": ["имя"], "value": "—"}, out)
    assert out["имя"].iloc[2] == "—"
    out = run1("sort_rows", {"by": "сумма", "ascending": False}, sales)
    assert out["сумма"].iloc[0] == 30.0
    out = run1("drop_duplicates", {"subset": ["регион"], "keep": "last"}, sales)
    assert out["сумма"].tolist() == [20.0, 30.0]


def test_add_period_columns(sales):
    out = run1("add_period_columns", {"period": "дата"}, sales)
    assert out["год"].iloc[0] == 2025 and out["месяц"].iloc[1] == "февраль"


def test_clear_errors(sales):
    with pytest.raises(ScenarioError, match="нет столбцов «нет такого»"):
        run1("sort_rows", {"by": "нет такого"}, sales)
    with pytest.raises(ScenarioError, match="обязательный параметр"):
        run1("sort_rows", {}, sales)
    with pytest.raises(ScenarioError, match="нет входной таблицы"):
        run1("sort_rows", {"by": "сумма"}, sales, inputs=["нет"])
    with pytest.raises(KeyError, match="Неизвестная операция"):
        run1("колдовство", {}, sales)


def test_vote_period():
    y, m, d, conflict = rt.vote_period(
        ["2021 май айына", "Average price for April20211", "Средняя цена за апрель 20211"]
    )
    assert (y, m, d, conflict) == (2021, 4, None, True)


def test_extract_labeled(tmp_path):
    wb = openpyxl.Workbook()
    for name, days, extra_block in [("январь_2025", [10, 31], False), ("февраль_2025", [3], True)]:
        ws = wb.create_sheet(name)
        ws["A1"] = f"Цены в {name}"
        prev = "декабрь 2024" if name.startswith("январь") else "январь 2025"
        month = name.split("_")[0]
        ws.append([])
        ws.append(
            [None, f"Средняя цена за {prev}"] + [f"{d} {month}" for d in days] + [f"Средняя цена за {month} 2025"]
        )
        ws.append(["Товар А-1"])
        ws.append(["Итого по стране", 50.0] + [51.0] * len(days) + [51.5 if not extra_block else 52.5])
        ws.append(["г. Альфа", 49.0] + [50.0] * len(days) + [50.0])
        if extra_block:
            ws.append(["Товар А-3"])
            ws.append(["Итого по стране", 40.0, 40.0, 40.0])
        ws.append(["Прочие"])
        ws.append(["Итого по стране", 60.0] + [61.0] * len(days) + [61.5])
    del wb["Sheet"]
    p = tmp_path / "b.xlsx"
    wb.save(p)
    df = rt.extract_labeled(p, blocks={"А-1": "А-1", "ПТ": "прочие"}, row_contains="итого по стране")
    assert df.attrs["issues"] == []
    got = df.set_index(["период", "блок"])["значение"].to_dict()
    assert got == {
        (pd.Timestamp(2025, 1, 1), "А-1"): 51.5,
        (pd.Timestamp(2025, 1, 1), "ПТ"): 61.5,
        (pd.Timestamp(2025, 2, 1), "А-1"): 52.5,
        (pd.Timestamp(2025, 2, 1), "ПТ"): 61.5,
    }
    # в феврале есть только 3-е число → месяц неполный; блок А-3 не попал в результат
    flags = df.groupby("период")["_неполный_период"].first().to_dict()
    assert flags == {pd.Timestamp(2025, 1, 1): False, pd.Timestamp(2025, 2, 1): True}


def test_every_op_is_a_runtime_function_with_matching_params():
    """Одна форма операции: функция в runtime.py, параметры = её аргументы (с учётом aliases)."""
    import inspect

    for spec in registry.REGISTRY.values():
        fn = getattr(rt, spec.func, None)
        assert callable(fn), f"{spec.name}: нет функции {spec.func} в runtime.py"
        assert spec.func in rt.HELPER_DEPS, f"{spec.name}: {spec.func} не описана в HELPER_DEPS"
        sig = inspect.signature(fn)
        n_in = 0 if spec.n_inputs == 0 else (1 if spec.n_inputs == "many" else int(spec.n_inputs))
        args = list(sig.parameters)[n_in:]
        for p, (_, required) in spec.params.items():
            arg = spec.aliases.get(p, p)
            assert arg in args, f"{spec.name}: параметр «{p}» — у {spec.func} нет аргумента «{arg}»"
            has_default = sig.parameters[arg].default is not inspect.Parameter.empty
            assert required or has_default, f"{spec.name}: необязательный «{p}» без значения по умолчанию"
