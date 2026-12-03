"""Достройка сценария: итоговые строки и столбцы по формулам эталона.

Цепочку ищут по «урезанному» эталону (без вычисляемых столбцов и итогов).
Здесь перед последним шагом (выбор столбцов) добавляются:
1. итоговые строки / подытоги (add_totals) — пересчитываются, а не копируются;
2. столбцы по формулам эталона (formula_column) — в том числе для итоговых строк;
и порядок столбцов приводится к эталону.
"""

from __future__ import annotations

import copy

from ..i18n import _
from ..model import Scenario, Step
from ..names import FLAG_TOTAL, is_service

TOTAL_FLAG = FLAG_TOTAL


def finalize(sc: Scenario, report) -> Scenario:
    derived = getattr(report, "derived", {}) or {}
    totals = getattr(report, "totals", None)
    if not derived and totals is None:
        return sc
    sc = copy.deepcopy(sc)
    sel = sc.steps[-1]
    if sel.op != "select_columns":
        return sc
    cols = sel.params["columns"]
    if not isinstance(cols, dict):
        cols = {c: c for c in cols}
    full = report.etalon
    # имена в результате ↔ имена в эталоне: подписи — по порядку, показатели — по имени
    dsts = [v for v in cols.values() if not is_service(v)]
    dim_res = dict(zip(full.dims, dsts[: len(full.dims)]))
    back = {v: k for k, v in cols.items()}  # имя после выбора → имя до выбора

    def pre(name: str) -> str:
        res_name = dim_res.get(name, name)
        return back.get(res_name, res_name)

    cur = sel.inputs[0]
    new_steps: list[Step] = []
    if totals is not None and totals.funcs:
        p = {
            "label_col": pre(totals.label_col),
            "label": totals.label,
            "funcs": {pre(c): f for c, f in totals.funcs.items() if c not in derived},
        }
        if totals.by:
            p["by"] = pre(totals.by)
        if totals.position != "bottom":
            p["position"] = totals.position
        new_steps.append(
            Step(
                "add_totals",
                "with_totals",
                [cur],
                p,
                _("в эталоне есть ") + totals.describe() + _(" — они пересчитываются из строк"),
            )
        )
        cur = "with_totals"
    done: set[str] = set()
    pending = [c for c in full.measures if c in derived]
    for _round in range(len(pending) + 1):
        for c in list(pending):
            deps = __import__("re").findall(r"\{([^{}]+)\}", derived[c])
            if any(d in pending and d not in done for d in deps):
                continue
            expr = derived[c]
            for d in sorted(set(deps), key=len, reverse=True):
                expr = expr.replace("{" + d + "}", "{" + (pre(d) if d not in derived else d) + "}")
            out = f"f_{len(new_steps) + 1}"
            new_steps.append(
                Step(
                    "formula_column",
                    out,
                    [cur],
                    {"out": c, "expr": expr},
                    _("в эталоне этот столбец считается формулой из других столбцов той же строки"),
                )
            )
            cur = out
            pending.remove(c)
            done.add(c)
    if not new_steps:
        return sc
    sel.inputs = [cur] + sel.inputs[1:]
    # порядок столбцов: подписи, затем показатели — как в эталоне
    order = [dim_res.get(d, d) for d in full.dims] + list(full.measures)
    mapping = {}
    for name in order:
        if name in derived:
            mapping[name] = name
        elif name in back:
            mapping[back[name]] = name
    for k, v in cols.items():
        if is_service(v):
            mapping[k] = v
    if totals is not None:
        mapping[TOTAL_FLAG] = TOTAL_FLAG
    sel.params["columns"] = mapping
    sc.steps = sc.steps[:-1] + new_steps + [sel]
    return sc
