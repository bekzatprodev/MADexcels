"""Выбор пользователя на странице «Источники» (task.decisions) и как он влияет на гипотезы."""

from __future__ import annotations

from ..model import Hypothesis, Task
from .report import ColumnReport

# Параметры гипотезы, по которым выбор узнаётся при следующем сопоставлении
KEY_PARAMS = (
    "series",
    "func",
    "fill",
    "rounding",
    "factor",
    "digits",
    "op",
    "left",
    "right",
    "column",
    "text",
    "where",
)


def hypothesis_key(h: Hypothesis) -> dict:
    """Что запоминается о выборе пользователя: способ и существенные параметры."""
    return {"method": h.method, "params": {k: v for k, v in h.params.items() if k in KEY_PARAMS}}


def apply_decision(task: Task, col: str, hyps: list[Hypothesis], cr: ColumnReport) -> None:
    """Выбранная пользователем гипотеза встаёт первой и перестаёт «требовать подтверждения»."""
    by_values = any(h.method != "name" and h.coverage == 1.0 for h in hyps)
    for d in task.decisions or []:
        if d.get("column") != col or d.get("kind", "hypothesis") != "hypothesis":
            continue
        no_value_source = d.get(
            "no_value_source", "источник не найден" in d.get("text", "")
        )  # старые задачи — по тексту
        if d.get("choice", {}).get("method") == "name" and by_values and no_value_source:
            # выбор «по названию» делался, когда источник по значениям не находился;
            # теперь он найден — слабый сигнал его не перебивает
            cr.stale_decision = True
            continue
        for i, h in enumerate(hyps):
            if hypothesis_key(h) == d.get("choice", {}):
                h.needs_confirmation = False
                h.params["chosen_by_user"] = True
                hyps.insert(0, hyps.pop(i))
                if h.method == "aggregate":
                    for j, a in enumerate(cr.aggregates):
                        if (a.series.key, a.func, a.fill) == (h.params["series"], h.params["func"], h.params["fill"]):
                            cr.aggregates.insert(0, cr.aggregates.pop(j))
                            break
                break
