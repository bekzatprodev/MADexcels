from datetime import datetime

import pytest

from madexcels.model import DATE, EMPTY, NUMBER, TEXT, Period
from madexcels.periods import find_period, parse_date_text
from madexcels.reader.values import from_text
from madexcels.text import fold, normalize, sheet_key


@pytest.mark.parametrize(
    "s,kind,value",
    [
        ("1 234,5", NUMBER, 1234.5),
        ("1 234,5", NUMBER, 1234.5),
        ("1,234.5", NUMBER, 1234.5),
        ("12%", NUMBER, 0.12),
        ("-3,5", NUMBER, -3.5),
        ("036", TEXT, "036"),
        ("-", EMPTY, None),
        ("26.12.09**", DATE, datetime(2009, 12, 26)),
        ("Товар", TEXT, "Товар"),
    ],
)
def test_from_text(s, kind, value):
    c = from_text(s)
    assert c.kind == kind
    if kind == NUMBER:
        assert c.value == pytest.approx(value)
    else:
        assert c.value == value


def test_not_observed_is_marked():
    assert from_text("-").note == "нет наблюдения"


@pytest.mark.parametrize(
    "s,expected",
    [
        ("Средняя цена за ноябрь 20261", Period(2026, 11)),
        ("20261 ноябрь айына орточо баалар", Period(2026, 11)),
        ("Average price for November 20261", Period(2026, 11)),
        ("2 ноября", Period(None, 11, 2)),
        ("November  30", Period(None, 11, 30)),
        ("март_2025", Period(2025, 3)),
        ("август_ 2023 ", Period(2023, 8)),
        ("в декабре 2026 года", Period(2026, 12)),
        ("2009", Period(2009)),
        ("01.01.2010", Period(2010, 1, 1)),
        ("Товар первой группы марки А-1", Period()),
    ],
)
def test_find_period(s, expected):
    assert find_period(s)[0] == expected


def test_footnote_year_note():
    _, notes = find_period("Средняя цена за ноябрь 20261")
    assert notes and "сноск" in notes[0]


def test_parse_date_text():
    assert parse_date_text("2026-10-12") == datetime(2026, 10, 12)
    assert parse_date_text("с 19.05.93") is None


def test_text_normalization():
    assert normalize("  Ёлка  Б** ") == "елка б"
    assert fold("А-1") == fold("A-1")
    assert sheet_key("август_ 2023 ") == sheet_key("август_2023")


def test_period_merge_and_key():
    p = Period(None, 11, 2).merge(Period(2026, 1))
    assert p == Period(2026, 11, 2)
    assert p.key() == "2026-11-02"
    assert Period(2026, 11).granularity == "month"
