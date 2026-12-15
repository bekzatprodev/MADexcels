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

from dataclasses import dataclass, field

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
    # для каждой совпавшей строки эталона: (значение эталона, сколько ячеек сырья было «в зоне» сверки —
    # того же периода или той же строки); из этого evidence.py считает, насколько совпадение не случайно
    seen: list[tuple[float, int]] = field(default_factory=list)

    @property
    def coverage(self) -> float:
        return self.matched / self.total if self.total else 0.0


def all_scales() -> list[tuple[float, str]]:
    """Встроенные масштабы и масштабы из «Знаний»."""
    return SCALES + [x for x in extra_scales() if x[0] not in {f for f, _ in SCALES}]


def _aligned(
    hits: pd.DataFrame, period: str, row_label: str, spread: bool = False, aliases: dict | None = None
) -> pd.DataFrame:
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
        # каждая часть подписи эталона — сама или любое её написание в сырье (синонимы)
        parts = [[normalize(p), *(aliases or {}).get(normalize(p), [])] for p in row_label.split(" | ") if p]
        text = (hits.row_label + " | " + hits.block).map(normalize)
        return hits[text.map(lambda t: all(any(a in t for a in alts) for alts in parts))]
    return hits


def _collect(
    t: TargetTable, col: str, finder, spread: bool = False, aliases: dict | None = None
) -> tuple[pd.DataFrame, int, int, list[tuple[float, int]]]:
    vals = t.values(col)
    frames, matched, total, seen = [], 0, 0, []
    for i, v in enumerate(vals):
        if np.isnan(v):
            continue
        total += 1
        h = _aligned(finder(v), t.periods[i], t.row_labels[i] if not t.periods[i] else "", spread, aliases)
        if len(h):
            matched += 1
            frames.append(h.assign(trow=i))
            seen.append((float(v), i))
    hits = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return hits, matched, total, seen


def _zone_sizes(t: TargetTable, index: CellIndex):
    """Сколько ячеек сырья «в зоне» сверки строки эталона: того же периода (или месяца/года для дня),
    без периодов — в среднем на одну подпись строки. Чем больше зона, тем легче совпасть случайно."""
    fr = index.frame
    by_period = fr.period.value_counts().to_dict() if len(fr) else {}
    per_row = max(1, round(len(fr) / max(1, fr.row_label.nunique()))) if len(fr) else 1

    def size(i: int) -> int:
        p = t.periods[i]
        if not p:
            return per_row
        first_day = {7: p + "-01", 4: p + "-01-01"}.get(len(p), p)
        n = by_period.get(p, 0) + (by_period.get(first_day, 0) if first_day != p else 0)
        return n or by_period.get(p[:7], 0) or by_period.get(p[:4], 0) or per_row

    return size


def match_values(
    t: TargetTable,
    col: str,
    index: CellIndex,
    abs_tol: float = 1e-9,
    min_coverage: float = TH.value_min_coverage,
    aliases: dict[str, list[str]] | None = None,
) -> list[ValueMatch]:
    """Все способы, которыми значения столбца находятся в сырых данных (лучшие — первыми).

    aliases — {подпись эталона: [написания в сырье]} (нормализованные): синонимы для сверки по подписи строки.
    """
    out = _match_values(t, col, index, abs_tol, min_coverage, aliases)
    zone = _zone_sizes(t, index)
    for vm in out:
        vm.seen = [(v, zone(i)) for v, i in vm.seen]
    return out


def _match_values(
    t: TargetTable, col: str, index: CellIndex, abs_tol: float, min_coverage: float, aliases: dict | None
) -> list[ValueMatch]:
    out: list[ValueMatch] = []
    rel = 1e-12

    hits, m, n, seen = _collect(t, col, lambda v: index.find(v, abs_tol=abs_tol, rel_tol=rel), aliases=aliases)
    if n and m / n >= min_coverage:
        out.append(ValueMatch("exact", hits, m, n, {}, seen))
    if m == n and n:
        return out

    digits = t.decimals(col)
    if digits < 10:
        hits, m2, n, seen = _collect(t, col, lambda v: index.find_rounded(v, digits), aliases=aliases)
        if n and m2 / n >= min_coverage and m2 > m:
            out.append(ValueMatch("round", hits, m2, n, {"digits": digits}, seen))

    for k, label in all_scales():
        hits, m3, n, seen = _collect(
            t, col, lambda v, k=k: index.find(v / k, abs_tol=abs_tol, rel_tol=1e-9), aliases=aliases
        )
        if n and m3 / n >= min_coverage and m3 > m:
            out.append(ValueMatch("scale", hits, m3, n, {"factor": k, "label": label}, seen))

    # эталон по дням, источник по месяцам: значение месяца повторяется в каждом его дне
    if t.granularity == "day" and m < n:
        hits, m4, n, seen = _collect(t, col, lambda v: index.find(v, abs_tol=abs_tol, rel_tol=rel), spread=True)
        if n and m4 / n >= min_coverage and m4 > m:
            out.append(ValueMatch("spread", hits, m4, n, {}, seen))

    out.sort(key=lambda x: (-x.coverage, ["exact", "round", "scale", "spread"].index(x.method)))
    return out
