"""Общий балл гипотезы «по значениям»: редкость чисел и согласие названия (matcher/evidence.py)."""

import pytest
from helpers import make_dirs, write_rows

from madexcels.config import Thresholds
from madexcels.matcher import match_task
from madexcels.matcher.evidence import significant_digits, value_bits, weigh
from madexcels.model import ExamplePair, Task


@pytest.mark.parametrize(
    "v, digits",
    [(0.0, 0), (100.0, 1), (2000.0, 1), (2025.0, 4), (51.37, 4), (0.05, 1), (-3.5, 2), (51.370000000000005, 4)],
)
def test_significant_digits(v, digits):
    assert significant_digits(v) == digits


def test_rare_number_weighs_more_than_common():
    assert value_bits(0.0, 5) == 0  # ноль ничего не доказывает
    assert value_bits(100.0, 5) < 2  # «круглое» число — слабый довод даже в маленькой зоне
    assert value_bits(51372.4, 5) > 15  # редкое число — сильный
    assert value_bits(51372.4, 1000) < value_bits(51372.4, 5)  # в большой зоне легче совпасть случайно
    assert value_bits(5.0, 1000) == 0


def test_repeated_value_counted_once():
    th = Thresholds()
    once = weigh([(51.37, 10)], "x", [], th)
    many = weigh([(51.37, 10)] * 30, "x", [], th)  # значение месяца, повторённое в каждом дне
    assert many.value_bits == once.value_bits


def test_name_agreement_adds_bits():
    th = Thresholds()
    seen = [(5.0, 2), (7.0, 2)]
    plain = weigh(seen, "показатель", ["выручка", "Север"], th)
    named = weigh(seen, "выручка", ["выручка", "Север"], th)
    assert plain.name_bits == 0 and plain.weak
    assert named.name_bits > 0 and not named.weak and named.factor > plain.factor


def _project(tmp_path, target_col, values):
    """Сырьё: регионы с «выручкой» (5, 7 — короткие числа) и «суммой» (редкие числа); эталон — один столбец."""
    make_dirs(tmp_path, "raw", "examples")
    write_rows(
        tmp_path / "raw" / "src.xlsx",
        [["Север", 5.0, 51372.4], ["Юг", 7.0, 18843.9]],
        header=["регион", "выручка", "сумма"],
    )
    write_rows(
        tmp_path / "examples" / "e.xlsx",
        [["Север", values[0]], ["Юг", values[1]]],
        header=["регион", target_col],
    )
    rep = match_task(Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/src.xlsx"])]), tmp_path)
    return rep.columns[target_col].best


def test_rare_values_are_confident(tmp_path):
    best = _project(tmp_path, "итог", (51372.4, 18843.9))
    assert best.method == "exact" and not best.needs_confirmation
    assert best.confidence == pytest.approx(0.95)


def test_short_values_with_unrelated_name_need_confirmation(tmp_path):
    best = _project(tmp_path, "итог", (5.0, 7.0))
    assert best.method == "exact" and best.coverage == 1.0
    assert best.needs_confirmation and best.confidence < 0.8


def test_short_values_confirmed_by_name(tmp_path):
    best = _project(tmp_path, "выручка", (5.0, 7.0))
    assert best.method == "exact" and not best.needs_confirmation
