"""Чтение файлов в сетки ячеек: .xls, .xlsx/.xlsm, .csv.

Сам файл читает ops/runtime.py (read_book) — та же функция, что и в сгенерированных
скриптах, поэтому программа и скрипт видят файл одинаково. Здесь значения
превращаются в ячейки RawCell (вид, исходный текст, пометка разбора), а
объединённые ячейки раскрываются с пометкой «скопировано из объединения».
Для .xlsx дополнительно сохраняется текст формул.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from ..config import DEFAULTS as TH
from ..i18n import _
from ..model import RawCell, SheetGrid
from ..ops import runtime as rt
from . import values as V

SUPPORTED = {".xls", ".xlsx", ".xlsm", ".csv", ".txt", ".tsv"}
LARGE_XLSX_BYTES = int(TH.large_xlsx_mb * 1024 * 1024)  # больше — построчное чтение без объединений и формул


class UnsupportedFile(Exception):
    pass


def read_grids(path: str | Path) -> list[SheetGrid]:
    """Прочитать все листы файла как сетки ячеек."""
    p = Path(path)
    if p.suffix.lower() not in SUPPORTED:
        raise UnsupportedFile(_("Неизвестный формат файла: {name}", name=p.name))
    grids = []
    for b in rt.read_book(p, formulas=True, errors="text", large_bytes=LARGE_XLSX_BYTES):
        cells = [[V.from_python(v) for v in row] for row in b["rows"]]
        g = SheetGrid(str(p), b["sheet"], cells, formulas=b["formulas"], merged_ranges=b["merged"])
        if b["streamed"]:
            g.streamed = True
        _expand_merged(g)
        _trim(g)
        grids.append(g)
    return grids


def _expand_merged(g: SheetGrid) -> None:
    """Скопировать значение объединённой ячейки на весь её диапазон."""
    for r0, r1, c0, c1 in g.merged_ranges:
        src = g.cell(r0, c0)
        for r in range(r0, r1 + 1):
            while len(g.cells) <= r:
                g.cells.append([])
            for c in range(c0, c1 + 1):
                if r == r0 and c == c0:
                    continue
                row = g.cells[r]
                while len(row) <= c:
                    row.append(RawCell())
                if row[c].is_empty and not src.is_empty:
                    row[c] = replace(src, merged=True)


def _trim(g: SheetGrid) -> None:
    """Убрать пустые строки и столбцы в конце и выровнять строки по ширине."""
    while g.cells and all(c.is_empty for c in g.cells[-1]):
        g.cells.pop()
    width = 0
    for row in g.cells:
        for i in range(len(row) - 1, -1, -1):
            if not row[i].is_empty:
                width = max(width, i + 1)
                break
    for i, row in enumerate(g.cells):
        if len(row) < width:
            row.extend(RawCell() for _ in range(width - len(row)))
        elif len(row) > width:
            g.cells[i] = row[:width]
