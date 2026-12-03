"""Распознавание периодов (год, месяц, день) в тексте, датах и числах.

Понимает:
- названия месяцев по-русски во всех нужных формах (январь, января, январе)
  и по-английски (January, Jan);
- годы, в том числе с прилипшим номером сноски: «20261» → 2026 и сноска 1;
- даты «26.12.09», «01.01.2010», «2026-10-12», в том числе со звёздочками;
- день рядом с месяцем: «2 ноября», «November 2».
"""

from __future__ import annotations

from datetime import date, datetime

from .i18n import _
from .model import Period
from .ops import runtime as rt

MONTH_WORDS: dict[str, int] = rt.MONTH_WORDS

# Названия месяцев в именительном падеже — для вывода.
MONTH_NAMES_RU = {m: forms[0] for m, forms in rt.MONTHS_RU.items()}


def parse_date_text(s: str) -> datetime | None:
    """Дата, записанная текстом: «26.12.09**», «01.01.2010», «2026-10-12»."""
    return rt.parse_date_text(s)


def period_from_date(d: date | datetime) -> Period:
    return Period(d.year, d.month, d.day)


def period_from_number(x: float) -> Period:
    """Целое число 1900..2100 считается годом."""
    if x == int(x) and 1900 <= int(x) <= 2100:
        return Period(year=int(x))
    return Period()


def find_period(text: object) -> tuple[Period, list[str]]:
    """Найти период в произвольном тексте.

    Возвращает период и список заметок (например, «год 20261 прочитан как
    2026 со сноской 1»). Если ничего не найдено — пустой период.
    Правила разбора общие со сценариями: см. ops/runtime.py, find_period_parts.
    """
    qp = rt.find_quarter_parts(text)
    if qp is not None:
        return Period(year=qp[0], quarter=qp[1]), []
    y, m, d, note = rt.find_period_parts(text)
    notes: list[str] = []
    if note:
        notes.append(_("«{y}{note}» прочитано как год {y} со сноской {note}", y=y, note=note))
    return Period(y, m, d), notes
