"""Финальный шаг: найденную таблицу привести к форме эталона (период «с», округление, подписи, порядок)."""

from __future__ import annotations

import itertools
import re

import numpy as np
import pandas as pd

from ...i18n import _
from ...knowledge import canon, is_learned
from ...model import Step, period_start
from ...names import FLAG_NOT_OBSERVED
from ...ops import runtime as rt
from ...text import normalize
from .common import FLAG
from .evaluate import State
from .spec import Spec

DEFAULT_DIM_NAME = {"year": "год", "month": "месяц", "date": "период", "quarter": "квартал"}


def _dim_names(spec: Spec) -> list[tuple[str, str]]:
    """(имя в результате, вид) для каждой подписи эталона по порядку."""
    t = spec.target
    out = []
    for i, d in enumerate(t.dims):
        kind = t.profile.column(d).kind
        name = d if not d.startswith("[") else DEFAULT_DIM_NAME.get(kind, f"подпись{i + 1}")
        out.append((name, kind))
    return out


def derive_period_format(labels: list, periods: list[str]) -> str | None:
    """Образец подписи периода по эталону: «I кв. 2025» → "{qr} кв. {y}", «2025 Q1» → "{y} Q{q}".

    Образец строится по первой подписи и проверяется на всех: если хоть одна не совпала — None."""
    roman = {1: "I", 2: "II", 3: "III", 4: "IV"}
    pairs = [(str(lb).strip(), p) for lb, p in zip(labels, periods) if lb is not None and str(lb).strip() and p]
    if not pairs:
        return None
    lab, key = pairs[0]
    start = pd.Timestamp(period_start(key))
    y, q = start.year, start.quarter
    fmt = lab.replace("{", "{{").replace("}", "}}")
    fmt = re.sub(rf"(?<!\d){y}(?!\d)", "{y}", fmt, count=1)
    if re.search(rf"(?<![A-Za-zІі]){roman[q]}(?![A-Za-zІі])", fmt):
        fmt = re.sub(rf"(?<![A-Za-zІі]){roman[q]}(?![A-Za-zІі])", "{qr}", fmt, count=1)
    else:
        fmt = re.sub(rf"(?<![\d{{]){q}(?![\d}}])", "{q}", fmt, count=1)
    for lb, p in pairs:
        d = pd.Timestamp(period_start(p))
        name = rt.MONTHS_RU[d.month][0]
        try:
            text = fmt.format(
                y=d.year,
                q=d.quarter,
                qr=roman[d.quarter],
                m=d.month,
                mm=f"{d.month:02d}",
                mon=name,
                Mon=name.capitalize(),
            )
        except (KeyError, IndexError, ValueError):
            return None
        if text != lb:
            return None
    return fmt


def _month_is_number(spec: Spec) -> bool:
    t = spec.target
    return any(t.profile.column(d).kind == "month" and pd.api.types.is_numeric_dtype(t.frame[d]) for d in t.dims)


