"""Профилирование таблиц: признаки каждого столбца и таблицы в целом.

Профиль нужен модулю сопоставления: по нему видно, какие столбцы похожи на
измерения (категории, даты, годы), какие на показатели (числа), что
является ключом и с какой периодичностью идут даты.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from itertools import combinations
from typing import Any

import numpy as np
import pandas as pd

from ..ops import runtime as rt
from ..periods import MONTH_WORDS
from ..reader.tables import BLOCK_COL, ROW_COL
from ..text import normalize

# Подсказки о единицах и масштабе в названиях столбцов.
UNIT_HINTS = [
    (r"\bмлрд\b|\bbillion\b|\bbn\b", "scale", 1e9),
    (r"\bмлн\b|\bmillion\b|\bmln\b", "scale", 1e6),
    (r"\bтыс\b|\bthousand\b|\bths\b", "scale", 1e3),
    (r"%|процент|percent", "unit", "%"),
    (r"\bсом|\bkgs\b|\bsom", "currency", "KGS"),
    (r"\busd\b|доллар", "currency", "USD"),
    (r"\beur\b|евро", "currency", "EUR"),
    (r"\brub\b|рубл", "currency", "RUB"),
    (r"\bkzt\b|тенге", "currency", "KZT"),
    (r"\bcny\b|юан", "currency", "CNY"),
    (r"литр|liter|litre", "unit", "литр"),
]


@dataclass
class ColumnProfile:
    name: str
    kind: str  # number / date / year / month / text / category / empty
    role: str  # dimension / measure / service
    n: int
    n_unique: int
    missing_share: float
    min: Any = None
    max: Any = None
    mean: float | None = None
    integer: bool = False
    periodicity: str = ""  # day / week / month / quarter / year / irregular
    period_gaps: int = 0  # пропущенные периоды при регулярной периодичности
    hints: dict[str, Any] = field(default_factory=dict)
    is_key: bool = False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for k in ("min", "max"):
            if isinstance(d[k], pd.Timestamp):
                d[k] = d[k].strftime("%Y-%m-%d")
        return d


@dataclass
class TableProfile:
    n_rows: int
    n_cols: int
    columns: list[ColumnProfile]
    keys: list[list[str]]  # одиночные и составные ключи
    dimensions: list[str]
    measures: list[str]

    def column(self, name: str) -> ColumnProfile:
        return next(c for c in self.columns if c.name == name)


def _unit_hints(name: str) -> dict[str, Any]:
    t = normalize(name)
    out: dict[str, Any] = {}
    for rx, k, v in UNIT_HINTS:
        if k not in out and re.search(rx, t):
            out[k] = v
    return out


def _periodicity(dates: pd.Series) -> tuple[str, int]:
    d = pd.Series(pd.to_datetime(dates.dropna().unique())).sort_values()
    if len(d) < 3:
        return "", 0
    diffs = d.diff().dropna().dt.days
    med = float(diffs.median())
    if med <= 1.5:
        kind = "day"
    elif 6 <= med <= 8:
        kind = "week"
    elif 27 <= med <= 32:
        kind = "month"
    elif 88 <= med <= 93:
        kind = "quarter"
    elif 360 <= med <= 370:
        kind = "year"
    else:
        return "irregular", 0
    if kind == "day":
        # рабочие дни: пропуски по выходным не считаем
        full = (
            pd.bdate_range(d.iloc[0], d.iloc[-1])
            if (d.dt.day_of_week < 5).all()
            else pd.date_range(d.iloc[0], d.iloc[-1])
        )
        gaps = len(set(full) - set(d))
    elif kind == "week":
        gaps = int((diffs > 8).sum())
    else:
        periods = d.dt.to_period(kind[0].upper() if kind != "month" else "M")
        full = pd.period_range(periods.iloc[0], periods.iloc[-1], freq=periods.iloc[0].freq)
        gaps = len(set(full) - set(periods))
    return kind, gaps


def profile_column(name: str, s: pd.Series) -> ColumnProfile:
    n = len(s)
    nonnull = s.dropna()
    if not (pd.api.types.is_numeric_dtype(nonnull) or pd.api.types.is_datetime64_any_dtype(nonnull)):
        nonnull = nonnull[nonnull.astype(str).str.strip() != ""]
    missing = 1 - (len(nonnull) / n) if n else 0.0
    n_unique = int(nonnull.nunique())
    hints = _unit_hints(name)

    if name in (ROW_COL,):
        return ColumnProfile(name, "number", "service", n, n_unique, missing)
    if len(nonnull) == 0:
        return ColumnProfile(name, "empty", "service", n, 0, 1.0, hints=hints)

    if pd.api.types.is_datetime64_any_dtype(nonnull) or all(isinstance(v, pd.Timestamp) for v in nonnull):
        d = pd.to_datetime(nonnull)
        per, gaps = _periodicity(d)
        return ColumnProfile(
            name,
            "date",
            "dimension",
            n,
            n_unique,
            missing,
            d.min(),
            d.max(),
            periodicity=per,
            period_gaps=gaps,
            hints=hints,
        )

    num = pd.to_numeric(nonnull, errors="coerce")
    if num.notna().all():
        integer = bool(np.all(np.isclose(num, np.round(num))))
        if integer and num.between(1900, 2100).all():
            return ColumnProfile(
                name,
                "year",
                "dimension",
                n,
                n_unique,
                missing,
                int(num.min()),
                int(num.max()),
                integer=True,
                hints=hints,
            )
        return ColumnProfile(
            name,
            "number",
            "measure",
            n,
            n_unique,
            missing,
            float(num.min()),
            float(num.max()),
            float(num.mean()),
            integer=integer,
            hints=hints,
        )

    texts = nonnull.astype(str).map(normalize)
    if nonnull.astype(str).map(lambda v: rt.find_quarter_parts(v) is not None).mean() > 0.9:
        return ColumnProfile(name, "quarter", "dimension", n, n_unique, missing, hints=hints)
    if texts.isin(MONTH_WORDS.keys()).mean() > 0.9:
        return ColumnProfile(name, "month", "dimension", n, n_unique, missing, hints=hints)
    kind = "category" if n_unique <= max(20, 0.5 * len(nonnull)) else "text"
    return ColumnProfile(name, kind, "dimension", n, n_unique, missing, hints=hints)


def _looks_quarterly(df: pd.DataFrame, ycol: str, col: str) -> bool:
    """Номера 1–4 после года — кварталы: так написано в шапке, или в году не больше 4 строк и есть полный год."""
    if re.search(r"кв|quart|чейрек", normalize(col)):
        return True
    if re.search(r"мес|month|ай", normalize(col)):
        return False
    try:
        g = df.groupby(df[ycol])[col]
    except Exception:  # noqa: BLE001
        return False
    sizes = g.size()
    return bool((sizes <= 4).all() and (g.nunique() == 4).any())


def profile_table(df: pd.DataFrame, max_key_size: int = 3) -> TableProfile:
    cols = [profile_column(str(c), df[c]) for c in df.columns]
    # номер месяца (1..12) или квартала (1..4) сразу после столбца года — это подпись, а не показатель
    for prev, c in zip(cols, cols[1:]):
        if not (
            prev.kind == "year"
            and c.kind == "number"
            and c.integer
            and c.min is not None
            and 1 <= c.min
            and c.n_unique >= 2
            and c.missing_share == 0
        ):
            continue
        if c.max <= 4 and _looks_quarterly(df, prev.name, c.name):
            c.kind, c.role = "quarter", "dimension"
        elif c.max <= 12:
            c.kind, c.role = "month", "dimension"
    dims = [c.name for c in cols if c.role == "dimension"]
    measures = [c.name for c in cols if c.role == "measure"]

    keys: list[list[str]] = []
    n = len(df)
    for c in cols:
        if c.role == "dimension" and c.missing_share == 0 and c.n_unique == n and n > 0:
            c.is_key = True
            keys.append([c.name])
    if not keys and n > 0:
        cand = [d for d in dims if df[d].notna().all()]
        if BLOCK_COL in df.columns and BLOCK_COL not in cand:
            cand.insert(0, BLOCK_COL)
        for size in range(2, max_key_size + 1):
            for combo in combinations(cand, size):
                if not df.duplicated(subset=list(combo)).any():
                    keys.append(list(combo))
            if keys:
                break
    return TableProfile(n, df.shape[1], cols, keys, dims, measures)
