"""Общие имена и маленькие функции, которые нужны разным модулям.

Здесь — всё, что раньше повторялось в нескольких местах:
- служебные столбцы и пометки качества (имя начинается с «_»);
- стандартные имена столбцов промежуточных таблиц («период», «блок», ...);
- ключ строки таблицы — по нему строки результата сопоставляются с эталоном
  и с прошлым запуском;
- имя параметра-файла сценария и шаблон названий листов.

Имена служебных столбцов задаются в ops/runtime.py (он копируется в
сгенерированные скрипты) и только импортируются сюда — так программа и
скрипты не могут разойтись.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .ops.runtime import COL_CELL, COL_SHEET, FLAG_INCOMPLETE, FLAG_MANUAL, FLAG_NOT_OBSERVED, FLAG_TOTAL
from .text import normalize

__all__ = [
    "COL_BLOCK",
    "COL_CELL",
    "COL_DATE",
    "COL_PERIOD",
    "COL_ROW",
    "COL_SHEET",
    "COL_VALUE",
    "FLAG_INCOMPLETE",
    "FLAG_MANUAL",
    "FLAG_NOT_OBSERVED",
    "FLAG_TOTAL",
    "QUALITY_FLAGS",
    "SERVICE_PREFIX",
    "SHEET_PATTERNS",
    "cell_text",
    "flag_columns",
    "is_service",
    "key_columns",
    "key_text",
    "main_columns",
    "param_name",
    "row_keys",
    "sheet_pattern",
]

# ---------------------------------------------------------------------------
# Служебные столбцы и пометки
# ---------------------------------------------------------------------------

SERVICE_PREFIX = "_"
COL_ROW = "_строка"  # номер строки на листе (в аккуратной таблице модуля чтения)
QUALITY_FLAGS = (FLAG_INCOMPLETE, FLAG_NOT_OBSERVED, FLAG_MANUAL, FLAG_TOTAL)

# Стандартные имена столбцов промежуточных таблиц сценария
COL_PERIOD = "период"
COL_DATE = "дата"
COL_BLOCK = "блок"
COL_VALUE = "значение"


def is_service(col: Any) -> bool:
    """Служебный столбец: в итоговую таблицу не выводится и с эталоном не сверяется."""
    return str(col).startswith(SERVICE_PREFIX)


def main_columns(df: pd.DataFrame) -> list:
    """Обычные (не служебные) столбцы таблицы по порядку."""
    return [c for c in df.columns if not is_service(c)]


def flag_columns(df: pd.DataFrame) -> list:
    """Пометки качества: служебные столбцы с «да/нет»."""
    return [c for c in df.columns if is_service(c) and df[c].dtype == bool]


# ---------------------------------------------------------------------------
# Ключ строки
# ---------------------------------------------------------------------------


def key_text(v: Any) -> str:
    """Значение подписи → текст для сравнения: дата без времени, 2025.0 → «2025», без регистра."""
    if isinstance(v, pd.Timestamp):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, (float, np.floating)) and float(v).is_integer():
        return str(int(v))
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return ""
    return str(v).strip().lower()


def cell_text(v: Any) -> str:
    """Значение для показа человеку: дата без времени, пусто вместо NaN."""
    if isinstance(v, pd.Timestamp):
        return v.strftime("%Y-%m-%d")
    return "" if v is None or (isinstance(v, float) and np.isnan(v)) else str(v)


def key_columns(df: pd.DataFrame) -> list:
    """Подписи строк: обычные столбцы до первого дробного (показателя)."""
    out = []
    for c in main_columns(df):
        if df[c].dtype.kind == "f":
            break
        out.append(c)
    return out


def row_keys(df: pd.DataFrame, cols: list | None = None) -> pd.Series:
    """Ключ каждой строки: подписи через « | » (по умолчанию — key_columns)."""
    cols = key_columns(df) if cols is None else cols
    if not cols:
        return pd.Series(df.index.astype(str), index=df.index)
    return df[cols].apply(lambda r: " | ".join(key_text(v) for v in r), axis=1)


# ---------------------------------------------------------------------------
# Сценарий: имена параметров-файлов и шаблоны листов
# ---------------------------------------------------------------------------

SHEET_PATTERNS = (r"^\d{4}$", r"^[а-яa-z]+ ?_ ?\d{4}$", r"^\d{4}\D")


def param_name(file: str) -> str:
    """Имя параметра сценария для сырого файла: «prices.xls» → SRC_PRICES."""
    return "SRC_" + re.sub(r"\W+", "_", Path(file).stem).strip("_").upper()


def sheet_pattern(chosen: list[str], all_sheets: list[str]) -> tuple[str | None, bool]:
    """Шаблон названия, который выбирает ровно эти листы файла.

    (None, True) — нужны все листы; (шаблон, True) — нашёлся; (None, False) — не описать шаблоном.
    """
    ch = sorted(normalize(s) for s in chosen)
    al = [normalize(s) for s in all_sheets]
    # явный шаблон надёжнее «все листы»: новый лист «Примечания» не попадёт в чтение
    for p in SHEET_PATTERNS:
        if sorted(s for s in al if re.search(p, s)) == ch:
            return p, True
    if ch == sorted(al):
        return None, True
    return None, False
