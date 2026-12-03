"""Индекс ячеек: каждое значение со всеми его метками.

Для каждой числовой ячейки в области данных запоминается:
файл, лист, адрес, значение, блок, подпись строки, подпись столбца и период.
Период собирается из трёх мест по старшинству:
  шапка столбца («Средняя цена за ноябрь 2026», «2 ноября»)
  → подписи строки (дата, год, месяц)
  → название листа («январь_2025», «2009»).
Недостающие части (например, год для «2 ноября») берутся из следующего
по старшинству места.

Индекс позволяет найти, где в сырых данных встречается число из эталона,
и по меткам найденных ячеек вывести правило.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from ..model import DATE, NUMBER, ParsedFile, Period
from ..ops import runtime as rt
from ..periods import find_period, period_from_date, period_from_number
from ..reader.layout import cell_text, col_letter
from ..text import normalize

COLUMNS = [
    "file",
    "sheet",
    "addr",
    "r",
    "c",
    "value",
    "role",
    "block",
    "row_label",
    "col_label",
    "period",
    "granularity",
    "period_source",
    "note",
]


@lru_cache(maxsize=20000)
def _text_period(text: str) -> Period:
    return find_period(text)[0]


def _cell_period(cell) -> Period:
    if cell.kind == DATE:
        return period_from_date(cell.value)
    if cell.kind == NUMBER:
        return period_from_number(float(cell.value))
    t = cell_text(cell)
    return _text_period(t) if t else Period()


def _header_period(levels: list[str]) -> Period:
    """Период шапки по большинству её строк (защита от опечатки в одной из строк)."""
    qs = [q for q in (rt.find_quarter_parts(t) for t in levels if t) if q]
    y, m, d, _ = rt.vote_period(levels)
    if qs:
        return Period(year=next((q[0] for q in qs if q[0] is not None), y), quarter=qs[0][1])
    return Period(y, m, d)


def build_cell_index(files: list[ParsedFile], include_labels: bool = True) -> pd.DataFrame:
    """Построить индекс числовых ячеек по прочитанным файлам."""
    recs: list[tuple] = []
    for pf in files:
        fname = Path(pf.path).name
        for ps in pf.sheets:
            g = ps.grid
            for reg in ps.regions:
                col_label = {c: " | ".join(reg.col_headers.get(c, [])) for c in reg.label_cols + reg.value_cols}
                col_period = {c: _header_period(reg.col_headers.get(c, [])) for c in reg.value_cols}
                carry_year, prev_month = None, None  # год для подписей «Февраль», «Март» без года
                for r in sorted(reg.data_rows):
                    labels = [g.cell(r, c) for c in reg.label_cols]
                    row_parts: list[str] = []
                    p_row = Period()
                    for lc in labels:
                        t = cell_text(lc)
                        if t and normalize(t) not in {normalize(x) for x in row_parts}:
                            row_parts.append(t)
                        p_row = p_row.merge(_cell_period(lc))
                    # для сравнения месяцев и кварталов: квартал → его первый месяц
                    pos = (
                        p_row.month
                        if p_row.month is not None
                        else (3 * (p_row.quarter - 1) + 1 if p_row.quarter is not None else None)
                    )
                    if p_row.year is not None:
                        carry_year, prev_month = p_row.year, pos
                    elif pos is not None and carry_year is not None:
                        if prev_month is not None and pos < prev_month:
                            carry_year += 1
                        p_row = Period(carry_year, p_row.month, p_row.day, p_row.quarter)
                        prev_month = pos
                    row_label = " | ".join(row_parts)
                    block = reg.block_of_row.get(r, "")

                    cols = list(reg.value_cols)
                    if include_labels:
                        cols += [c for c in reg.label_cols if g.cell(r, c).kind == NUMBER]
                    for c in cols:
                        x = g.cell(r, c)
                        if x.kind != NUMBER:
                            continue
                        is_value = c in col_period
                        p_col = col_period.get(c, Period())
                        if not p_col.is_empty:
                            p, src = p_col.merge(p_row).merge(reg.period), "шапка столбца"
                        elif not p_row.is_empty:
                            p, src = p_row.merge(reg.period), "подпись строки"
                        elif not reg.period.is_empty:
                            p, src = reg.period, "название листа"
                        else:
                            p, src = Period(), ""
                        recs.append(
                            (
                                fname,
                                g.sheet,
                                f"{col_letter(c)}{r + 1}",
                                r,
                                c,
                                float(x.value),
                                "value" if is_value else "label",
                                block,
                                row_label,
                                col_label.get(c, ""),
                                p.key(),
                                p.granularity,
                                src,
                                x.note or "",
                            )
                        )
    return pd.DataFrame.from_records(recs, columns=COLUMNS)


class CellIndex:
    """Индекс с быстрым поиском ячеек по значению."""

    def __init__(self, frame: pd.DataFrame):
        self.frame = frame.reset_index(drop=True)
        order = np.argsort(self.frame["value"].to_numpy(), kind="stable")
        self._order = order
        self._sorted = self.frame["value"].to_numpy()[order]

    @classmethod
    def from_files(cls, files: list[ParsedFile]) -> CellIndex:
        return cls(build_cell_index(files))

    def __len__(self) -> int:
        return len(self.frame)

    def find(self, value: float, abs_tol: float = 1e-9, rel_tol: float = 1e-9) -> pd.DataFrame:
        """Ячейки, равные `value` с допуском max(abs_tol, rel_tol·|value|)."""
        tol = max(abs_tol, rel_tol * abs(value))
        lo = np.searchsorted(self._sorted, value - tol, side="left")
        hi = np.searchsorted(self._sorted, value + tol, side="right")
        return self.frame.iloc[self._order[lo:hi]]

    def find_rounded(self, value: float, digits: int) -> pd.DataFrame:
        """Ячейки, которые после округления до `digits` знаков равны `value`."""
        half = 0.5 * 10 ** (-digits) + 1e-12
        return self.find(value, abs_tol=half)
