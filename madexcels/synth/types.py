"""Черновик сценария — результат перебора (search/), оформленный draft.py."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..model import Scenario
from ..verify import Comparison


@dataclass
class Draft:
    scenario: Scenario | None
    shape: str = ""
    reason: str = ""  # почему черновик не собран
    comparison: Comparison | None = None  # сравнение на первом примере
    notes: list[str] = field(default_factory=list)
    verify: object | None = None  # VerifyReport по всем примерам
    attempts: list[str] = field(default_factory=list)  # отвергнутые варианты и почему

    @property
    def ok(self) -> bool:
        if self.verify is not None:
            return self.verify.ok
        return self.comparison is not None and self.comparison.ok
