"""Модуль чтения: любой Excel/CSV → сетки, разметка, аккуратные таблицы."""

from __future__ import annotations

from pathlib import Path

from ..config import Thresholds
from ..i18n import _
from ..model import ParsedFile, ParsedSheet
from .io import UnsupportedFile, read_grids
from .layout import cell_text, detect_regions, shift_region, split_tables, sub_grid
from .tables import region_to_frame

__all__ = ["read_file", "UnsupportedFile"]


def read_file(path: str | Path, thresholds: Thresholds | None = None, sheets: list[str] | None = None) -> ParsedFile:
    """Прочитать файл целиком: все листы (или только `sheets`), разметку и таблицы.

    Исходный файл не изменяется.
    """
    th = thresholds or Thresholds()
    out = ParsedFile(path=str(path), sheets=[])
    for g in read_grids(path):
        if sheets is not None and g.sheet not in sheets:
            continue
        rects = split_tables(g)
        if len(rects) <= 1:
            regions = detect_regions(g, th.header_text_share, th.value_col_numeric_share)
        else:
            regions = []
            for k, rect in enumerate(rects, 1):
                for reg in detect_regions(sub_grid(g, rect), th.header_text_share, th.value_col_numeric_share):
                    reg = shift_region(reg, rect[0], rect[2])
                    reg.warnings.append(_("таблица {k} из {n} на листе", k=k, n=len(rects)))
                    regions.append(reg)
        tables = [region_to_frame(g, r) for r in regions if r.data_rows]
        notes = []
        for r in regions:
            for nr in r.note_rows:
                t = " ".join(dict.fromkeys(x for x in (cell_text(c) for c in g.cells[nr]) if x))
                if t and t not in notes:
                    notes.append(t)
        if getattr(g, "streamed", False):
            out.warnings.append(
                _(
                    "лист «{sheet}»: большой файл прочитан потоково — объединённые ячейки не раскрыты, формулы не прочитаны",
                    sheet=g.sheet,
                )
            )
        out.sheets.append(ParsedSheet(grid=g, regions=regions, tables=tables, notes=notes))
    return out
