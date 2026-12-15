"""Черновик сценария по отчёту сопоставления.

Сценарий ищет перебор цепочек (пакет search/, A*). Отдельных «простых форм» нет:
то, что раньше было ими, — обычные стартовые таблицы и шаги перебора:
- бюллетень (значения по подписям) — стартовая таблица extract_labeled
  из общего правила сопоставления (sources.plan_labeled), дальше — сводная по блокам;
- ряд → итоги за период (как дневной ряд → среднее за месяц) — чтение листов, склейка файлов и смена периодичности.

Приведение найденной таблицы к форме эталона — одно место (search/finish.py),
итоги и столбцы-формулы эталона — finalize.py. Решение проверяется на всех примерах задачи.
"""

from __future__ import annotations

from pathlib import Path

from ..config import Thresholds
from ..i18n import _
from ..knowledge import learned_synonyms
from ..ops.engine import describe_step
from .search import make_spec, search
from .search.loop import is_load
from .types import Draft

__all__ = ["Draft", "build_draft"]


def _root_of(report) -> Path:
    """Папка проекта: путь эталона = папка / examples[i].file."""
    ex = report.task.examples[report.example_no]
    p = Path(report.target.file)
    for _part in Path(ex.file).parts:
        p = p.parent
    return p


def build_draft(report, root: str | Path | None = None, search_time: float | None = None) -> Draft:
    """Найти сценарий, который воспроизводит эталон на всех примерах задачи."""
    root = Path(root) if root else _root_of(report)
    th = Thresholds()
    with learned_synonyms(getattr(report, "synonyms", {})):  # подписи, узнанные сопоставлением по числам
        res = search(
            report,
            root,
            time_limit=search_time if search_time is not None else th.search_time_limit_s,
            max_depth=th.max_chain_length,
        )
    stats = _(
        "перебор: просмотрено состояний {expanded}, построено {generated}, {seconds:.1f} с — {stop_reason}",
        expanded=res.expanded,
        generated=res.generated,
        seconds=res.seconds,
        stop_reason=res.stop_reason,
    )
    if res.solutions:
        best = res.solutions[0]
        best.attempts = res.rejected + [stats]
        for alt in res.solutions[1:]:
            steps = [describe_step(s) for s in alt.scenario.steps if not is_load(s) and s.op != "select_columns"]
            best.notes.append(_("альтернатива: ") + "; ".join(steps))
        return best
    reasons = []
    if report.labeled_reason:
        reasons.append(report.labeled_reason)
    reasons.append(_("перебор не нашёл решения ({x})", x=res.partial_text(make_spec(report.target))))
    return Draft(None, reason="; ".join(reasons), attempts=res.rejected + [stats] + res.notes)
