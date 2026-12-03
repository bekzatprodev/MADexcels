"""Поиск значений эталона среди ячеек сырых файлов.

Для каждого числа эталона ищутся ячейки с тем же значением:
- точно (с допуском на погрешность float);
- после округления до стольких знаков, сколько у эталона;
- после умножения на константу (масштаб: тыс., млн, %, смена знака);
- значение месяца, растянутое на каждый его день (эталон по дням, источник по месяцам).

Совпадение засчитывается, только если оно «согласовано»: период найденной
ячейки равен периоду строки эталона (если в эталоне есть периоды), иначе —
подпись строки эталона встречается в подписях ячейки. Так отсекаются
случайные совпадения чисел.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..cells import CellIndex
from ..config import DEFAULTS as TH
from ..i18n import N_
from ..knowledge import extra_scales
from ..text import normalize
from .target import TargetTable

SCALES = [
    (1000.0, "×1000"),
    (0.001, "÷1000"),
    (1e6, "×1 000 000"),
    (1e-6, "÷1 000 000"),
    (100.0, "×100"),
    (0.01, "÷100"),
    (-1.0, N_("смена знака")),
]


@dataclass
class ValueMatch:
    method: str  # exact / round / scale
    hits: pd.DataFrame  # согласованные совпадения: столбцы индекса + trow
    matched: int  # строк эталона с хотя бы одним совпадением
    total: int
    params: dict

    @property
    def coverage(self) -> float:
        return self.matched / self.total if self.total else 0.0


def _aligned(hits: pd.DataFrame, period: str, row_label: str, spread: bool = False) -> pd.DataFrame:
    if hits.empty:
        return hits
    if period and spread:
        # строка эталона за день, ячейка — за месяц (или год), в который этот день входит
        return hits[
            (hits.granularity.isin(["month", "year"])) & hits.period.map(lambda p: bool(p) and period.startswith(p))
        ]
    if period:
        # месячный ряд часто подписан датой первого числа: 2025-03 ↔ 2025-03-01
        first_day = {7: period + "-01", 4: period + "-01-01"}.get(len(period), period)
        return hits[(hits.period == period) | (hits.period == first_day)]
    if row_label:
        parts = [normalize(p) for p in row_label.split(" | ") if p]
        text = (hits.row_label + " | " + hits.block).map(normalize)
        return hits[text.map(lambda t: all(p in t for p in parts))]
    return hits


def _collect(t: TargetTable, col: str, finder, spread: bool = False) -> tuple[pd.DataFrame, int, int]:
    vals = t.values(col)
    frames, matched, total = [], 0, 0
    for i, v in enumerate(vals):
        if np.isnan(v):
            continue
        total += 1
        h = _aligned(finder(v), t.periods[i], t.row_labels[i] if not t.periods[i] else "", spread)
        if len(h):
            matched += 1
            frames.append(h.assign(trow=i))
    hits = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return hits, matched, total


def match_values(
    t: TargetTable, col: str, index: CellIndex, abs_tol: float = 1e-9, min_coverage: float = TH.value_min_coverage
) -> list[ValueMatch]:
    """Все способы, которыми значения столбца находятся в сырых данных (лучшие — первыми)."""
    out: list[ValueMatch] = []
    rel = 1e-12

    hits, m, n = _collect(t, col, lambda v: index.find(v, abs_tol=abs_tol, rel_tol=rel))
    if n and m / n >= min_coverage:
        out.append(ValueMatch("exact", hits, m, n, {}))
    if m == n and n:
        return out

    digits = t.decimals(col)
    if digits < 10:
        hits, m2, n = _collect(t, col, lambda v: index.find_rounded(v, digits))
        if n and m2 / n >= min_coverage and m2 > m:
            out.append(ValueMatch("round", hits, m2, n, {"digits": digits}))

    for k, label in SCALES + [x for x in extra_scales() if x[0] not in {f for f, _ in SCALES}]:
        hits, m3, n = _collect(t, col, lambda v, k=k: index.find(v / k, abs_tol=abs_tol, rel_tol=1e-9))
        if n and m3 / n >= min_coverage and m3 > m:
            out.append(ValueMatch("scale", hits, m3, n, {"factor": k, "label": label}))

    # эталон по дням, источник по месяцам: значение месяца повторяется в каждом его дне
    if t.granularity == "day" and m < n:
        hits, m4, n = _collect(t, col, lambda v: index.find(v, abs_tol=abs_tol, rel_tol=rel), spread=True)
        if n and m4 / n >= min_coverage and m4 > m:
            out.append(ValueMatch("spread", hits, m4, n, {}))

    out.sort(key=lambda x: (-x.coverage, ["exact", "round", "scale", "spread"].index(x.method)))
    return out
