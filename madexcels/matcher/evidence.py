"""Общий балл гипотезы «по значениям»: числа, их редкость и название — вместе.

Совпадение числа — довод тем сильнее, чем меньше шанс совпасть случайно.
Число с k значащими цифрами случайно равно одной из N ячеек сырья с шансом
примерно N · 10^−k. N — «зона» сверки: ячейки того же периода (или той же строки),
ведь только с ними число и сравнивалось. Поэтому 0 и 100 (k = 0 и 1) почти
ничего не доказывают, а 51 372,4 (k = 6) — много, даже в большом файле.

Сила довода — в битах: −log2(шанс). Биты разных значений складываются
(каждое разное значение — один раз: значение месяца, повторённое в 30 днях,
не делает довод в 30 раз сильнее). Если название столбца эталона похоже на
подпись найденного источника, это ещё один довод — тоже в битах.

Итог: уверенность = вес способа × доля совпавших строк × множитель силы довода
(от evidence_floor при 0 бит до 1 при evidence_bits и больше). Слабый довод
(одни частые числа, название не помогает) помечается «требует подтверждения».
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..config import Thresholds
from .names import similarity


def significant_digits(v: float) -> int:
    """Значащие цифры числа: 0 → 0, 100 → 1, 2025 → 4, 51.37 → 4, 0.05 → 1."""
    if not math.isfinite(v) or v == 0:
        return 0
    mantissa = f"{abs(v):.10g}".split("e")[0]
    return len(mantissa.replace(".", "").lstrip("0").rstrip("0"))


def value_bits(v: float, zone: int) -> float:
    """Сколько бит доказывает совпадение числа v с одной из `zone` ячеек, с которыми оно сверялось."""
    return max(0.0, -math.log2(min(1.0, max(1, zone) * 10.0 ** -significant_digits(v))))


@dataclass
class Evidence:
    value_bits: float  # из совпавших чисел
    name_score: float  # сходство названия с подписью источника, 0–100 (0 — ниже порога)
    name_bits: float
    factor: float  # множитель уверенности, evidence_floor..1
    weak: bool  # довод слабый — нужна проверка человеком

    @property
    def bits(self) -> float:
        return self.value_bits + self.name_bits


def weigh(seen: list[tuple[float, int]], col: str, source_labels: list[str], th: Thresholds) -> Evidence:
    """Общий балл: биты совпавших чисел (seen — пары «значение, зона») + бонус за похожее название источника."""
    per_value: dict[float, float] = {}
    for v, zone in seen:
        key = round(v, 9)
        per_value[key] = max(per_value.get(key, 0.0), value_bits(v, zone))
    vbits = sum(per_value.values())
    score = similarity(col, source_labels)
    if score < th.fuzzy_alternative:
        score = 0.0
    nbits = th.name_agree_bits * score / 100
    strength = min(1.0, (vbits + nbits) / th.evidence_bits) if th.evidence_bits > 0 else 1.0
    factor = th.evidence_floor + (1 - th.evidence_floor) * strength
    return Evidence(vbits, score, nbits, factor, strength < th.evidence_weak)
