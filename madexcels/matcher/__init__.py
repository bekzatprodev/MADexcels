"""Модуль сопоставления: откуда взялся каждый столбец эталона.

match_task — конвейер из именованных этапов:
1. load_etalon     — эталон; столбцы, которые считаются формулой эталона, и итоговые строки
                     отделяются: в источниках ищется «урезанный» эталон;
2. read_sources    — сырые файлы задачи (без исключённых) и индекс их ячеек;
   learn_synonyms  — подписи строк эталона, написанные в сырье иначе, — по совпадающим числам (synonyms.py);
3. match_columns   — совпадения значений всех столбцов, согласование мест-источников для всех
                     столбцов сразу (places.py), затем для каждого столбца гипотезы по способам
                     из strategies.py (формула → значения → агрегат → вычисление → название) и выбор пользователя;
4. add_formula_columns — столбцы, объяснённые только формулой эталона;
5. find_labeled_rule   — общее правило «по подписям бюллетеня», если все столбцы найдены напрямую;
6. finish_notes        — пути значений (flow) и заметки для человека.

Результат — MatchReport (report.py): гипотезы с уверенностью и объяснением и общие правила,
из которых synth/ собирает черновик сценария.
"""

from __future__ import annotations

from pathlib import Path

from ..cells import CellIndex
from ..config import Thresholds
from ..i18n import _
from ..model import ExamplePair, Hypothesis, Task
from ..ops.runtime import eval_formula
from ..reader import read_file
from .decisions import apply_decision, hypothesis_key
from .flow import attach_flows
from .formulas import FormulaInfo, column_formulas
from .names import label_universe
from .places import resolve_places
from .report import METHOD_TEXT, ColumnReport, MatchReport
from .rules import labeled_rule
from .strategies import Context, column_hypotheses
from .synonyms import aliases, learn_synonyms
from .target import TargetTable, load_target
from .totals import TotalsSpec, detect_totals

__all__ = ["METHOD_TEXT", "ColumnReport", "MatchReport", "hypothesis_key", "load_target", "match_task"]


def match_task(task: Task, root: str | Path, example_no: int = 0, thresholds: Thresholds | None = None) -> MatchReport:
    th = thresholds or Thresholds()
    root = Path(root)
    ex = task.examples[example_no]
    excl = task.exclude or {}

    full, target, formulas, derived, totals, notes = load_etalon(root, ex, excl)
    sources, parsed, index = read_sources(root, ex, excl, th)
    report = MatchReport(
        task, example_no, target, index, sources, {}, parsed=parsed, full_target=full, derived=derived, totals=totals
    )
    report.notes += notes
    report.synonyms, syn_notes, report.synonym_pairs = learn_synonyms(target, index, th)
    report.notes += syn_notes
    report.info += syn_notes
    known = aliases()
    for raw, label in report.synonyms.items():
        known.setdefault(label, []).append(raw)
    ctx = Context(target, index, list(sources), th, formulas, label_universe(index.frame), known)
    match_columns(report, ctx)
    add_formula_columns(report, formulas, derived)
    find_labeled_rule(report)
    finish_notes(report)
    return report


# ---------------------------------------------------------------------------
# Этапы
# ---------------------------------------------------------------------------


def load_etalon(root: Path, ex: ExamplePair, excl: dict):
    """Эталон целиком и «урезанный»: без столбцов-формул и итоговых строк (их программа пересчитает сама)."""
    full = load_target(root / ex.file, ex.sheet)
    full.measures = [m for m in full.measures if m not in excl.get("columns", [])]
    formulas = column_formulas(full)
    derived = {
        c: fi.expr
        for c, fi in formulas.items()
        if fi.expr
        and fi.uniform
        and c in full.measures
        and c not in fi.deps
        and set(fi.deps) <= set(full.dims) | set(full.measures)
    }
    totals = detect_totals(full)
    notes = _reconcile_totals(full, totals, derived) if totals is not None else []
    target = full.reduced(list(derived), totals.rows if totals else [])
    return full, target, formulas, derived, totals, notes


