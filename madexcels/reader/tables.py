"""Превращение размеченной области листа в аккуратную таблицу pandas.

Столбцы таблицы:
- «_строка» — номер строки на листе (как в Excel, с единицы);
- «блок» — заголовок блока, если на листе есть блоки;
- столбцы-подписи и столбцы-показатели с именами из шапки.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ..model import DATE, NUMBER, Region, SheetGrid
from .layout import cell_text, col_letter

ROW_COL = "_строка"
BLOCK_COL = "блок"


def column_name(reg: Region, c: int) -> str:
    """Имя столбца: уровни шапки через « | » или буква столбца в скобках."""
    levels = reg.col_headers.get(c, [])
    return " | ".join(levels) if levels else f"[{col_letter(c)}]"


def region_to_frame(g: SheetGrid, reg: Region) -> pd.DataFrame:
    cols = sorted(set(reg.label_cols) | set(reg.value_cols))
    names: list[str] = []
    seen: dict[str, int] = {}
    for c in cols:
        nm = column_name(reg, c)
        if nm in seen:
            seen[nm] += 1
            nm = f"{nm} ({col_letter(c)})"
        else:
            seen[nm] = 1
        names.append(nm)

    data: dict[str, list] = {ROW_COL: [r + 1 for r in reg.data_rows]}
    if reg.block_of_row:
        data[BLOCK_COL] = [reg.block_of_row.get(r, "") for r in reg.data_rows]
    value_set = set(reg.value_cols)
    for c, nm in zip(cols, names):
        out = []
        for r in reg.data_rows:
            x = g.cell(r, c)
            if c in value_set:
                out.append(float(x.value) if x.kind == NUMBER else np.nan)
            elif x.kind == DATE:
                out.append(pd.Timestamp(x.value))
            elif x.kind == NUMBER:
                out.append(int(x.value) if float(x.value).is_integer() else x.value)
            else:
                t = cell_text(x)
                out.append(t if t else None)
        data[nm] = out
    return pd.DataFrame(data)
