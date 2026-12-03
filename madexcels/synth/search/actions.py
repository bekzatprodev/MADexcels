"""Возможные следующие шаги перебора — с параметрами, которые подсказывают данные и эталон."""

from __future__ import annotations

import itertools

import numpy as np
import pandas as pd

from ...config import DEFAULTS as TH
from ...dictionary import PLUGINS, Context
from ...i18n import _
from ...model import Step
from ...names import is_service
from ...ops import runtime as rt
from ...text import fold
from .common import (
    AGG_FUNCS,
    _coarse_freq,
    _cov,
    _date_cols,
    _mentioned,
    _num_cols,
    _obj_cols,
    _scales,
    _trailing_zero_rows,
)
from .evaluate import Eval, State
from .spec import Spec


def actions(
    st: State, spec: Spec, sources: dict[str, pd.DataFrame], plans: dict[str, list[str]]
) -> list[tuple[Step, str]]:
    """Возможные следующие шаги: (шаг без входов/выхода, комментарий)."""
    df, ev = st.df, st.ev
    out: list[tuple[Step, str]] = []
    nums, objs, dates = _num_cols(df), _obj_cols(df), _date_cols(df)

    # склейка с таблицей того же вида из другого файла
    for name, other in sources.items():
        if name in st.sources_used:
            continue
        o_dates, o_nums = set(_date_cols(other)), set(_num_cols(other))
        same_kind = bool(dates) and dates[0] in o_dates and bool(set(nums) & o_nums)
        if same_kind and st.depth == 0:
            out.append(
                (
                    Step("concat_tables", "", [st.name, name], {"dedupe_on": dates[:1], "sort_by": dates[:1]}),
                    _("в другом файле таблица того же вида (те же даты и показатели) — продолжение ряда"),
                )
            )
        common = [
            c for c in df.columns if c in other.columns and not is_service(c) and c not in nums and c not in dates
        ]
        if common and not same_kind:
            out.append(
                (
                    Step("join_tables", "", [st.name, name], {"on": common, "how": "left"}),
                    _("у таблиц общие столбцы-ключи {x}", x=", ".join(common)),
                )
            )

    # фильтр по категории, значения которой упомянуты в эталоне
    for c in objs:
        vals = df[c].dropna().unique().tolist()
        if not 2 <= len(vals) <= 50:
            continue
        keep = [v for v in vals if _mentioned(fold(v), spec.texts)]
        if keep and len(keep) < len(vals):
            out.append(
                (
                    Step("filter_rows", "", [st.name], {"column": c, "cond": "in", "value": keep}),
                    _("в эталоне есть только {x}", x=", ".join(map(str, keep[:5]))),
                )
            )

    # столбцы-периоды → строки
    per_cols = [c for c in df.columns if rt.find_period_parts(str(c))[0] is not None and c in nums]
    if len(per_cols) >= 3:
        ids = [c for c in df.columns if c not in per_cols and not is_service(c)]
        out.append(
            (
                Step(
                    "unpivot",
                    "",
                    [st.name],
                    {"id_vars": ids, "value_vars": per_cols, "var_name": "период_текст", "value_name": "значение"},
                ),
                _("периоды записаны столбцами, а в эталоне — строками"),
            )
        )

    # нули-заготовки в конце ряда (будущие месяцы шаблона) — это «нет данных», а не значения
    if dates and nums and st.depth == 0:
        z = _trailing_zero_rows(df, dates[0], nums)
        if z:
            out.append(
                (
                    Step("blank_zero_rows", "", [st.name], {"columns": nums}),
                    _("в конце ряда {z} строк(и), где все показатели равны 0 — это незаполненные периоды", z=z),
                )
            )

    pivot_cols = _pivot_columns(df, spec, ev)
    if (not ev.al.unique or ev.al.cover < 1) and spec.has_period and spec.gran == "day":
        # эталон по дням, а в таблице одна дата на месяц (год): растянуть значение на дни
        for d in dates:
            freq = _coarse_freq(df[d])
            if freq:
                out.append(
                    (
                        Step("spread_to_days", "", [st.name], {"date": d, "freq": freq}),
                        _(
                            "в эталоне строки по дням, а здесь одно значение на {x} — значение периода повторяется в каждом его дне",
                            x=_("месяц") if freq == "M" else _("год"),
                        ),
                    )
                )
    if not ev.al.unique or ev.al.cover < 1:
        # по датам → к периоду эталона
        if spec.has_period and dates and spec.gran in ("month", "quarter", "year"):
            d = dates[0]
            if nums:
                for fill in (None, "ffill_calendar"):
                    funcs = AGG_FUNCS if fill is None else ["mean", "last", "first"]
                    aggs = {f"{c}|{fn}": [c, fn] for c in nums for fn in funcs}
                    for by in (
                        [None]
                        + ([list(ev.al.cats)] if ev.al.cats else [])
                        + [list(ev.al.cats) + [c] for c in pivot_cols]
                    ):
                        p = {
                            "date": d,
                            "aggs": aggs,
                            "freq": {"month": "M", "quarter": "Q", "year": "Y"}[spec.gran],
                            "out_date": "период",
                        }
                        if fill:
                            p["fill"] = fill
                        if by:
                            p["by"] = by
                        out.append(
                            (
                                Step("resample_period", "", [st.name], p),
                                _("в эталоне итоги за период")
                                + (_(" (значение действует до следующей даты)") if fill else ""),
                            )
                        )
        # по категориям (и периоду из года/месяца)
        by = []
        if ev.al.period and ev.al.period[0] in ("ym", "yq", "year", "text"):
            by += list(ev.al.period[1:])
        by += [c for c in ev.al.cats if c not in by]
        for extra in [[]] + [[c] for c in pivot_cols]:
            b = by + extra
            if b and nums:
                aggs = {f"{c}|{fn}": [c, fn] for c in nums if c not in b for fn in AGG_FUNCS}
                out.append(
                    (
                        Step("group_aggregate", "", [st.name], {"by": b, "aggs": aggs}),
                        _("в эталоне одна строка на {x}", x=", ".join(b)),
                    )
                )

    # сводная: значения категории — столбцы эталона
    if len(spec.measures) >= 2:
        key_cols = (list(ev.al.period[1:]) if ev.al.period else []) + list(ev.al.cats)
        for c in pivot_cols:
            index = key_cols or [x for x in df.columns if x not in nums and x != c and not is_service(x)][:1]
            if not index:
                continue
            dup = df.duplicated(subset=index + [c]).any()
            for v in nums:
                for agg in ["first"] if not dup else ["sum", "mean"]:
                    out.append(
                        (
                            Step(
                                "pivot_wide", "", [st.name], {"index": index, "columns": c, "values": v, "aggfunc": agg}
                            ),
                            _("в эталоне значения «{c}» — отдельные столбцы", c=c),
                        )
                    )

    # вычисления — только если строки эталона уже однозначно находятся в таблице
    # и на них вычисление сразу даёт нужные числа
    if ev.al.cover > 0.5 and ev.al.unique and len(df) <= TH.calc_max_rows_per_target * max(1, len(spec.keys)):
        out += _guided_calcs(st, spec)
    out += _dictionary_actions(st, spec)
    return out


