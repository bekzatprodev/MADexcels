"""Вычисления из других столбцов эталона.

Проверяются гипотезы вида:
- A = B × k (постоянный множитель: доля, пересчёт единиц);
- A = B + C, B − C, B / C, B / C × 100;
- A = доля B в итоге столбца (в %), накопленный итог B;
- A = темп прироста B к прошлому периоду или к тому же периоду прошлого года (в %), разность с прошлым периодом.

Строки сравниваются по периоду эталона; совпадение — с допуском на округление
до числа знаков эталона.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import permutations

import numpy as np
import pandas as pd

from ..config import DEFAULTS as TH
from ..i18n import _
from .target import TargetTable


@dataclass
class CalcMatch:
    formula: str  # человекочитаемая формула
    op: str  # ключ для сценария
    params: dict
    matched: int
    total: int

    @property
    def coverage(self) -> float:
        return self.matched / self.total if self.total else 0.0


def _close(calc: np.ndarray, target: np.ndarray, digits: int) -> np.ndarray:
    """Совпадение с точностью до знаков эталона (или почти точно, если знаков много)."""
    fin = np.isfinite(calc) & np.isfinite(target)
    with np.errstate(invalid="ignore"):
        if digits < 10:
            ok = np.abs(calc - target) <= 0.5 * 10**-digits + 1e-12
        else:
            ok = np.isclose(calc, target, rtol=1e-9, atol=1e-12)
    return fin & ok


def _shift_by_period(t: TargetTable, v: np.ndarray, months: int) -> np.ndarray:
    if t.granularity != "month":
        return np.full(len(v), np.nan)
    # период без года («?-01») на шкалу времени не ставится
    per = pd.PeriodIndex([p if p and not p.startswith("?") else None for p in t.periods], freq="M")
    s = pd.Series(v, index=per)
    s = s[~s.index.duplicated()]
    return s.reindex(per - months).to_numpy()


def match_calc(
    t: TargetTable, col: str, others: list[str], min_coverage: float = TH.calc_min_coverage
) -> list[CalcMatch]:
    a = t.values(col)
    valid = np.isfinite(a)
    n = int(valid.sum())
    if n < 3:
        return []
    d = t.decimals(col)
    out: list[CalcMatch] = []

    def add(formula, op, params, calc):
        m = int((_close(calc, a, d) & valid).sum())
        if m / n >= min_coverage:
            out.append(CalcMatch(formula, op, params, m, n))

    for b in others:
        bv = t.values(b)
        with np.errstate(divide="ignore", invalid="ignore"):
            ratio = a / bv
        r = ratio[np.isfinite(ratio)]
        if len(r) >= 3 and np.allclose(r, r[0], rtol=1e-9) and not np.isclose(r[0], 1.0):
            k = float(r[0])
            add(f"{col} = {b} × {k:g}", "scale", {"column": b, "factor": k}, bv * k)
        add(
            _("{col} = доля {b} в итоге, %", col=col, b=b),
            "share",
            {"column": b, "percent": True},
            bv / np.nansum(bv) * 100,
        )
        add(_("{col} = накопленный итог {b}", col=col, b=b), "cumsum", {"column": b}, np.nancumsum(bv))
        for months, name in ((1, _("прошлому периоду")), (12, _("тому же периоду прошлого года"))):
            prev = _shift_by_period(t, bv, months)
            with np.errstate(divide="ignore", invalid="ignore"):
                add(
                    _("{col} = темп прироста {b} к {name}, %", col=col, b=b, name=name),
                    "growth",
                    {"column": b, "months": months, "kind": "pct"},
                    (bv / prev - 1) * 100,
                )
                add(
                    _("{col} = {b} − {b} за {months} мес. назад", col=col, b=b, months=months),
                    "growth",
                    {"column": b, "months": months, "kind": "diff"},
                    bv - prev,
                )

    for b, c in permutations(others, 2):
        bv, cv = t.values(b), t.values(c)
        with np.errstate(divide="ignore", invalid="ignore"):
            if b < c:
                add(f"{col} = {b} + {c}", "add", {"left": b, "right": c}, bv + cv)
            add(f"{col} = {b} − {c}", "sub", {"left": b, "right": c}, bv - cv)
            add(f"{col} = {b} / {c}", "div", {"left": b, "right": c}, bv / cv)
            add(f"{col} = {b} / {c} × 100", "div100", {"left": b, "right": c}, bv / cv * 100)

    out.sort(key=lambda x: -x.matched)
    return out
