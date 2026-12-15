"""Отчёт сопоставления: гипотезы по каждому столбцу эталона и общие правила."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..cells import CellIndex
from ..i18n import Labels, _
from ..model import Hypothesis, Task
from .aggregate import AggMatch, Series
from .calc import CalcMatch
from .formulas import FormulaInfo
from .names import NameCandidate
from .rules import LabeledRule
from .target import TargetTable
from .values import ValueMatch

# Название способа сопоставления для человека
GRAN_TEXT = Labels({"day": "день", "month": "месяц", "quarter": "квартал", "year": "год"})
METHOD_TEXT = Labels(
    {
        "formula": "по формуле",
        "exact": "точное совпадение",
        "round": "после округления",
        "scale": "после пересчёта масштаба",
        "spread": "значение месяца на каждый день",
        "aggregate": "агрегация",
        "calc": "вычисление",
        "name": "по названию",
    }
)


@dataclass
class ColumnReport:
    """Всё, что найдено для одного столбца эталона. Гипотезы — от лучшей к худшей."""

    name: str
    hypotheses: list[Hypothesis] = field(default_factory=list)
    values: list[ValueMatch] = field(default_factory=list)  # совпадения значений (точно / округление / масштаб)
    aggregates: list[AggMatch] = field(default_factory=list)  # итоги рядов
    calcs: list[CalcMatch] = field(default_factory=list)  # вычисления из других столбцов
    names: list[NameCandidate] = field(default_factory=list)  # похожие названия
    formula: FormulaInfo | None = None
    stale_decision: bool = False  # прежний выбор пользователя «по названию» больше не нужен

    @property
    def best(self) -> Hypothesis | None:
        return self.hypotheses[0] if self.hypotheses else None


@dataclass
class MatchReport:
    task: Task
    example_no: int
    target: TargetTable  # эталон без столбцов-формул и итоговых строк — его ищут в источниках
    index: CellIndex
    sources: dict[str, str]  # имя файла → путь из задачи
    columns: dict[str, ColumnReport]
    labeled: LabeledRule | None = None
    labeled_reason: str = ""
    series: list[Series] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)  # заметки-сведения (не предупреждения), тоже есть в notes
    parsed: dict = field(default_factory=dict)  # имя файла → ParsedFile
    full_target: TargetTable | None = None  # эталон целиком
    derived: dict = field(default_factory=dict)  # {столбец: выражение} — считаются по формуле эталона
    totals: object | None = None  # TotalsSpec — итоговые строки
    synonyms: dict[str, str] = field(default_factory=dict)  # {подпись в сырье: подпись эталона}, узнаны по числам
    synonym_pairs: list[tuple[str, str]] = field(default_factory=list)  # те же пары, как написано — для показа

    @property
    def etalon(self) -> TargetTable:
        return self.full_target or self.target

    def text(self) -> str:
        t = self.target
        lines = [
            _(
                "Эталон: {name}, лист «{sheet}»: {n} строк; подписи: {x}; показатели: {x2}; период строк: {x3}",
                name=Path(t.file).name,
                sheet=t.sheet,
                n=t.n,
                x=", ".join(t.dims) or "—",
                x2=", ".join(t.measures),
                x3=GRAN_TEXT.get(t.granularity, t.granularity) if t.granularity else _("нет"),
            )
        ]
        for col, cr in self.columns.items():
            lines.append(f"\n«{col}»")
            if not cr.hypotheses:
                lines.append(_("   источник не найден"))
            for i, h in enumerate(cr.hypotheses[:4], 1):
                flag = _("  [требует подтверждения]") if h.needs_confirmation else ""
                cov = f" — {h.matched}/{h.total}" if h.total else ""
                lines.append(
                    _(
                        "   {i}. {x}, уверенность {confidence:.0%}{cov}{flag}",
                        i=i,
                        x=METHOD_TEXT.get(h.method, h.method),
                        confidence=h.confidence,
                        cov=cov,
                        flag=flag,
                    )
                )
                lines.append(f"      {h.explanation}")
        if self.labeled:
            lines.append(_("\nОбщее правило: {explanation}", explanation=self.labeled.explanation))
            for a in self.labeled.alternatives:
                lines.append(_("   альтернатива: {a}", a=a))
        elif self.labeled_reason:
            lines.append(
                _("\nПравило «по подписям бюллетеня» не подходит: {labeled_reason}", labeled_reason=self.labeled_reason)
            )
        for n in self.notes:
            lines.append(f"! {n}")
        return "\n".join(lines)
