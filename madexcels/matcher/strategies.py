"""Способы сопоставления — единым списком, от надёжного к слабому.

У каждого способа один интерфейс: «контекст + столбец эталона → гипотезы».
Порядок и уверенность — в STRATEGIES и CONFIDENCE ниже; больше нигде.

Как добавить способ:
1. функция `by_<что>(ctx, col, cr, hyps) -> list[Hypothesis]` — найти совпадения,
   сохранить сырые результаты в `cr` (для черновика сценария) и вернуть гипотезы;
2. строка в STRATEGIES (где в порядке и всегда ли запускать) и вес в CONFIDENCE.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from ..cells import CellIndex
from ..config import Thresholds
from ..i18n import Labels, _, translate
from ..model import Hypothesis
from .aggregate import Series, build_series, match_aggregate
from .calc import match_calc
from .evidence import weigh
from .formulas import FormulaInfo
from .names import match_names
from .report import ColumnReport
from .target import TargetTable
from .values import ValueMatch, match_values

# Уверенность гипотезы = вес способа × доля совпавших значений
# (для способов «по значениям» — ещё × сила довода, см. evidence.py)
CONFIDENCE = {
    "exact": 0.95,
    "round": 0.9,
    "scale": 0.85,
    "spread": 0.85,
    "aggregate": 0.8,
    "calc": 0.75,
    "name": 0.4,  # × сходство названия (0–1)
}
VALUE_NOTES = Labels(
    {
        "round": "эталон округлён до {digits} знаков",
        "scale": "{label}",
        "spread": "значение за месяц повторяется в каждом дне месяца",
    }
)


@dataclass
class Context:
    """Что нужно способам сопоставления о задаче (общее для всех столбцов)."""

    target: TargetTable
    index: CellIndex
    files: list[str]  # имена сырых файлов по порядку задачи (поздний файл важнее)
    thresholds: Thresholds
    formulas: dict[str, FormulaInfo]
    universe: list  # все подписи сырых данных — для поиска по названию
    aliases: dict[str, list[str]] = field(default_factory=dict)  # подпись эталона → написания в сырье (синонимы)
    _series: list[Series] | None = field(default=None, repr=False)
    _values: dict[str, list[ValueMatch]] = field(default_factory=dict, repr=False)

    def values(self, col: str) -> list[ValueMatch]:
        """Совпадения значений столбца — ищутся один раз (их уточняет согласование мест, places.py)."""
        if col not in self._values:
            self._values[col] = match_values(self.target, col, self.index, aliases=self.aliases)
        return self._values[col]

    def series(self) -> list[Series]:
        """Ряды для агрегации — строятся один раз и только если понадобились."""
        if self._series is None:
            grans = ("day", "month") if self.target.granularity in ("quarter", "year") else ("day",)
            self._series = build_series(self.index.frame, self.files, grans)
        return self._series


def explained(hyps: list[Hypothesis]) -> bool:
    """Столбец уже полностью объяснён значениями (формула и название не в счёт)."""
    return any(h.coverage == 1.0 and h.method not in ("formula", "name") for h in hyps)


# ---------------------------------------------------------------------------
# Способы
# ---------------------------------------------------------------------------


def by_formula(ctx: Context, col: str, cr: ColumnReport, hyps: list[Hypothesis]) -> list[Hypothesis]:
    fi = ctx.formulas.get(col)
    cr.formula = fi
    if not fi or not fi.n_formulas:
        return []
    share = fi.n_formulas / max(1, fi.n_cells)
    return [
        Hypothesis(
            col,
            _("формула эталона"),
            "formula",
            round(share, 3),
            fi.describe(),
            matched=fi.n_formulas,
            total=fi.n_cells,
        )
    ]


def _dominant(vm: ValueMatch) -> dict:
    """Самые частые метки совпавших ячеек: файл, блок, строка, столбец; и сколько листов."""
    h = vm.hits.drop_duplicates("trow")

    def top(c):
        vc = h[c].value_counts()
        return vc.index[0] if len(vc) else ""

    return {
        "file": top("file"),
        "sheets": h.sheet.nunique(),
        "block": top("block"),
        "row_label": top("row_label"),
        "col_label": top("col_label"),
    }


def _source_desc(d: dict) -> str:
    return _(
        "файл {x}, листов: {x2}, блок «{x3}», строка «{x4}», столбец «{x5}»",
        x=d["file"],
        x2=d["sheets"],
        x3=d["block"],
        x4=d["row_label"],
        x5=d["col_label"],
    )


def by_values(ctx: Context, col: str, cr: ColumnReport, hyps: list[Hypothesis]) -> list[Hypothesis]:
    cr.values = ctx.values(col)
    out = []
    for vm in cr.values:
        params = {**vm.params, "label": translate(vm.params["label"])} if "label" in vm.params else vm.params
        note = VALUE_NOTES.get(vm.method, "").format(**params)
        dom = _dominant(vm)
        src = _source_desc(dom)
        ev = weigh(vm.seen, col, [dom["col_label"], dom["block"], dom["row_label"]], ctx.thresholds)
        tail = ""
        if ev.name_score:
            tail += "; " + _("название совпадает с подписью источника")
        if ev.weak:
            tail += "; " + _("совпали в основном частые числа (0, 100 и т. п.) — источник может оказаться случайным")
        out.append(
            Hypothesis(
                col,
                src,
                vm.method,
                round(CONFIDENCE[vm.method] * vm.coverage * ev.factor, 3),
                _("совпало {matched} из {total}", matched=vm.matched, total=vm.total)
                + (f" ({note})" if note else "")
                + f": {src}"
                + tail,
                params=dict(vm.params),
                needs_confirmation=ev.weak,
                matched=vm.matched,
                total=vm.total,
            )
        )
    return out


def by_aggregate(ctx: Context, col: str, cr: ColumnReport, hyps: list[Hypothesis]) -> list[Hypothesis]:
    cr.aggregates = match_aggregate(ctx.target, col, ctx.series())
    return [
        Hypothesis(
            col,
            _("ряд «{label}» ({x})", label=am.series.label, x=", ".join(am.series.files)),
            "aggregate",
            round(CONFIDENCE["aggregate"] * am.coverage, 3),
            _(
                "совпало {matched} из {total}: {x}; файлы: {x2}",
                matched=am.matched,
                total=am.total,
                x=am.describe(),
                x2=", ".join(am.series.files),
            ),
            params={"series": am.series.key, "func": am.func, "fill": am.fill, "rounding": am.rounding},
            matched=am.matched,
            total=am.total,
        )
        for am in cr.aggregates[:3]
    ]


def by_calc(ctx: Context, col: str, cr: ColumnReport, hyps: list[Hypothesis]) -> list[Hypothesis]:
    cr.calcs = match_calc(ctx.target, col, [m for m in ctx.target.measures if m != col])
    return [
        Hypothesis(
            col,
            cm.formula,
            "calc",
            round(CONFIDENCE["calc"] * cm.coverage, 3),
            _("совпало {matched} из {total}: {formula}", matched=cm.matched, total=cm.total, formula=cm.formula),
            params={"op": cm.op, **cm.params},
            matched=cm.matched,
            total=cm.total,
        )
        for cm in cr.calcs[:3]
    ]


def by_name(ctx: Context, col: str, cr: ColumnReport, hyps: list[Hypothesis]) -> list[Hypothesis]:
    """Похожие названия. Подтверждено, если тот же источник уже найден по значениям."""
    cr.names = match_names(col, ctx.universe, ctx.thresholds.fuzzy_alternative)
    found = [h for h in hyps if h.method != "name"]
    out = []
    for nc in cr.names:
        confirmed = any(nc.full and nc.full in h.explanation for h in found) or any(
            nc.text in str(h.params.get("series", "")) for h in found
        )
        if confirmed:
            tail = _("совпадает с источником, найденным по значениям")
        elif found:
            tail = _("но по значениям источник другой — это лишь похожее название")
        else:
            tail = _("по значениям источник не найден — нужен выбор пользователя")
        out.append(
            Hypothesis(
                col,
                f"{translate(nc.where)} «{nc.text}»",
                "name",
                round(CONFIDENCE["name"] * nc.score / 100, 3),
                _(
                    "похожее название ({score:.0f}/100): {where} «{text}» — {tail}",
                    score=nc.score,
                    where=translate(nc.where),
                    text=nc.text,
                    tail=tail,
                ),
                params={"text": nc.text, "where": nc.where, "score": nc.score, "full": nc.full},
                needs_confirmation=not confirmed,
            )
        )
    return out


@dataclass(frozen=True)
class Strategy:
    name: str
    find: Callable[[Context, str, ColumnReport, list[Hypothesis]], list[Hypothesis]]
    only_if_unexplained: bool  # запускать, только если предыдущие способы не объяснили столбец полностью


STRATEGIES = [
    Strategy("formula", by_formula, only_if_unexplained=False),
    Strategy("values", by_values, only_if_unexplained=False),
    Strategy("aggregate", by_aggregate, only_if_unexplained=True),
    Strategy("calc", by_calc, only_if_unexplained=True),
    Strategy("name", by_name, only_if_unexplained=False),
]


def column_hypotheses(ctx: Context, col: str) -> tuple[ColumnReport, list[Hypothesis]]:
    """Все гипотезы для столбца — по способам из STRATEGIES, лучшие первыми."""
    cr = ColumnReport(col)
    hyps: list[Hypothesis] = []
    for s in STRATEGIES:
        if s.only_if_unexplained and explained(hyps):
            continue
        hyps += s.find(ctx, col, cr, hyps)
    hyps.sort(key=lambda h: -h.confidence)
    return cr, hyps
