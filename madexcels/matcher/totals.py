"""Итоговые строки и подытоги эталона: распознать и пересчитывать, а не копировать.

Строка считается итоговой, если в подписи есть «итого», «всего», «total»,
«в среднем» и т. п., и её числа равны итогу (сумме, среднему, минимуму,
максимуму или медиане) по строкам своей группы:
- всех остальных строк — общий итог;
- строк с тем же значением в другой подписи — подытог (например, «2025 | Итого»
  по всем месяцам 2025 года).
Функция подбирается для каждого столбца отдельно.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ..i18n import _
from ..text import normalize
from .target import TargetTable

TOTAL_WORDS = re.compile(r"(^|\s)(итого|итог|всего|total|в среднем|среднее за|в целом|по всем)(\s|$|:|,)")
FUNCS = ["sum", "mean", "min", "max", "median"]


@dataclass
class TotalsSpec:
    rows: list[int]  # строки эталона (по порядку в таблице)
    label_col: str  # столбец эталона с подписью «Итого»
    label: str
    by: str | None  # подытог по этому столбцу эталона (None — общий итог)
    funcs: dict[str, str]  # {показатель: функция}
    position: str  # bottom / top
    unexplained: list[str] = field(default_factory=list)  # показатели, где итог не сошёлся

    def describe(self) -> str:
        what = (
            _("подытоги «{label}» по каждому значению «{by}»", label=self.label, by=self.by)
            if self.by
            else _("итоговая строка «{label}»", label=self.label)
        )
        f = ", ".join(f"«{c}» — {fn}" for c, fn in self.funcs.items())
        return f"{what} ({len(self.rows)}): {f}" + (_(", пересчитываются") if not self.unexplained else "")


def _close(a: float, b: float, digits: int) -> bool:
    if np.isnan(a) or np.isnan(b):
        return False
    tol = 0.5 * 10**-digits + 1e-9 if digits < 10 else 1e-9 * max(1.0, abs(b))
    return abs(a - b) <= tol


def detect_totals(t: TargetTable, measures: list[str] | None = None) -> TotalsSpec | None:
    df = t.frame
    measures = measures or t.measures
    if not measures or len(df) < 3:
        return None
    label_hits: dict[tuple[str, str], list[int]] = {}
    for d in t.dims:
        for i, v in enumerate(df[d]):
            if v is None or (isinstance(v, float) and np.isnan(v)):
                continue
            if TOTAL_WORDS.search(" " + normalize(v) + " "):
                label_hits.setdefault((d, str(v)), []).append(i)
    if not label_hits:
        return None
    (label_col, label), rows = max(label_hits.items(), key=lambda kv: len(kv[1]))
    total_set = set(rows)
    others = [d for d in t.dims if d != label_col]
    best: TotalsSpec | None = None
    for by in [None] + others:
        funcs: dict[str, str] = {}
        bad = []
        positions = []
        for m in measures:
            digits = t.decimals(m)
            ok_fn = None
            for fn in FUNCS:
                good = True
                for r in rows:
                    if by is None:
                        grp = [i for i in range(len(df)) if i not in total_set]
                    else:
                        grp = [i for i in range(len(df)) if i not in total_set and df[by].iloc[i] == df[by].iloc[r]]
                    if not grp:
                        good = False
                        break
                    vals = pd.to_numeric(df[m].iloc[grp], errors="coerce")
                    agg = float(vals.median() if fn == "median" else getattr(vals, fn)())
                    if not _close(agg, float(df[m].iloc[r]), digits):
                        good = False
                        break
                    positions.append("top" if r < min(grp) else "bottom")
                if good:
                    ok_fn = fn
                    break
            if ok_fn:
                funcs[m] = ok_fn
            else:
                bad.append(m)
        if not funcs:
            continue
        pos = max(set(positions), key=positions.count) if positions else "bottom"
        cand = TotalsSpec(rows, label_col, label, by, funcs, pos, bad)
        if best is None or len(cand.funcs) > len(best.funcs):
            best = cand
        if not bad:
            break
    return best
