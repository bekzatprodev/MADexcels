"""Отчёт о проверке: Excel (для человека) и JSON (для программы) в папке logs/.

Excel:
- «Сводка» — итог и пометки по каждому примеру;
- «Сравнение N» — результат примера N: зелёный — точно, жёлтый — в допуске,
  красный — расхождение (в примечании ячейки — значение эталона);
- «Расхождения» — все расхождения и значения в допуске списком;
- «Пометки» — метки качества.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from ..i18n import _
from ..names import cell_text, is_service
from ..quality import KIND_TEXT
from . import EXACT, MISMATCH, TOLERANCE, VerifyReport

FILL = {
    EXACT: PatternFill("solid", fgColor="E2F0D9"),
    TOLERANCE: PatternFill("solid", fgColor="FFF2CC"),
    MISMATCH: PatternFill("solid", fgColor="F8CBAD"),
}
BOLD = Font(bold=True)


def _xl(v):
    if isinstance(v, pd.Timestamp):
        return v.to_pydatetime()
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return None if np.isnan(v) else float(v)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if isinstance(v, float) and np.isnan(v):
        return None
    return v


def save_report(rep: VerifyReport, logs_dir: str | Path, stamp: str | None = None) -> tuple[Path, Path]:
    logs = Path(logs_dir)
    logs.mkdir(parents=True, exist_ok=True)
    stamp = stamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    base = logs / f"проверка_{rep.scenario.name}_v{rep.scenario.version}_{stamp}"
    xlsx, js = base.with_suffix(".xlsx"), base.with_suffix(".json")

    wb = Workbook()
    ws = wb.active
    ws.title = _("Сводка")
    for line in rep.text().splitlines():
        ws.append([line])
    ws.column_dimensions["A"].width = 140
    ws["A1"].font = BOLD

    diffs = []
    flags = []
    for c in rep.checks:
        for f in c.flags:
            flags.append([c.example_no + 1, KIND_TEXT.get(f.kind, f.kind), f.where, f.message])
        if c.result is None or c.comparison is None:
            continue
        cmp = c.comparison
        sh = wb.create_sheet(_("Сравнение {x}", x=c.example_no + 1))
        res = c.result.reset_index(drop=True)
        cols = [col for col in res.columns if not is_service(col)]
        service = [col for col in res.columns if is_service(col) and res[col].dtype == bool]
        sh.append([str(col) for col in cols + service])
        for cell in sh[1]:
            cell.font = BOLD
        by_cell = {(m["result_row"], m["col_no"]): m for m in cmp.mismatches + cmp.tolerance}
        for i in range(len(res)):
            sh.append([_xl(res[col].iloc[i]) for col in cols + service])
            for j in range(len(cols)):
                st = cmp.cell_status.get((i, j))
                if st:
                    cell = sh.cell(i + 2, j + 1)
                    cell.fill = FILL[st]
                    m = by_cell.get((i, j))
                    if m is not None:
                        cell.comment = Comment(_("Эталон: {x}", x=cell_text(m["expected"])), "MADexcels")
        for j in range(len(cols) + len(service)):
            sh.column_dimensions[get_column_letter(j + 1)].width = 16
        for kind, items in ((MISMATCH, cmp.mismatches), (TOLERANCE, cmp.tolerance)):
            for m in items:
                diffs.append(
                    [
                        c.example_no + 1,
                        kind,
                        m["label"],
                        m["col"],
                        _xl(m["expected"]),
                        _xl(m["got"]),
                        _xl(m["diff"]) if isinstance(m["diff"], float) and np.isfinite(m["diff"]) else None,
                    ]
                )
        for r in cmp.missing_rows:
            diffs.append([c.example_no + 1, _("нет строки"), r, None, None, None, None])
        for r in cmp.extra_rows:
            diffs.append([c.example_no + 1, _("лишняя строка"), r, None, None, None, None])

    sh = wb.create_sheet(_("Расхождения"))
    sh.append([_("пример"), _("вид"), _("строка"), _("столбец"), _("эталон"), _("получено"), _("разница")])
    for row in diffs:
        sh.append(row)
    sh = wb.create_sheet(_("Пометки"))
    sh.append([_("пример"), _("вид"), _("где"), _("пояснение")])
    for row in flags:
        sh.append(row)
    for name in (_("Расхождения"), _("Пометки")):
        for cell in wb[name][1]:
            cell.font = BOLD
        for col in "ABCDEFG":
            wb[name].column_dimensions[col].width = 22
    wb.save(xlsx)

    data = {
        "scenario": rep.scenario.name,
        "version": rep.scenario.version,
        "ok": rep.ok,
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "examples": [
            {
                "no": c.example_no + 1,
                "etalon": c.etalon,
                "sheet": c.sheet,
                "ok": c.ok,
                "error": c.error,
                "summary": c.comparison.summary() if c.comparison else "",
                "exact": c.comparison.n_exact if c.comparison else 0,
                "tolerance": len(c.comparison.tolerance) if c.comparison else 0,
                "mismatches": len(c.comparison.mismatches) if c.comparison else 0,
                "missing_rows": c.comparison.missing_rows if c.comparison else [],
                "extra_rows": c.comparison.extra_rows if c.comparison else [],
                "warnings": c.comparison.warnings if c.comparison else [],
                "flags": [{"kind": f.kind, "where": f.where, "message": f.message} for f in c.flags],
            }
            for c in rep.checks
        ],
    }
    js.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return xlsx, js
