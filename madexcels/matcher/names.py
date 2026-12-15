"""Нечёткий поиск по названиям — слабый сигнал, всегда «требует подтверждения».

Название столбца эталона сравнивается со всеми подписями сырых данных
(заголовки блоков, шапки столбцов, подписи строк — каждая часть отдельно,
на всех языках). Используются две меры rapidfuzz после нормализации
(регистр, ё/е, пробелы, похожие кириллица/латиница):
- совпадение слов (token_set_ratio) — «Прочие товары» ~ «товары прочие»;
- совпадение части строки (partial_ratio) — «А-1» внутри «Товар марки А-1».
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
from rapidfuzz import fuzz

from ..config import DEFAULTS as TH
from ..i18n import N_
from ..text import fold


@dataclass
class NameCandidate:
    text: str
    where: str  # блок / столбец / строка
    score: float
    full: str = ""  # полная подпись (все языки через « | »)


def label_universe(index_frame: pd.DataFrame) -> list[tuple[str, str, str]]:
    """(часть подписи, где, полная подпись) для всех подписей сырых данных."""
    out: dict[tuple[str, str, str], None] = {}
    for col, where in (("block", N_("блок")), ("col_label", N_("столбец")), ("row_label", N_("строка"))):
        for full in index_frame[col].dropna().unique():
            for part in str(full).split(" | "):
                part = part.strip()
                if part and not part.replace(".", "").replace("-", "").isdigit():
                    out[(part, where, str(full))] = None
    return list(out)


def similarity(name: str, labels: list[str]) -> float:
    """Наибольшее сходство (0–100) названия с подписями — каждая часть «a | b» отдельно, той же мерой, что match_names."""
    q = fold(name)
    if not q or q.startswith("["):
        return 0.0
    best = 0.0
    for full in labels:
        for part in str(full).split(" | "):
            t = fold(part)
            if t:
                best = max(best, fuzz.token_set_ratio(q, t), fuzz.partial_ratio(q, t) if len(q) >= 3 else 0)
    return float(best)


def match_names(
    name: str, universe: list[tuple[str, str, str]], alt: float = TH.fuzzy_alternative, top: int = 3
) -> list[NameCandidate]:
    q = fold(name)
    if not q or q.startswith("["):
        return []
    scored = []
    for text, where, full in universe:
        t = fold(text)
        if not t:
            continue
        s = max(fuzz.token_set_ratio(q, t), fuzz.partial_ratio(q, t) if len(q) >= 3 else 0)
        if s >= alt:
            scored.append(NameCandidate(text, where, float(s), full))
    scored.sort(key=lambda c: (-c.score, len(c.text)))
    seen, out = set(), []
    for c in scored:
        # одна подпись на разных языках и одинаковые тексты в разных строках — один кандидат
        keys = {fold(c.full or c.text), (c.where, fold(c.text))}
        if not keys & seen:
            seen |= keys
            out.append(c)
        if len(out) == top:
            break
    return out
