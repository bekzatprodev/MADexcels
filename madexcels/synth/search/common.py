"""Общие помощники перебора: виды столбцов, допуски, масштабы, упоминания в эталоне."""

from __future__ import annotations

import re

import numpy as np
import pandas as pd

from ...knowledge import extra_scales
from ...names import FLAG_INCOMPLETE, is_service

# порядок важен при равенстве: если на данных совпадают «максимум» и «последнее»
# (растущий ряд), выбирается более употребительное — последнее значение периода
AGG_FUNCS = ["sum", "mean", "last", "first", "max", "min", "count"]


SCALES = [1000.0, 0.001, 100.0, 0.01, 1e6, 1e-6, -1.0]


FLAG = FLAG_INCOMPLETE


def is_text(s: pd.Series) -> bool:
    """Текстовый столбец (в разных версиях pandas это object или str)."""
    return not (
        pd.api.types.is_numeric_dtype(s) or pd.api.types.is_datetime64_any_dtype(s) or pd.api.types.is_bool_dtype(s)
    )


def _cov(vals: np.ndarray, target: np.ndarray, rows_ok: np.ndarray) -> float:
    """Доля значений эталона, которые есть в таблице.

    Пустые ячейки эталона не считаются; но если там, где в эталоне пусто, в таблице
    стоит число (кроме 0 — «нет данных», см. blank_zero_rows), это несовпадение."""
    valid = ~np.isnan(target)
    ok = rows_ok & valid & np.isclose(vals, target, rtol=1e-9, atol=1e-12)
    bad = rows_ok & ~valid & ~np.isnan(vals) & (vals != 0)
    denom = int(valid.sum()) + int(bad.sum())
    return float(ok.sum()) / denom if denom else 0.0


def _num_cols(df):
    return [
        c
        for c in df.columns
        if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c]) and not is_service(c)
    ]


def _obj_cols(df):
    return [c for c in df.columns if is_text(df[c]) and not is_service(c)]


def _date_cols(df):
    return [c for c in df.columns if pd.api.types.is_datetime64_any_dtype(df[c])]


def _trailing_zero_rows(df: pd.DataFrame, date: str, nums: list[str]) -> int:
    """Сколько последних по дате строк, где все показатели равны 0."""
    d = df.sort_values(date)
    vals = d[nums].apply(pd.to_numeric, errors="coerce")
    zero = ((vals.fillna(0) == 0).all(axis=1) & vals.notna().any(axis=1)).to_numpy()
    n = 0
    for z in zero[::-1]:
        if not z:
            break
        n += 1
    return n if 0 < n < len(d) else 0


def _coarse_freq(s: pd.Series) -> str | None:
    """'M', если даты — первые числа месяцев (не больше одной на месяц), 'Y' — для 1 января."""
    d = pd.to_datetime(s.dropna())
    if len(d) < 2 or not (d.dt.day == 1).all():
        return None
    if (d.dt.month == 1).all() and not d.dt.year.duplicated().any():
        return "Y"
    if d.dt.month.isin([1, 4, 7, 10]).all() and not d.dt.to_period("Q").duplicated().any() and d.dt.month.nunique() > 1:
        return "Q"
    if not d.dt.to_period("M").duplicated().any():
        return "M"
    return None


def _scales() -> list[float]:

    return SCALES + [f for f, _ in extra_scales() if f not in SCALES]


def _mentioned(v: str, texts: set[str]) -> bool:
    """Значение упомянуто в эталоне: совпадает с текстом или входит в него отдельным словом."""

    if not v:
        return False
    rx = re.compile(rf"(?<!\w){re.escape(v)}(?!\w)")
    return any(v == t or (len(t) > 2 and t in v) or rx.search(t) for t in texts)
