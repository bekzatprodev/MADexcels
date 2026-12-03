"""Эталон для перебора: ключи строк (период и категории), значения показателей, подсказки."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ...knowledge import canon
from ...text import fold


@dataclass
class Spec:
    target: object
    has_period: bool
    gran: str
    cat_dims: list[str]
    keys: list[tuple]
    keyset: set
    measures: list[str]
    values: dict[str, np.ndarray]
    digits: dict[str, int]
    texts: set[str]
    cat_values: dict[str, set[str]]


def make_spec(t) -> Spec:
    kinds = {d: t.profile.column(d).kind for d in t.dims}
    has_period = any(p for p in t.periods)
    cat_dims = [d for d in t.dims if kinds[d] in ("category", "text")]
    keys = []
    for i in range(t.n):
        k = ((t.periods[i],) if has_period else ()) + tuple(canon(t.frame[d].iloc[i]) for d in cat_dims)
        keys.append(k)
    cat_values = {d: {canon(v) for v in t.frame[d].dropna()} for d in cat_dims}
    texts = {fold(m) for m in t.measures} | {fold(v) for vs in cat_values.values() for v in vs}
    return Spec(
        t,
        has_period,
        t.granularity if has_period else "",
        cat_dims,
        keys,
        set(keys),
        list(t.measures),
        {m: t.values(m) for m in t.measures},
        {m: t.decimals(m) for m in t.measures},
        texts,
        cat_values,
    )
