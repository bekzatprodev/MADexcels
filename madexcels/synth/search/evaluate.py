"""Оценка промежуточной таблицы: как находятся строки эталона и какие столбцы дают его показатели."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ...knowledge import canon
from ...model import Step, truncate_period
from ...names import is_service
from ...ops import runtime as rt
from ...text import normalize
from .common import _cov, _scales, is_text
from .spec import Spec

_LEN = {"month": 7, "year": 4, "day": 10, "quarter": 7}


def _quarter_key(s: pd.Series) -> pd.Series:
    d = pd.to_datetime(s)
    return (d.dt.year.astype("Int64").astype(str) + "-Q" + d.dt.quarter.astype("Int64").astype(str)).where(
        d.notna(), ""
    )


@dataclass
class Alignment:
    period: tuple | None  # ("date", col) | ("ym", year_col, month_col) | ("text", col) | None
    cats: list[str]  # столбцы таблицы для категорий эталона (по порядку)
    cover: float
    unique: bool
    rows: list[int | None]  # строка таблицы для каждой строки эталона


@dataclass
class MeasureMatch:
    col: str
    kind: str  # exact / round / scale
    param: object
    coverage: float
    zeros_for_blanks: bool = False  # где в эталоне пусто, в таблице 0 — нужен blank_zero_rows


def _period_options(df: pd.DataFrame, spec: Spec) -> list[tuple[tuple, pd.Series]]:
    if not spec.has_period:
        return [(None, pd.Series([""] * len(df), index=df.index))]
    n = _LEN.get(spec.gran, 7)
    out = []
    for c in df.columns:
        s = df[c]
        if pd.api.types.is_datetime64_any_dtype(s):
            if spec.gran == "quarter":
                out.append((("date", c), _quarter_key(s)))
            else:
                out.append((("date", c), s.dt.strftime("%Y-%m-%d").str[:n].fillna("")))
    years = [
        c
        for c in df.columns
        if pd.api.types.is_numeric_dtype(df[c])
        and not pd.api.types.is_bool_dtype(df[c])
        and df[c].notna().all()
        and len(df)
        and df[c].between(1900, 2100).all()
        and (df[c] % 1 == 0).all()
    ]
    months = [
        c
        for c in df.columns
        if is_text(df[c]) and len(df) and df[c].dropna().map(lambda v: normalize(v) in rt.MONTH_WORDS).all()
    ]
    for y in years:
        for m in months:
            mm = df[m].map(lambda v: rt.MONTH_WORDS.get(normalize(v), 0))
            out.append((("ym", y, m), df[y].astype(int).astype(str) + "-" + mm.map(lambda x: f"{x:02d}")))
    if spec.gran == "year":
        for y in years:
            out.append((("year", y), df[y].astype(int).astype(str)))
    if spec.gran == "quarter":
        for y in years:
            for q in df.columns:
                if q == y or is_service(q):
                    continue
                v = df[q]
                if (
                    pd.api.types.is_numeric_dtype(v)
                    and not pd.api.types.is_bool_dtype(v)
                    and v.notna().all()
                    and len(v)
                    and v.between(1, 4).all()
                    and (v % 1 == 0).all()
                ):
                    qq = v.astype(int).astype(str)
                elif is_text(v) and len(v) and v.dropna().map(lambda x: rt.find_quarter_parts(x) is not None).all():
                    qq = v.map(lambda x: str(rt.find_quarter_parts(x)[1]) if x is not None else "")
                else:
                    continue
                out.append((("yq", y, q), df[y].astype(int).astype(str) + "-Q" + qq))
    for c in df.columns:
        if is_text(df[c]) and len(df) and not is_service(c):
            if spec.gran == "quarter":
                qp = df[c].map(lambda v: rt.find_quarter_parts(v) if v is not None else None)
                if qp.map(lambda p: p is not None and p[0] is not None).all():
                    out.append((("text", c), qp.map(lambda p: f"{p[0]:04d}-Q{p[1]}")))
                    continue
            parts = df[c].map(lambda v: rt.find_period_parts(str(v)) if v is not None else (None,) * 4)
            if parts.map(lambda p: p[0] is not None).all():
                key = parts.map(lambda p: f"{p[0]:04d}" + (f"-{p[1]:02d}" if p[1] else ""))
                if spec.gran == "quarter":
                    key = key.map(lambda k: truncate_period(k, "quarter") if len(k) == 7 else k)
                out.append((("text", c), key.str[:n]))
    return out


def align(df: pd.DataFrame, spec: Spec) -> Alignment:
    best = Alignment(None, [], 0.0, False, [None] * len(spec.keys))
    if df is None or len(df) == 0:
        return best
    obj_cols = [c for c in df.columns if is_text(df[c]) and not is_service(c)]
    for popt, pkey in _period_options(df, spec):
        used = set(popt[1:]) if popt else set()
        cats = []
        for d in spec.cat_dims:
            tv = spec.cat_values[d]
            cands = [(len(tv & set(df[c].dropna().map(canon))), c) for c in obj_cols if c not in used and c not in cats]
            cands = [x for x in cands if x[0] >= max(1, 0.5 * len(tv))]
            if not cands:
                cats = None
                break
            cats.append(max(cands, key=lambda x: x[0])[1])
        if cats is None:
            continue
        parts = [pkey] if spec.has_period else []
        parts += [df[c].map(canon) for c in cats]
        keys = list(zip(*[p.tolist() for p in parts])) if parts else [()] * len(df)
        pos: dict[tuple, int] = {}
        dup = set()
        for i, k in enumerate(keys):
            if k in pos:
                dup.add(k)
            pos[k] = i
        rows = [pos.get(k) if k not in dup else None for k in spec.keys]
        found = sum(1 for k in spec.keyset if k in pos)
        cover = found / len(spec.keyset) if spec.keyset else 0.0
        unique = not (dup & spec.keyset)
        cand = Alignment(popt, cats, cover, unique, rows)
        if (cand.cover, cand.unique) > (best.cover, best.unique):
            best = cand
    return best


def match_measures(df: pd.DataFrame, al: Alignment, spec: Spec, used_for_keys: set) -> dict[str, MeasureMatch]:
    idx = np.array([r if r is not None else -1 for r in al.rows])
    rows_ok = idx >= 0
    out: dict[str, MeasureMatch] = {}
    num = [
        c
        for c in df.columns
        if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c]) and c not in used_for_keys
    ]
    for c in num:
        col = df[c].to_numpy(dtype=float)
        vals = np.where(rows_ok, col[np.clip(idx, 0, None)], np.nan) if len(col) else np.full(len(idx), np.nan)
        for m in spec.measures:
            t = spec.values[m]
            best = out.get(m)
            cands = [(_cov(vals, t, rows_ok), "exact", None)]
            if (best is None or best.coverage < 1) and cands[0][0] < 1:
                d = spec.digits[m]
                # быстрая грубая проверка: близко ли вообще (в пределах округления)
                near = float((rows_ok & (np.abs(vals - t) <= 0.5 * 10 ** -min(d, 9) + 1e-9)).sum()) / max(1, len(t))
                if d < 10 and near >= 0.5:
                    for mode in ("half_even", "half_up", "binary"):
                        r = rt.round_values(pd.DataFrame({"v": vals}), ["v"], d, mode)["v"].to_numpy()
                        cands.append((_cov(r, t, rows_ok), "round", (d, mode)))
                for k in _scales():
                    cands.append((_cov(vals * k, t, rows_ok), "scale", k))
            cov, kind, param = max(cands, key=lambda x: (x[0], x[1] == "exact"))
            if cov > 0 and (best is None or cov > best.coverage + 1e-12):
                zeros = bool((rows_ok & np.isnan(t) & (vals == 0)).any())
                out[m] = MeasureMatch(c, kind, param, cov, zeros)
    return out


@dataclass
class Eval:
    al: Alignment
    measures: dict[str, MeasureMatch]
    score: float
    h: int
    goal: bool


def evaluate(df: pd.DataFrame, spec: Spec) -> Eval:
    al = align(df, spec)
    used = set()
    if al.period:
        used |= set(al.period[1:])
    used |= set(al.cats)
    ms = match_measures(df, al, spec, used)
    mcov = [ms[m].coverage if m in ms else 0.0 for m in spec.measures]
    keys_ok = al.cover == 1.0 and al.unique
    all_m = all(c == 1.0 for c in mcov)
    # Оценка остатка не больше 1: одна операция (например, смена периодичности) может
    # сразу исправить и ключи, и показатели, а самая дешёвая операция стоит 1.0.
    # Так оценка допустима, и первое найденное решение — самое дешёвое.
    h = 0 if (keys_ok and all_m) else 1
    score = al.cover * (0.5 if not al.unique else 1.0) * (sum(mcov) / len(mcov) if mcov else 0.0)
    return Eval(al, ms, score, h, keys_ok and all_m)


@dataclass
class State:
    name: str
    df: pd.DataFrame
    steps: list[Step]  # все шаги, включая чтение
    g: float
    ev: Eval
    depth: int  # число преобразований (без чтения)
    sources_used: set = field(default_factory=set)

    @property
    def f(self) -> float:
        return self.g + self.ev.h
