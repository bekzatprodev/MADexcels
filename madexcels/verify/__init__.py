"""Проверка сценария: результат сравнивается с эталоном на всех примерах задачи.

Сравнение (спецификация, раздел 9):
- столбцы: число и порядок (по позиции); разные названия — замечание, не ошибка;
- строки: число; строки сопоставляются по подписям (год/месяц, дата, категория),
  поэтому видно, каких строк не хватает и какие лишние;
- значения: числа — точно или в пределах допуска на округление эталона
  (половина последнего знака), даты и текст — точно.

Итог по каждой ячейке: «точно», «в допуске» (метка качества) или «расхождение».
Критерий приёма: на всех примерах нет расхождений, лишних и недостающих строк.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ..config import DEFAULTS as TH
from ..i18n import _
from ..matcher.target import load_target
from ..model import Q_TOLERANCE, QualityFlag, Scenario, Step, Task, period_start
from ..names import FLAG_MANUAL, cell_text, is_service, key_columns, key_text
from ..ops.engine import ScenarioError, run_scenario
from ..ops.runtime import find_period_parts
from ..quality import flags_from_issues, flags_from_result, summarize
from ..reader.tables import ROW_COL

EXACT, TOLERANCE, MISMATCH = "точно", "в допуске", "расхождение"


def _decimals(s: pd.Series) -> int:
    best = 0
    for v in s.dropna():
        r = repr(float(v))
        if "e" in r:
            return 10
        if "." in r:
            best = max(best, len(r.split(".")[1].rstrip("0")))
    return min(best, 10)


@dataclass
class Comparison:
    ok: bool
    n_rows: tuple[int, int]  # (результат, эталон)
    n_cols: tuple[int, int]
    mismatches: list[dict[str, Any]] = field(default_factory=list)
    tolerance: list[dict[str, Any]] = field(default_factory=list)
    n_exact: int = 0
    missing_rows: list[str] = field(default_factory=list)  # есть в эталоне, нет в результате
    extra_rows: list[str] = field(default_factory=list)  # есть в результате, нет в эталоне
    warnings: list[str] = field(default_factory=list)
    max_abs_diff: float = 0.0
    aligned_by: str = ""  # пусто — по позиции; иначе как сопоставлены строки
    cell_status: dict[tuple[int, int], str] = field(default_factory=dict)  # (строка результата, столбец) → статус

    def summary(self) -> str:
        if self.ok:
            tol = _(", из них в допуске: {n}", n=len(self.tolerance)) if self.tolerance else ""
            return _(
                "совпадает с эталоном: {x} строк × {x2} столбцов{tol}", x=self.n_rows[1], x2=self.n_cols[1], tol=tol
            )
        parts = []
        if self.n_cols[0] != self.n_cols[1]:
            parts.append(_("столбцов {x} вместо {x2}", x=self.n_cols[0], x2=self.n_cols[1]))
        if self.n_rows[0] != self.n_rows[1]:
            parts.append(_("строк {x} вместо {x2}", x=self.n_rows[0], x2=self.n_rows[1]))
        if self.missing_rows:
            parts.append(_("нет строк эталона: {n}", n=len(self.missing_rows)))
        if self.extra_rows:
            parts.append(_("лишних строк: {n}", n=len(self.extra_rows)))
        if self.mismatches:
            parts.append(
                _(
                    "расхождений в ячейках: {n}, наибольшее {max_abs_diff:.6g}",
                    n=len(self.mismatches),
                    max_abs_diff=self.max_abs_diff,
                )
            )
        return _("не совпадает: ") + "; ".join(parts)


def compare_frames(
    result: pd.DataFrame, etalon: pd.DataFrame, atol: float = 1e-9, rtol: float = 1e-12, max_report: int = 500
) -> Comparison:
    """Сравнить результат с эталоном. Служебные столбцы (с «_») не учитываются."""
    res = result[[c for c in result.columns if not is_service(c)]].reset_index(drop=True)
    et = etalon[[c for c in etalon.columns if not is_service(c)]].reset_index(drop=True)
    cmp = Comparison(ok=True, n_rows=(len(res), len(et)), n_cols=(res.shape[1], et.shape[1]))
    if res.shape[1] != et.shape[1]:
        cmp.ok = False
    ncols = min(res.shape[1], et.shape[1])
    for j in range(ncols):
        en, rn = str(et.columns[j]), str(res.columns[j])
        if not en.startswith("[") and en != rn:
            cmp.warnings.append(_("столбец {x}: в эталоне «{en}», в результате «{rn}»", x=j + 1, en=en, rn=rn))

    # сопоставление строк: по подписям, если они однозначны, иначе по позиции
    kc = key_columns(et)
    pairs: list[tuple[int, int]] = []
    if kc and len(kc) <= ncols:
        ek = ["|".join(key_text(et.iloc[i, j]) for j in range(len(kc))) for i in range(len(et))]
        rk = ["|".join(key_text(res.iloc[i, j]) for j in range(len(kc))) for i in range(len(res))]
        if len(set(ek)) == len(ek) and len(set(rk)) == len(rk):
            pos = {k: i for i, k in enumerate(rk)}
            pairs = [(i, pos[k]) for i, k in enumerate(ek) if k in pos]
            cmp.missing_rows = [
                " | ".join(cell_text(et.iloc[i, j]) for j in range(len(kc))) for i, k in enumerate(ek) if k not in pos
            ]
            eks = set(ek)
            cmp.extra_rows = [
                " | ".join(cell_text(res.iloc[i, j]) for j in range(len(kc))) for i, k in enumerate(rk) if k not in eks
            ]
            cmp.aligned_by = _("подписям строк")
            if [r for _, r in pairs] != sorted(r for _, r in pairs):
                cmp.warnings.append(_("строки идут в другом порядке, чем в эталоне"))
    if not pairs and not cmp.missing_rows:
        pairs = [(i, i) for i in range(min(len(res), len(et)))]
        if len(res) != len(et):
            cmp.ok = False
    if cmp.missing_rows or cmp.extra_rows:
        cmp.ok = False

    def label(ei: int) -> str:
        return " | ".join(cell_text(et.iloc[ei, j]) for j in range(len(kc))) if kc else _("строка {x}", x=ei + 1)

    for j in range(ncols):
        a, b = et.iloc[:, j], res.iloc[:, j]
        col = str(et.columns[j])
        if len(a) and a.isna().all() and b.notna().any():
            cmp.warnings.append(
                _("«{col}»: в эталоне нет значений (формулы не пересчитаны?) — столбец не сверялся", col=col)
            )
            continue
        numeric = a.dtype.kind in "fi" and b.dtype.kind in "fi"
        tol = 0.5 * 10 ** -_decimals(a) + 1e-12 if numeric and _decimals(a) < 10 else 0.0
        for ei, ri in pairs:
            ev, rv = a.iloc[ei], b.iloc[ri]
            if numeric:
                x, y = float(ev), float(rv)
                if (np.isnan(x) and np.isnan(y)) or np.isclose(y, x, atol=atol, rtol=rtol):
                    status = EXACT
                elif not np.isnan(x) and not np.isnan(y) and tol and abs(y - x) <= tol:
                    status = TOLERANCE
                else:
                    status = MISMATCH
                diff = abs(y - x) if not (np.isnan(x) or np.isnan(y)) else float("inf")
            else:
                same = key_text(ev) == key_text(rv) if not isinstance(ev, str) else str(ev).strip() == str(rv).strip()
                status, diff = (EXACT if same else MISMATCH), None
            cmp.cell_status[(ri, j)] = status
            if status == EXACT:
                cmp.n_exact += 1
                continue
            item = {
                "row": ei,
                "result_row": ri,
                "label": label(ei),
                "col": col,
                "col_no": j,
                "expected": ev,
                "got": rv,
                "diff": diff,
            }
            if status == TOLERANCE:
                cmp.tolerance.append(item)
            else:
                cmp.ok = False
                if diff is not None:
                    cmp.max_abs_diff = max(cmp.max_abs_diff, diff)
                if len(cmp.mismatches) < max_report:
                    cmp.mismatches.append(item)
    return cmp


# ---------------------------------------------------------------------------
# Проверка сценария на примерах задачи
# ---------------------------------------------------------------------------


@dataclass
class ExampleCheck:
    example_no: int
    etalon: str
    sheet: str | None
    comparison: Comparison | None
    result: pd.DataFrame | None
    etalon_frame: pd.DataFrame | None
    flags: list[QualityFlag] = field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and self.comparison is not None and self.comparison.ok


@dataclass
class VerifyReport:
    scenario: Scenario
    task: Task | None
    checks: list[ExampleCheck]

    @property
    def ok(self) -> bool:
        return bool(self.checks) and all(c.ok for c in self.checks)

    def text(self) -> str:

        lines = [
            _(
                "Проверка сценария «{name}» (версия {version}) на примерах: {n}",
                name=self.scenario.name,
                version=self.scenario.version,
                n=len(self.checks),
            )
        ]
        for c in self.checks:
            mark = "✓" if c.ok else "✗"
            lines.append(
                _("\n{mark} Пример {x}: {name}", mark=mark, x=c.example_no + 1, name=Path(c.etalon).name)
                + (_(", лист «{sheet}»", sheet=c.sheet) if c.sheet else "")
            )
            if c.error:
                lines.append(_("   ошибка: {error}", error=c.error))
                continue
            cmp = c.comparison
            lines.append(
                _(
                    "   {x}; строки сопоставлены по {aligned_by}",
                    x=cmp.summary(),
                    aligned_by=cmp.aligned_by or _("позиции"),
                )
            )
            for w in cmp.warnings:
                lines.append(_("   замечание: {w}", w=w))
            for r in cmp.missing_rows[:10]:
                lines.append(_("   нет строки эталона: {r}", r=r))
            for r in cmp.extra_rows[:10]:
                lines.append(_("   лишняя строка: {r}", r=r))
            for m in cmp.mismatches[:15]:
                d = (
                    _(" (разница {diff:.6g})", diff=m["diff"])
                    if isinstance(m["diff"], float) and np.isfinite(m["diff"])
                    else ""
                )
                lines.append(
                    _(
                        "   расхождение: {label}, «{col}»: эталон {x}, получено {x2}{d}",
                        label=m["label"],
                        col=m["col"],
                        x=cell_text(m["expected"]),
                        x2=cell_text(m["got"]),
                        d=d,
                    )
                )
            if len(cmp.mismatches) > 15:
                lines.append(_("   ... и ещё {x}", x=len(cmp.mismatches) - 15))
            for s in summarize(c.flags):
                lines.append(_("   пометка: {s}", s=s))
        lines.append(
            _("\nИтог: ")
            + (
                _("сценарий принят — результат совпадает с эталоном на всех примерах")
                if self.ok
                else _("сценарий НЕ принят")
            )
        )
        return "\n".join(lines)


def bind_example(scenario: Scenario, task: Task, example_no: int, period_from: str | None = None) -> Scenario:
    """Подставить в сценарий файлы и начальный период нужного примера.

    Параметры-файлы сценария (kind="path", кроме OUTPUT) по порядку соответствуют
    сырым файлам примера.
    """
    sc = copy.deepcopy(scenario)
    ex = task.examples[example_no]
    file_params = [k for k, e in sc.param_entries().items() if e["kind"] == "path" and k != "OUTPUT"]
    if len(file_params) != len(ex.sources):
        raise ValueError(
            _("в сценарии файлов {n}, а в примере {x} — {n2}", n=len(file_params), x=example_no + 1, n2=len(ex.sources))
        )
    for k, src in zip(file_params, ex.sources):
        e = sc.params[k]
        if isinstance(e, dict) and "value" in e:
            e["value"] = src
        else:
            sc.params[k] = {"value": src, "kind": "path"}
    if period_from and "PERIOD_FROM" in sc.params:
        e = sc.params["PERIOD_FROM"]
        if isinstance(e, dict) and "value" in e:
            e["value"] = period_from
        else:
            sc.params["PERIOD_FROM"] = period_from
    return sc


def _period_from(target) -> str | None:

    first = next((p for p in target.periods if p), "")
    return period_start(first) or None


def _split_issues(issues: list[str], period_from: str | None) -> tuple[list[str], list[str]]:
    """Замечания к листам, период которых раньше начала результата, отделяются."""
    import re

    if not period_from:
        return issues, []
    inside, outside = [], []
    for i in issues:
        m = re.search(r"лист «([^»]+)»", i)
        if m:
            y, mo, _d, _q = find_period_parts(m.group(1))
            if y is not None:
                key = f"{y:04d}-{(mo or 12):02d}"
                if key < period_from[:7]:
                    outside.append(i)
                    continue
        inside.append(i)
    return inside, outside


def check_example(scenario: Scenario, task: Task, example_no: int, root: str | Path, target=None) -> ExampleCheck:

    root = Path(root)
    ex = task.examples[example_no]
    chk = ExampleCheck(example_no, ex.file, ex.sheet, None, None, None)
    try:
        target = target or load_target(root / ex.file, ex.sheet)
        sc = bind_example(scenario, task, example_no, _period_from(target))
        rr = run_scenario(sc, root)
    except (ScenarioError, ValueError) as e:
        chk.error = str(e)
        return chk
    chk.result = rr.result
    chk.etalon_frame = target.frame.drop(columns=[ROW_COL])
    chk.comparison = compare_frames(chk.result, chk.etalon_frame)
    inside, outside = _split_issues(rr.issues, _period_from(target))
    chk.flags = flags_from_result(chk.result) + flags_from_issues(inside)
    if outside:
        chk.flags.append(QualityFlag("source_warning_outside", _("{n} шт., на результат не влияют", n=len(outside))))
    for t in chk.comparison.tolerance:
        chk.flags.append(
            QualityFlag(
                Q_TOLERANCE,
                _("«{col}»: эталон {expected}, получено {got}", col=t["col"], expected=t["expected"], got=t["got"]),
                t["label"],
            )
        )
    return chk


def verify_scenario(scenario: Scenario, task: Task, root: str | Path, targets: dict | None = None) -> VerifyReport:
    """Выполнить сценарий на каждом примере задачи и сравнить с эталонами."""
    checks = [check_example(scenario, task, i, root, (targets or {}).get(i)) for i in range(len(task.examples))]
    return VerifyReport(scenario, task, checks)


def propose_exceptions(
    check: ExampleCheck, max_share: float = TH.exceptions_max_share, max_cells: int = TH.exceptions_max_cells
) -> Step | None:
    """Если расхождений немного и все строки на месте, предложить сохранить значения эталона
    как ручные исключения (шаг set_values). Решение принимает пользователь."""
    cmp = check.comparison
    if cmp is None or cmp.ok or cmp.missing_rows or cmp.extra_rows or cmp.n_cols[0] != cmp.n_cols[1]:
        return None
    total = cmp.n_exact + len(cmp.tolerance) + len(cmp.mismatches)
    if not cmp.mismatches or len(cmp.mismatches) > max(max_cells, 0) or len(cmp.mismatches) > max_share * total + 3:
        return None
    res = check.result
    keys = key_columns(check.etalon_frame)
    res_cols = [c for c in res.columns if not is_service(c)]
    key_names = res_cols[: len(keys)]
    values = []
    for m in cmp.mismatches:
        key = [_json_value(res[k].iloc[m["result_row"]]) for k in key_names]
        values.append(
            {
                "key": key,
                "column": res_cols[m["col_no"]],
                "value": _json_value(m["expected"]),
                "note": _("в источниках получается {x}", x=cell_text(m["got"])),
            }
        )
    return Step(
        "set_values",
        "with_exceptions",
        [],
        {"keys": key_names, "values": values},
        _(
            "значения эталона, которые не воспроизводятся из источников ({n}); подтверждено пользователем",
            n=len(values),
        ),
    )


def _json_value(v: Any) -> Any:
    if isinstance(v, pd.Timestamp):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return float(v)
    return v


def add_exceptions(scenario: Scenario, step: Step) -> Scenario:
    """Вставить шаг исключений перед последним шагом (выбор столбцов) и поднять версию."""
    sc = copy.deepcopy(scenario)
    last = sc.steps[-1]
    prev_out = last.inputs[0] if last.inputs else sc.steps[-2].output
    step = copy.deepcopy(step)
    step.inputs = [prev_out]
    step.output = "with_exceptions"
    last.inputs = ["with_exceptions"] + last.inputs[1:]
    if last.op == "select_columns" and isinstance(last.params.get("columns"), dict):
        last.params["columns"][FLAG_MANUAL] = FLAG_MANUAL
    elif last.op == "select_columns":
        last.params["columns"] = list(last.params["columns"]) + [FLAG_MANUAL]
    # ключи — имена в таблице до выбора столбцов
    if last.op == "select_columns" and isinstance(last.params.get("columns"), dict):
        back = {v: k for k, v in last.params["columns"].items()}
        step.params["keys"] = [back.get(k, k) for k in step.params["keys"]]
        for v in step.params["values"]:
            v["column"] = back.get(v["column"], v["column"])
    sc.steps.insert(len(sc.steps) - 1, step)
    sc.version += 1
    return sc