def finish_steps(st: State, spec: Spec) -> list[Step]:
    """Из найденной таблицы — в форму эталона: период «с», округление/масштаб,
    подписи (год/месяц/дата/категории), порядок строк и столбцов."""
    ev, al = st.ev, st.ev.al
    steps: list[Step] = []
    cur = st.name
    n = itertools.count(1)

    def add(op, params, why):
        nonlocal cur
        o = f"fin{next(n)}"
        steps.append(Step(op, o, [cur], params, why))
        cur = o

    pcol = al.period[1] if al.period and al.period[0] == "date" else None
    if spec.gran == "quarter" and al.period and al.period[0] == "text":
        # квартал записан текстом («I кв. 2025») — сначала в дату, дальше как обычно
        add(
            "parse_periods",
            {"column": al.period[1], "out": "период_дата"},
            _("периоды в источнике записаны текстом — читаем их как даты"),
        )
        pcol = "период_дата"
    if spec.has_period and pcol:
        add(
            "filter_rows",
            {"column": pcol, "cond": "ge", "value": {"$param": "PERIOD_FROM"}},
            _("эталон начинается с этого периода; новые периоды будут добавляться"),
        )
    elif not spec.has_period and al.cats:
        c, d = al.cats[0], spec.cat_dims[0]
        vals = sorted({v for v in st.df[c].dropna() if canon(v) in spec.cat_values[d]}, key=str)
        if len(vals) < st.df[c].nunique():
            add("filter_rows", {"column": c, "cond": "in", "value": vals}, _("строки, которые есть в эталоне"))

    scales: dict[float, list[str]] = {}
    rounds: dict[tuple, list[str]] = {}
    for mm in ev.measures.values():
        bucket = (
            scales.setdefault(mm.param, [])
            if mm.kind == "scale"
            else rounds.setdefault(mm.param, [])
            if mm.kind == "round"
            else None
        )
        if bucket is not None and mm.col not in bucket:
            bucket.append(mm.col)
    # неполные периоды (например, квартал, где есть только октябрь), которых нет в эталоне, — отбросить
    if FLAG in st.df.columns and al.rows:
        flagged = set(np.flatnonzero(st.df[FLAG].fillna(False).to_numpy(dtype=bool)))
        used_rows = {r for r in al.rows if r is not None}
        if flagged and not (flagged & used_rows):
            add(
                "filter_rows",
                {"column": FLAG, "cond": "eq", "value": False},
                _("неполные периоды (данные есть не за весь период) в эталон не входят"),
            )
    blanks = [mm.col for mm in ev.measures.values() if mm.zeros_for_blanks]
    if blanks:
        cols = list(dict.fromkeys(mm.col for mm in ev.measures.values()))
        add(
            "blank_zero_rows",
            {"columns": cols},
            _("в источнике за ещё не заполненные периоды стоят нули, а в эталоне — пусто"),
        )
    for k, cols in scales.items():
        add("scale_values", {"columns": cols, "factor": k}, _("в эталоне другой масштаб"))
    for (d, mode), cols in rounds.items():
        add(
            "round_values",
            {"columns": cols, "digits": d, "mode": mode},
            _("в эталоне значения округлены до {d} знаков", d=d),
        )

    dims = _dim_names(spec)
    sel: dict[str, str] = {}
    kinds = [k for _, k in dims]
    name_of = {k: nm for nm, k in dims}
    qdims = [(nm, d) for (nm, k), d in zip(dims, spec.target.dims) if k == "quarter"]
    if pcol and qdims:
        t = spec.target
        if "year" in kinds:
            add(
                "add_period_columns",
                {"period": pcol, "year": name_of["year"], "month": None},
                _("в эталоне есть столбец года"),
            )
            sel[name_of["year"]] = name_of["year"]
        for nm, d in qdims:
            if pd.api.types.is_numeric_dtype(t.frame[d]):
                add(
                    "add_period_columns",
                    {"period": pcol, "year": None, "month": None, "quarter": nm},
                    _("в эталоне квартал записан номером"),
                )
            else:
                fmt = derive_period_format(t.frame[d].tolist(), t.periods)
                if fmt is None:
                    fmt = "{qr} кв. {y}"
                add(
                    "format_period",
                    {"period": pcol, "out": nm, "fmt": fmt},
                    _("в эталоне квартал подписан так: «{x}»", x=next((v for v in t.frame[d] if v is not None), "")),
                )
            sel[nm] = nm
    elif pcol:
        if "year" in kinds or "month" in kinds:
            mnum = "month" in kinds and _month_is_number(spec)
            p = {
                "period": pcol,
                "year": name_of.get("year", "год"),
                "month": name_of.get("month") if "month" in kinds else None,
            }
            if mnum:
                p["month_style"] = "number"
            add(
                "add_period_columns",
                p,
                _("в эталоне строки подписаны годом")
                + ((_(" и номером месяца") if mnum else _(" и названием месяца")) if "month" in kinds else ""),
            )
            sel[name_of.get("year", "год")] = name_of.get("year", "год")
            if "month" in kinds:
                sel[name_of["month"]] = name_of["month"]
        if "date" in kinds:
            sel[pcol] = name_of["date"]
    elif al.period and al.period[0] in ("ym", "yq"):
        sel[al.period[1]] = name_of.get("year", "год")
        sel[al.period[2]] = name_of.get(
            "month" if al.period[0] == "ym" else "quarter", "месяц" if al.period[0] == "ym" else "квартал"
        )
    elif al.period:
        k = "year" if "year" in kinds else ("date" if "date" in kinds else None)
        if k:
            sel[al.period[1]] = name_of[k]
    cat_names = [nm for nm, k in dims if k in ("category", "text")]
    for c, nm, d in zip(al.cats, cat_names, spec.cat_dims):
        sel[c] = nm
        # синонимы из «Знаний»: в результате — написание эталона
        target_text = {}
        for v in spec.target.frame[d].dropna():
            target_text.setdefault(canon(v), v)
        mapping = {}
        for v in st.df[c].dropna().unique():
            if isinstance(v, str) and canon(v) in target_text and normalize(v) != normalize(target_text[canon(v)]):
                mapping[v] = target_text[canon(v)]
        if mapping:
            add(
                "replace_values",
                {"column": c, "mapping": mapping},
                _("в источнике и эталоне по-разному написаны одни и те же категории (узнаны по совпадающим числам)")
                if any(is_learned(v) for v in mapping)
                else _("в источнике и эталоне по-разному написаны одни и те же категории (лист «Синонимы» в Знаниях)"),
            )
    if pcol:
        add("sort_rows", {"by": pcol}, _("строки эталона идут по порядку периодов"))

    used = set()
    for m in spec.measures:
        mm = ev.measures[m]
        if mm.col in used:  # один столбец на два показателя — копия под другим именем
            add(
                "calc_column",
                {"out": m, "op": "mul", "left": mm.col, "right_value": 1.0},
                _("тот же столбец нужен ещё раз под другим именем"),
            )
            sel[m] = m
        else:
            sel[mm.col] = m
            used.add(mm.col)
    order = {nm: i for i, nm in enumerate([nm for nm, _ in dims] + spec.measures)}
    sel = dict(sorted(sel.items(), key=lambda kv: order.get(kv[1], 999)))
    if FLAG in st.df.columns:
        sel[FLAG] = FLAG
    if blanks:
        sel[FLAG_NOT_OBSERVED] = FLAG_NOT_OBSERVED
    steps.append(Step("select_columns", "result", [cur], {"columns": sel}, _("столбцы и их порядок — как в эталоне")))
    return steps
