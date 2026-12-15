"""Эталон глазами модуля сопоставления.

Из эталонной таблицы выделяются:
- измерения (подписи строк: год, месяц, дата, категория) и показатели (числа);
- для каждой строки — период (из подписей) с поправкой на периодичность:
  если в столбце дат стоят первые числа месяцев, период строки — месяц;
- для каждого показателя — значения по строкам.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from ..cells import build_cell_index
from ..i18n import _
from ..model import ParsedFile, Region, period_granularity, truncate_period
from ..profiler import TableProfile, profile_table
from ..reader import read_file
from ..reader.tables import BLOCK_COL, ROW_COL


@dataclass
class TargetTable:
    file: str
    sheet: str
    frame: pd.DataFrame  # аккуратная таблица эталона
    region: Region
    parsed: ParsedFile
    profile: TableProfile
    dims: list[str]  # измерения в порядке столбцов
    measures: list[str]  # показатели в порядке столбцов
    periods: list[str]  # период каждой строки ('' если нет)
    granularity: str  # 'month' / 'day' / 'year' / ''
    row_labels: list[str] = field(default_factory=list)

    def values(self, col: str) -> np.ndarray:
        return self.frame[col].to_numpy(dtype=float)

    @property
    def n(self) -> int:
        return len(self.frame)

    def reduced(self, drop_measures: list[str] | None = None, drop_rows: list[int] | None = None) -> TargetTable:
        """Копия эталона без вычисляемых столбцов и итоговых строк — для поиска источников."""
        import copy

        t = copy.copy(self)
        keep = [i for i in range(self.n) if i not in set(drop_rows or [])]
        t.frame = self.frame.iloc[keep].reset_index(drop=True)
        t.periods = [self.periods[i] for i in keep]
        t.row_labels = [self.row_labels[i] for i in keep]
        t.measures = [m for m in self.measures if m not in set(drop_measures or [])]
        t.frame = t.frame.drop(columns=[m for m in self.measures if m not in t.measures])
        grans = {period_granularity(p) for p in t.periods if p}
        if grans and self.granularity:
            t.granularity = max(grans, key=_ORDER.index)
        t.profile = profile_table(t.frame)
        return t

    def decimals(self, col: str) -> int:
        """Сколько знаков после запятой у значений столбца (максимум по столбцу, не больше 10)."""
        best = 0
        for v in self.values(col):
            if np.isnan(v):
                continue
            s = repr(float(v))
            if "e" in s or "E" in s:
                return 10
            if "." in s:
                best = max(best, len(s.split(".")[1].rstrip("0")))
        return min(best, 10)


_ORDER = ["", "year", "quarter", "month", "day"]


def load_target(path: str | Path, sheet: str | None = None) -> TargetTable:
    pf = read_file(path, sheets=[sheet] if sheet else None)
    if not pf.sheets:
        raise ValueError(_("В эталоне {path} нет листа «{sheet}»", path=path, sheet=sheet))
    ps = pf.sheets[0]
    if not ps.tables:
        raise ValueError(_("На листе эталона «{sheet}» не найдено таблицы с числами", sheet=ps.grid.sheet))
    frame = ps.tables[0]
    reg = ps.regions[0]
    prof = profile_table(frame)
    dims = [c.name for c in prof.columns if c.role == "dimension" and c.name != BLOCK_COL]
    measures = [c.name for c in prof.columns if c.role == "measure"]

    # период строки — из индекса ячеек эталона (подписи строки + название листа)
    idx = build_cell_index([pf])
    vals = idx[idx.role == "value"]
    by_row = vals.groupby("r")["period"].first()
    # периоды в шапках столбцов (январь | февраль | март): у ячеек одной строки они разные —
    # это период столбца, а не строки; строке оставляем только общее (год из названия листа и т. п.)
    per_row = vals[vals.period.astype(bool)].groupby("r")["period"].agg(lambda x: sorted(set(x)))
    for r, keys in per_row.items():
        if len(keys) > 1:
            common = keys[0].split("-")[0]
            by_row[r] = common if common != "?" and all(k.split("-")[0] == common for k in keys) else ""
    periods = [by_row.get(r - 1, "") for r in frame[ROW_COL]]
    # год и номер месяца в отдельных столбцах (2024 | 1, 2, … 12): период строки — год-месяц
    kinds = {c.name: c.kind for c in prof.columns}
    ycol = next((d for d in dims if kinds[d] == "year"), None)
    mcol = next((d for d in dims if kinds[d] == "month" and pd.api.types.is_numeric_dtype(frame[d])), None)
    qcol = next((d for d in dims if kinds[d] == "quarter" and pd.api.types.is_numeric_dtype(frame[d])), None)
    if ycol and mcol:
        periods = [
            f"{int(y):04d}-{int(m):02d}" if pd.notna(y) and pd.notna(m) else ""
            for y, m in zip(frame[ycol], frame[mcol])
        ]
    elif ycol and qcol:
        periods = [
            f"{int(y):04d}-Q{int(q)}" if pd.notna(y) and pd.notna(q) else "" for y, q in zip(frame[ycol], frame[qcol])
        ]

    # периодичность: столбец дат с первыми числами месяцев → период строки = месяц
    gran = ""
    for c in prof.columns:
        if c.kind == "date" and c.periodicity in ("month", "quarter", "year"):
            gran = c.periodicity
    if not gran:
        grans = {period_granularity(p) for p in periods if p}
        gran = max(grans, key=_ORDER.index) if grans else ""
    if gran:
        periods = [truncate_period(p, gran) if p else "" for p in periods]

    labels = []
    for _i, row in frame[dims].iterrows():
        labels.append(" | ".join(str(v) for v in row if v is not None and str(v) != "nan"))

    return TargetTable(str(path), ps.grid.sheet, frame, reg, pf, prof, dims, measures, periods, gran, labels)
