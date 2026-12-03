"""Путь значения для человека: откуда → что сделано → куда.

Для каждой гипотезы о столбце эталона строится короткая схема:

    [сырой файл › лист › ячейки]  →  операции  →  [эталон › лист › ячейки]

Ячейки сжимаются в диапазоны («B282:B302»); если значения взяты с многих
листов, показывается число листов, первый и последний и пример ячейки.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from ..i18n import _, translate
from ..reader.layout import col_letter
from ..reader.tables import ROW_COL, column_name


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _ranges(rows: list[int]) -> str:
    """Номера строк (с нуля) → непрерывные отрезки: [281, 282, 283, 290] → [(281, 283), (290, 290)]."""
    rows = sorted(set(rows))
    out, start, prev = [], None, None
    for r in rows:
        if start is None:
            start = prev = r
        elif r == prev + 1:
            prev = r
        else:
            out.append((start, prev))
            start = prev = r
    if start is not None:
        out.append((start, prev))
    return out


def _col_cells(letter: str, rows: list[int], limit: int = 3) -> str:
    parts = [f"{letter}{a + 1}" if a == b else f"{letter}{a + 1}:{letter}{b + 1}" for a, b in _ranges(rows)]
    if len(parts) > limit:
        return ", ".join(parts[:limit]) + f" … (+{len(parts) - limit})"
    return ", ".join(parts)


def endpoint(cells: pd.DataFrame) -> list[dict]:
    """Ячейки (столбцы file, sheet, r, c) → список «файл › лист › ячейки»."""
    out = []
    if cells is None or cells.empty:
        return out
    for file, f in cells.groupby("file", sort=False):
        sheets = list(dict.fromkeys(f.sheet))
        if len(sheets) == 1:
            parts = [_col_cells(col_letter(int(c)), g.r.astype(int).tolist()) for c, g in f.groupby("c", sort=True)]
            more = _(" … (+{x} столб.)", x=len(parts) - 3) if len(parts) > 3 else ""
            out.append({"file": file, "sheet": sheets[0], "cells": ", ".join(parts[:3]) + more})
        else:
            n = len(sheets)
            sigs = {
                sh: tuple(
                    _col_cells(col_letter(int(c)), g.r.astype(int).tolist()) for c, g in fs.groupby("c", sort=True)
                )
                for sh, fs in f.groupby("sheet", sort=False)
            }
            first = sigs[sheets[0]]
            if len(set(sigs.values())) == 1:
                cells = ", ".join(first[:3]) + _(" на каждом листе")
            else:
                cells = _("на каждом листе своё место, напр. {x} на «{x2}»", x=", ".join(first[:2]), x2=sheets[0])
            out.append(
                {
                    "file": file,
                    "sheet": f"{n} {_plural(n, _('лист'), _('листа'), _('листов'))}: «{sheets[0]}» … «{sheets[-1]}»",
                    "cells": cells,
                }
            )
    return out


def _pick(hits: pd.DataFrame) -> pd.DataFrame:
    """По одной ячейке на строку эталона: из самого «плотного» места (файл, лист, столбец)."""
    if hits.empty:
        return hits
    cnt = hits.groupby(["file", "sheet", "c"]).trow.transform("nunique")
    by_fc = hits.groupby(["file", "c"]).trow.transform("nunique")  # один столбец на многих листах
    h = hits.assign(_k1=-by_fc, _k2=-cnt).sort_values(["_k1", "_k2", "sheet", "r"], kind="stable")
    return h.drop_duplicates("trow").drop(columns=["_k1", "_k2"])


class FlowBuilder:
    def __init__(self, report):
        self.rep = report
        full = report.etalon
        self.full = full
        self.tname = Path(full.file).name
        self.tsheet = full.sheet
        reg = full.region
        self.letters = {column_name(reg, c): col_letter(c) for c in sorted(set(reg.label_cols) | set(reg.value_cols))}

    def target(self, col: str, trows: list[int] | None = None) -> dict:
        """Ячейки эталона: столбец `col`, строки `trows` (номера строк урезанного эталона) или все со значениями."""
        letter = self.letters.get(col, "?")
        if trows is None:
            fr = self.full.frame
            rows = [int(r) - 1 for r, v in zip(fr[ROW_COL], fr[col]) if pd.notna(v)] if col in fr else []
        else:
            rr = self.rep.target.frame[ROW_COL].to_numpy()
            rows = [int(rr[i]) - 1 for i in trows if i < len(rr)]
        return {"file": self.tname, "sheet": self.tsheet, "cells": _col_cells(letter, rows) if rows else letter}

    def _period_filter(self, trows: list[int], length: int = 10) -> list[str]:
        per = sorted(
            p[:length] for p in (self.rep.target.periods[i] for i in trows if i < len(self.rep.target.periods)) if p
        )
        return [_("отбор периодов эталона: {x} … {x2}", x=per[0], x2=per[-1])] if per else []

    def for_values(self, col: str, vm) -> dict:
        h = _pick(vm.hits)
        trows = h.trow.astype(int).tolist()
        ops = self._period_filter(trows, 7 if vm.method == "spread" else 10)
        if vm.method == "exact":
            ops.append(_("копирование значений"))
        elif vm.method == "round":
            ops.append(_("округление до {digits} знаков", digits=vm.params["digits"]))
        elif vm.method == "scale":
            ops.append(_("пересчёт масштаба: {label}", label=translate(vm.params["label"])))
        elif vm.method == "spread":
            ops.append(_("значение месяца копируется в каждый его день"))
        return {"src": endpoint(h), "ops": ops, "dst": self.target(col, sorted(trows))}

    def for_aggregate(self, col: str, am) -> dict:
        ops = [am.describe()]
        gran = {"month": "месяц", "year": "год"}.get(self.rep.target.granularity, "период")
        ops.insert(0, _("сгруппировать по периоду ({gran})", gran=gran))
        return {"src": endpoint(am.series.cells), "ops": ops, "dst": self.target(col)}

    def _etalon_cols(self, cols: list[str]) -> list[dict]:
        out = []
        for c in cols:
            ep = self.target(c)
            ep["cells"] = f"«{c}» ({ep['cells']})"
            out.append(ep)
        return out

    def for_calc(self, col: str, h) -> dict:
        p = h.params
        deps = [p[k] for k in ("left", "right", "column") if k in p]
        return {
            "src": self._etalon_cols(deps),
            "ops": [_("вычисление: {source}", source=h.source)],
            "dst": self.target(col),
        }

    def for_formula(self, col: str, h, fi) -> dict:
        deps = list(getattr(fi, "deps", []) or (h.params.get("deps") or []))
        ops = [_("формула Excel: {sample}", sample=fi.sample) if fi and fi.sample else _("формула Excel")]
        src = (
            self._etalon_cols(deps)
            if deps
            else [{"file": self.tname, "sheet": self.tsheet, "cells": _("ячейки формулы")}]
        )
        return {"src": src, "ops": ops, "dst": self.target(col)}

    def for_name(self, col: str, h) -> dict:
        idx = self.rep.index.frame
        full = h.params.get("full") or h.params.get("text", "")
        where = {"столбец": "col_label", "строка": "row_label", "блок": "block"}.get(h.params.get("where"), "col_label")
        cells = idx[(idx.role == "value") & (idx[where] == full)]
        if cells.empty:
            cells = idx[(idx.role == "value") & idx[where].str.contains(str(h.params.get("text", "")), regex=False)]
        ops = (
            [_("только похожее название — по значениям не проверено")]
            if h.needs_confirmation
            else [_("название совпадает с источником, найденным по значениям")]
        )
        return {"src": endpoint(cells.head(5000)), "ops": ops, "dst": self.target(col)}


def attach_flows(report) -> None:
    """Добавить каждой гипотезе отчёта схему h.flow (ошибки построения схемы не мешают сопоставлению)."""
    fb = FlowBuilder(report)
    for col, cr in report.columns.items():
        vms = {(vm.method, tuple(sorted((k, str(v)) for k, v in vm.params.items()))): vm for vm in cr.values}
        for h in cr.hypotheses:
            try:
                if h.method in ("exact", "round", "scale", "spread"):
                    key = (
                        h.method,
                        tuple(sorted((k, str(v)) for k, v in h.params.items() if k in ("digits", "factor", "label"))),
                    )
                    vm = vms.get(key) or next((v for v in cr.values if v.method == h.method), None)
                    h.flow = fb.for_values(col, vm) if vm is not None else None
                elif h.method == "aggregate":
                    am = next(
                        (
                            a
                            for a in cr.aggregates
                            if (a.series.key, a.func, a.fill)
                            == (h.params.get("series"), h.params.get("func"), h.params.get("fill"))
                        ),
                        None,
                    )
                    h.flow = fb.for_aggregate(col, am) if am is not None else None
                elif h.method == "calc":
                    h.flow = fb.for_calc(col, h)
                elif h.method == "formula":
                    h.flow = fb.for_formula(col, h, cr.formula)
                elif h.method == "name":
                    h.flow = fb.for_name(col, h)
            except Exception:  # noqa: BLE001 — схема только для показа
                h.flow = None