def _fits_factory(st: State, spec: Spec):
    """Проверка «этот ряд даёт значения ненайденного показателя на строках эталона»."""
    ev = st.ev
    missing = [m for m in spec.measures if m not in ev.measures or ev.measures[m].coverage < 1]
    idx = np.array([r if r is not None else -1 for r in ev.al.rows])
    ok = idx >= 0

    def fits(series) -> bool:
        if not ok.any() or not missing:
            return False
        v = pd.to_numeric(pd.Series(series), errors="coerce").to_numpy(dtype=float)
        if len(v) != len(st.df):
            return False
        vals = np.where(ok, v[np.clip(idx, 0, None)], np.nan)
        for m in missing:
            t = spec.values[m]
            for k in [1.0] + _scales():
                if _cov(vals * k, t, ok) >= 0.9:
                    return True
            d = spec.digits[m]
            if d < 10 and _cov(np.round(vals, d), t, ok) >= 0.9:
                return True
        return False

    return missing, fits


def _dictionary_actions(st: State, spec: Spec, limit: int = 50) -> list[tuple[Step, str]]:
    """Предложения операций из пользовательского словаря (dictionary/*.py, правило propose)."""

    plugs = [p for p in PLUGINS.values() if p.proposer is not None and p.inputs == 1]
    if not plugs:
        return []
    df, ev = st.df, st.ev
    missing, fits = _fits_factory(st, spec)
    aligned = ev.al.cover > 0.5 and ev.al.unique
    ctx = Context(
        df,
        _num_cols(df),
        _obj_cols(df),
        _date_cols(df),
        list(spec.measures),
        missing,
        spec.gran,
        aligned,
        fits if aligned else (lambda s: False),
    )
    out = []
    for pl in plugs:
        try:
            for i, item in enumerate(pl.proposer(ctx) or []):
                if i >= limit:
                    break
                params, why = item if isinstance(item, tuple) else (item, "")
                out.append((Step(pl.name, "", [st.name], dict(params)), why or _("словарь: {title}", title=pl.title)))
        except Exception:  # noqa: BLE001 — ошибка в правиле не должна ломать перебор
            continue
    return out


