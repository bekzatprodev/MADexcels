"""Синонимы подписей строк — по совпадающим числам.

Категория эталона («Нарынская обл.») может быть в сырье написана иначе
(«Нарын облусу»). Тогда ни сверка значений по подписи строки, ни перебор не
находят соответствия, хотя числа те же. Человек узнаёт строку по числам: «в
этой строке сырья те же выручка и прибыль — значит, это она».

Для каждой подписи эталона, которой нет среди подписей сырья:
1. берутся числа её строк эталона и ищутся среди ячеек сырья (точно или после
   округления до знаков эталона);
2. найденные ячейки группируются по строкам сырья; сила довода строки — в битах,
   как в evidence.py: первое число совпадает случайно с шансом N · 10^−k
   (N — все ячейки сырья), каждое следующее должно ещё и оказаться в той же
   строке — шанс (ячеек в строке) · 10^−k;
3. подпись сырья с наибольшей суммой бит становится синонимом, если бит не
   меньше evidence_bits и она заметно (вдвое) сильнее второй. Одна подпись сырья —
   синоним только одной подписи эталона.

Синонимы из «Знаний» (лист «Синонимы») тоже учитываются: такие подписи не ищутся заново.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .. import knowledge
from ..cells import CellIndex
from ..config import Thresholds
from ..i18n import _
from ..periods import find_period
from ..text import normalize
from .evidence import value_bits
from .target import TargetTable
from .values import all_scales

MARGIN = 2.0  # лучшая подпись сырья должна быть во столько раз сильнее второй
SCALE_PENALTY = 3.0  # бит за совпадение после пересчёта масштаба: масштабов перебирается ~8 (log2 8 = 3)


def _category_dims(t: TargetTable) -> list[str]:
    return [d for d in t.dims if t.profile.column(d).kind in ("category", "text")]


def _raw_texts(fr: pd.DataFrame) -> list[str]:
    return list(dict.fromkeys((fr.row_label.fillna("") + " | " + fr.block.fillna("")).map(normalize)))


def _known(label: str, texts: list[str]) -> bool:
    return any(label in t for t in texts)


def _name_part(row_label: str, target_labels: set[str]) -> str:
    """Часть подписи строки сырья, которая и есть название категории: не число, не период, не подпись эталона."""
    for part in (p.strip() for p in str(row_label).split(" | ")):
        n = normalize(part)
        if not n or n in target_labels or n.replace(".", "").replace(",", "").replace("-", "").isdigit():
            continue
        if find_period(part)[0].is_empty:
            return part
    return ""


def aliases() -> dict[str, list[str]]:
    """Синонимы из «Знаний» в обратную сторону: написание эталона → написания сырья."""
    out: dict[str, list[str]] = {}
    for raw, target in knowledge.CURRENT.synonyms.items():
        out.setdefault(target, []).append(raw)
    return out


def learn_synonyms(
    t: TargetTable, index: CellIndex, th: Thresholds
) -> tuple[dict[str, str], list[str], list[tuple[str, str]]]:
    """Синонимы {подпись сырья: подпись эталона} (нормализованные), заметки и пары «как в сырье, как в эталоне» для показа."""
    fr = index.frame
    dims = _category_dims(t)
    if fr.empty or not dims or not t.measures:
        return {}, [], []
    texts = _raw_texts(fr)
    known_alias = aliases()
    target_labels = {normalize(v) for d in dims for v in t.frame[d].dropna()}
    unknown: dict[str, list[int]] = {}
    shown: dict[str, str] = {}
    for d in dims:
        for i, v in enumerate(t.frame[d]):
            if pd.isna(v) or not normalize(v):
                continue
            n = normalize(v)
            if _known(n, texts) or any(_known(a, texts) for a in known_alias.get(n, [])):
                continue
            unknown.setdefault(n, []).append(i)
            shown.setdefault(n, str(v))
    if not unknown:
        return {}, [], []

    n_cells = len(fr)
    row_size = fr.groupby(["file", "sheet", "r"]).size().to_dict()
    scored: list[tuple[float, str, str, float]] = []  # (бит, эталон, сырьё, бит второй)
    for label, rows in unknown.items():
        by_part: dict[str, float] = {}
        for i in rows:
            best_row: dict[str, float] = {}
            hits = []
            for m in t.measures:
                v = float(t.frame[m].iloc[i]) if pd.notna(t.frame[m].iloc[i]) else np.nan
                if np.isnan(v):
                    continue
                # точно (с округлением эталона) или после пересчёта масштаба (тыс., млн, % …) — со штрафом
                finds = [(index.find_rounded(v, min(t.decimals(m), 9)), 0.0)]
                finds += [(index.find(v / k, abs_tol=1e-9, rel_tol=1e-9), SCALE_PENALTY) for k, _l in all_scales()]
                for h, penalty in finds:
                    if t.periods[i]:
                        p = t.periods[i]
                        h = h[
                            (h.period == "")
                            | h.period.map(lambda x, p=p: bool(x) and (x.startswith(p) or p.startswith(x)))
                        ]
                    hits += [(v, penalty, key) for key in zip(h.file, h.sheet, h.r, h.row_label)]
            per_row: dict[tuple, dict[float, float]] = {}
            for v, penalty, key in hits:
                row = per_row.setdefault(key, {})
                row[v] = min(row.get(v, penalty), penalty)
            for (f, s, r, rl), vals in per_row.items():
                part = _name_part(rl, target_labels)
                if not part:
                    continue
                # самое редкое число — против всех ячеек сырья, остальные — против ячеек той же строки
                order = sorted(vals, key=lambda x: -(value_bits(x, n_cells) - vals[x]))
                size = row_size.get((f, s, r), len(vals))
                total = value_bits(order[0], n_cells) - vals[order[0]]
                total += sum(max(0.0, value_bits(v, size) - vals[v]) for v in order[1:])
                best_row[part] = max(best_row.get(part, 0.0), total)
            for part, b in best_row.items():
                by_part[part] = by_part.get(part, 0.0) + b
        if not by_part:
            continue
        ranked = sorted(by_part.items(), key=lambda kv: -kv[1])
        second = ranked[1][1] if len(ranked) > 1 else 0.0
        scored.append((ranked[0][1], label, ranked[0][0], second))

    synonyms: dict[str, str] = {}
    notes: list[str] = []
    pairs: list[tuple[str, str]] = []
    used: set[str] = set()
    for bits, label, part, second in sorted(scored, key=lambda x: -x[0]):
        raw = normalize(part)
        if bits < th.evidence_bits or bits < MARGIN * second or raw in used:
            continue
        used.add(raw)
        synonyms[raw] = label
        pairs.append((part, shown[label]))
        notes.append(
            _(
                "«{target}» в источнике написано «{raw}» — узнано по совпадающим числам; в результате будет написание эталона",
                target=shown[label],
                raw=part,
            )
        )
    return synonyms, notes, pairs