def _reconcile_totals(full: TargetTable, totals: TotalsSpec, derived: dict) -> list[str]:
    """Столбцы-формулы в итоговых строках тоже считаются формулой, а не суммой."""
    for c in list(totals.unexplained) + list(totals.funcs):
        if c not in derived:
            continue
        v = eval_formula(full.frame, "__f", derived[c])["__f"].to_numpy()
        tol = 0.5 * 10 ** -min(full.decimals(c), 9) + 1e-9
        if all(abs(v[r] - float(full.frame[c].iloc[r])) <= tol for r in totals.rows):
            totals.funcs.pop(c, None)
            if c in totals.unexplained:
                totals.unexplained.remove(c)
    if not totals.unexplained:
        return []
    cols = ", ".join(f"«{c}»" for c in totals.unexplained)
    return [
        _(
            "итоговые строки: для {cols} итог не совпал ни с суммой, ни со средним — эти значения придётся сверить вручную",
            cols=cols,
        )
    ]


def read_sources(root: Path, ex: ExamplePair, excl: dict, th: Thresholds):
    """Сырые файлы задачи (без исключённых файлов и листов) и индекс их ячеек."""
    skip = set(excl.get("files", []))
    sources = {Path(s).name: s for s in ex.sources if s not in skip and Path(s).name not in skip}
    parsed = {}
    for name, rel in sources.items():
        pf = read_file(root / rel, th)
        pf.sheets = [s for s in pf.sheets if s.grid.sheet not in excl.get("sheets", [])]
        parsed[name] = pf
    return sources, parsed, CellIndex.from_files(list(parsed.values()))


def match_columns(report: MatchReport, ctx: Context) -> None:
    """Гипотезы для каждого столбца «урезанного» эталона; выбор пользователя ставит свою первой."""
    best = {col: vms[0] for col in report.target.measures if (vms := ctx.values(col))}
    notes = resolve_places(best)
    report.notes += notes
    report.info += notes
    for col in report.target.measures:
        cr, hyps = column_hypotheses(ctx, col)
        apply_decision(report.task, col, hyps, cr)
        cr.hypotheses = hyps
        report.columns[col] = cr
    report.series = ctx._series or []


def _formula_only(col: str, fi: FormulaInfo, params: dict | None = None) -> ColumnReport:
    h = Hypothesis(
        col,
        _("формула эталона"),
        "formula",
        1.0,
        fi.describe(),
        params=params or {},
        matched=fi.n_formulas,
        total=fi.n_cells,
    )
    return ColumnReport(col, [h], formula=fi)


def add_formula_columns(report: MatchReport, formulas: dict[str, FormulaInfo], derived: dict) -> None:
    """Столбцы, которые объясняет только формула эталона."""
    for col, expr in derived.items():
        fi = formulas[col]
        report.columns[col] = _formula_only(col, fi, {"expr": expr, "deps": fi.deps})
    if report.totals is not None:
        note = _("распознаны {what}", what=report.totals.describe())
        report.notes.append(note)
        report.info.append(note)
    for col, fi in formulas.items():  # формулы без сохранённых значений в файле эталона
        if col in report.columns or not fi.n_formulas:
            continue
        report.columns[col] = _formula_only(col, fi)
        report.notes.append(
            _(
                "«{col}»: в файле эталона нет сохранённых значений формул — откройте и сохраните его в Excel, чтобы сверить числа",
                col=col,
            )
        )


def find_labeled_rule(report: MatchReport) -> None:
    """Если все столбцы найдены напрямую — общее правило «на каждом листе строка X в блоке Y»."""
    solve = {c: report.columns[c] for c in report.target.measures if c in report.columns}
    direct = {c: cr.values[0] for c, cr in solve.items() if cr.values and cr.values[0].coverage == 1.0}
    if not direct:
        return
    if len(direct) != len(solve):
        report.labeled_reason = _("не все столбцы найдены напрямую")
        return
    report.labeled, report.labeled_reason = labeled_rule(direct, report.index.frame)
    rule = report.labeled
    if not rule:
        return
    for col, cr in solve.items():
        for h in cr.hypotheses:
            if h.method == "exact":
                h.explanation = _(
                    "совпало {matched} из {total}: на каждом листе — блок «{x}», строка «{row_text}», столбец за месяц самого листа",
                    matched=h.matched,
                    total=h.total,
                    x=rule.block_texts[col],
                    row_text=rule.row_text,
                )
                h.params["rule"] = "labeled"


def finish_notes(report: MatchReport) -> None:
    attach_flows(report)
    for col, cr in report.columns.items():
        if cr.stale_decision:
            report.notes.append(
                _("«{col}»: прежний выбор «по названию» не применён — источник найден по значениям", col=col)
            )
        if not cr.hypotheses:
            report.notes.append(_("для «{col}» источник не найден — укажите его вручную", col=col))