def _pivot_columns(df: pd.DataFrame, spec: Spec, ev: Eval) -> list[str]:
    """Текстовые столбцы, значения которых похожи на названия показателей эталона."""
    if len(spec.measures) < 2:
        return []
    key_cols = set((ev.al.period or ())[1:]) | set(ev.al.cats)
    mnames = {fold(m) for m in spec.measures}
    out = []
    for c in _obj_cols(df):
        if c in key_cols:
            continue
        vals = {fold(v) for v in df[c].dropna().unique()}
        if not 2 <= len(vals) <= 60:
            continue
        hit = sum(1 for m in mnames if any(m == v or (len(m) > 2 and (m in v or v in m)) for v in vals))
        if hit >= 2 or len(vals) == len(spec.measures):
            out.append(c)
    return out


def _guided_calcs(st: State, spec: Spec) -> list[tuple[Step, str]]:
    df, ev = st.df, st.ev
    missing = [m for m in spec.measures if m not in ev.measures or ev.measures[m].coverage < 1]
    if not missing:
        return []
    nums = _num_cols(df)
    idx = np.array([r if r is not None else -1 for r in ev.al.rows])
    ok = idx >= 0

    def hits(series: pd.Series) -> bool:
        v = series.to_numpy(dtype=float)
        vals = np.where(ok, v[np.clip(idx, 0, None)], np.nan)
        for m in missing:
            t = spec.values[m]
            for k in [1.0] + _scales():
                if _cov(vals * k, t, ok) >= 0.9:
                    return True
            d = spec.digits[m]
            if d < 10:
                r = np.round(vals, d)
                if _cov(r, t, ok) >= 0.9:
                    return True
        return False

    out = []
    sym = {"add": "+", "sub": "−", "mul": "×", "div": "/"}
    for a, b in itertools.permutations(nums[:12], 2):
        for op in ("add", "sub", "mul", "div"):
            if op in ("add", "mul") and a > b:
                continue
            with np.errstate(all="ignore"):
                s = {"add": df[a] + df[b], "sub": df[a] - df[b], "mul": df[a] * df[b], "div": df[a] / df[b]}[op]
            if hits(s):
                out.append(
                    (
                        Step(
                            "calc_column", "", [st.name], {"out": f"{a} {sym[op]} {b}", "op": op, "left": a, "right": b}
                        ),
                        _("на строках эталона «{a} {x} {b}» даёт нужные значения", a=a, x=sym[op], b=b),
                    )
                )
    date = ev.al.period[1] if ev.al.period and ev.al.period[0] == "date" else None
    by = list(ev.al.cats) or None
    for a in nums[:12]:
        if hits(df[a] / (df.groupby(by)[a].transform("sum") if by else df[a].sum())):
            out.append(
                (
                    Step(
                        "share_of_total", "", [st.name], {"column": a, "out": f"доля {a}", **({"by": by} if by else {})}
                    ),
                    _("на строках эталона доля «{a}» в итоге даёт нужные значения", a=a),
                )
            )
        if date:
            for step, kind in (({"months": 1}, "pct"), ({"years": 1}, "pct"), ({"months": 1}, "diff")):
                try:
                    s = rt.time_shift(df, a, date, "__x", kind=kind, step=step, by=by)["__x"]
                except Exception:
                    continue
                if hits(s):
                    nm = f"{a} {'прирост' if kind == 'pct' else 'разность'} {'г/г' if 'years' in step else 'м/м'}"
                    p = {"value": a, "date": date, "out": nm, "kind": kind, "step": step}
                    if by:
                        p["by"] = by
                    out.append(
                        (
                            Step("time_shift", "", [st.name], p),
                            _("на строках эталона «{nm}» даёт нужные значения", nm=nm),
                        )
                    )
            srt = df.sort_values(date)
            if hits((srt.groupby(by)[a].cumsum() if by else srt[a].cumsum()).reindex(df.index)):
                p = {"column": a, "out": f"{a} нараст.", "order_by": date}
                if by:
                    p["by"] = by
                out.append((Step("cumulative_sum", "", [st.name], p), _("накопленный итог даёт нужные значения")))
    return out
