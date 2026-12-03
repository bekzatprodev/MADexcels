"""Приведение значения ячейки к виду: число, дата, текст или пусто.

Числа в текстовом виде («1 234,5», «12%») становятся числами, даты в тексте
(«26.12.09**») — датами. Каждое такое превращение помечается, чтобы потом
было видно, откуда взялось значение.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time

from ..model import BOOL, DATE, EMPTY, ERROR, NUMBER, TEXT, RawCell
from ..ops import runtime as rt
from ..periods import parse_date_text

# Обозначения «нет данных» в статистических таблицах.
NOT_OBSERVED_MARKS = rt.NOT_OBSERVED


def parse_number_text(s: str) -> float | None:
    """«1 234,5» → 1234.5; «1,234.5» → 1234.5; «12» → 12. Иначе None."""
    return rt.parse_number(s)


def from_text(s: str) -> RawCell:
    """Разобрать текст ячейки."""
    raw = s
    t = s.strip()
    if not t:
        return RawCell()
    if t.lower() in NOT_OBSERVED_MARKS:
        return RawCell(EMPTY, None, raw, note="нет наблюдения")

    # Код с ведущим нулём («036») — это текст, а не число.
    if re.fullmatch(r"0\d+", t):
        return RawCell(TEXT, t, raw, note="код с ведущим нулём")

    if t.endswith("%"):
        v = parse_number_text(t[:-1])
        if v is not None:
            return RawCell(NUMBER, v / 100.0, raw, note="процент из текста")

    v = parse_number_text(t)
    if v is not None:
        return RawCell(NUMBER, v, raw, note="число из текста")

    d = parse_date_text(t)
    if d is not None:
        return RawCell(DATE, d, raw, note="дата из текста")

    return RawCell(TEXT, t, raw)


def from_python(v: object) -> RawCell:
    """Значение, которое уже прочитала библиотека (openpyxl, pandas)."""
    if v is None:
        return RawCell()
    if isinstance(v, bool):
        return RawCell(BOOL, v)
    if isinstance(v, (int, float)):
        if v != v:  # NaN
            return RawCell()
        return RawCell(NUMBER, float(v))
    if isinstance(v, datetime):
        return RawCell(DATE, v)
    if isinstance(v, date):
        return RawCell(DATE, datetime(v.year, v.month, v.day))
    if isinstance(v, time):
        return RawCell(TEXT, v.isoformat(), v.isoformat())
    s = str(v)
    if s.startswith("#") and s.upper() in {"#N/A", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#NULL!"}:
        return RawCell(ERROR, s, s)
    return from_text(s)
