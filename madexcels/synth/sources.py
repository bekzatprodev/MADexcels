"""Шаги чтения для обычных таблиц-источников (стартовые таблицы перебора).

Для каждого сырого файла берутся листы, где модуль разметки нашёл одну строку
шапки и хотя бы один столбец-показатель. Из них читаются столбцы, которые есть
на всех таких листах (по нормализованному заголовку). Так, из файла курсов
по годам получится одна таблица «дата, показатель, ...», а не по таблице на лист.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..i18n import _
from ..model import DATE, NUMBER, Step
from ..names import SHEET_PATTERNS, is_service, param_name, sheet_pattern  # noqa: F401  (реэкспорт)
from ..ops import runtime as rt
from ..reader.layout import cell_text
from ..text import normalize


def _safe(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip()


@dataclass
class SourcePlan:
    file: str  # имя файла
    rel: str  # путь из задачи
    step: Step
    columns: list[str]  # имена столбцов в прочитанной таблице
    dates: list[str]
    sheets: list[str] = field(default_factory=list)


def plan_sources(
    parsed: dict, sources: dict[str, str], hints: list[str] | None = None
) -> tuple[list[SourcePlan], list[str]]:
    plans, notes = [], []
    for i, (fname, pf) in enumerate(parsed.items()):
        usable = []
        for ps in pf.sheets:
            if not ps.regions or not ps.tables:
                continue
            reg = ps.regions[0]
            if len(reg.header_rows) != 1 or not reg.value_cols:
                continue
            usable.append(ps)
        if not usable:
            mh, why = plan_multiheader(fname, pf, sources[fname], i + 1, hints)
            if mh:
                plans += mh
            else:
                notes.append(_("{fname}: нет листов-таблиц, пригодных для перебора ({why})", fname=fname, why=why))
            continue
        # заголовки, общие для всех листов, и номер строки шапки
        rows = {ps.regions[0].header_rows[0] for ps in usable}
        if len(rows) != 1:
            # оставим листы с самой частой строкой шапки
            from collections import Counter

            top = Counter(ps.regions[0].header_rows[0] for ps in usable).most_common(1)[0][0]
            usable = [ps for ps in usable if ps.regions[0].header_rows[0] == top]
        hdr_row = usable[0].regions[0].header_rows[0]
        common: dict[str, str] | None = None
        date_keys: set[str] = set()
        for ps in usable:
            reg = ps.regions[0]
            here = {}
            for c in reg.label_cols + reg.value_cols:
                t = cell_text(ps.grid.cell(hdr_row, c))
                if t:
                    here.setdefault(normalize(t), t)
                if c in reg.label_cols and any(ps.grid.cell(r, c).kind == DATE for r in reg.data_rows[:20]) and t:
                    date_keys.add(normalize(t))
            common = here if common is None else {k: v for k, v in common.items() if k in here}
        if not common:
            notes.append(_("{fname}: на листах нет общих столбцов", fname=fname))
            continue
        pattern, ok = sheet_pattern([ps.grid.sheet for ps in usable], [s.grid.sheet for s in pf.sheets])
        if not ok:
            notes.append(_("{fname}: листы-таблицы не описываются шаблоном названия — файл пропущен", fname=fname))
            continue
        cols = {orig: _safe(orig).rstrip("*").strip() or orig for k, orig in common.items()}
        dates = [cols[common[k]] for k in date_keys if k in common]
        out = f"src{i + 1}"
        params = {"file": {"$param": param_name(fname)}, "columns": cols, "header_row": hdr_row + 1}
        if pattern:
            params["sheet_pattern"] = pattern
        if dates:
            params["dates"] = dates
            params["dropna"] = dates[:1]
        why = _("файл {fname}: листов {n}, общие столбцы: {x}", fname=fname, n=len(usable), x=", ".join(cols.values()))
        plans.append(
            SourcePlan(
                fname,
                sources[fname],
                Step("load_sheets", out, [], params, why),
                list(cols.values()),
                dates,
                [ps.grid.sheet for ps in usable],
            )
        )
    return plans, notes


def _short_names(keys: list[str], hints: list[str]) -> dict[str, str]:
    """Короткие имена для многоуровневых заголовков: только уровни, похожие на слова эталона.

    «Жалпы … | Итого в нац. валюте | Total … | көлөм | объем | volume» при эталоне
    «Итого в нац. валюте | объем» → «Итого в нац. валюте | объем». Если имена
    повторяются или ничего не подошло — заголовок остаётся полным."""
    words = {normalize(w) for h in hints for w in str(h).split(" | ") if len(normalize(w)) > 2}
    if not words:
        return {}
    out = {}
    for k in keys:
        parts = [p.strip() for p in k.split(" | ") if p.strip()]
        keep = [
            p
            for p in parts
            if any(w == normalize(p) or w in normalize(p) or normalize(p) in w for w in words if len(normalize(p)) > 2)
        ]
        if keep:
            out[k] = " | ".join(keep)
    if len(set(out.values())) != len(out) or len(out) != len(keys):
        return {}
    return out


def _period_count(vals: list) -> int:
    return int(rt.periods_from_labels(vals).notna().sum())


def plan_multiheader(
    fname: str, pf, rel: str, start_no: int, hints: list[str] | None = None
) -> tuple[list[SourcePlan], str]:
    """Листы с многоуровневой шапкой и подписями периодов в строках.

    Например, «Январь'2002 / Февраль / …» в первом столбце и шапка в две строки
    («Активы | Валовые активы»). Заголовок столбца — уровни шапки
    через « | », столбец без заголовка — буквой («[A]»). Подписи периодов читаются
    как дата начала периода (год протягивается вниз). Листы с одинаковой шапкой
    читаются одной таблицей.
    """
    try:
        grids = rt.read_grids(pf.path)
    except Exception as e:  # noqa: BLE001
        return [], _("файл не читается: {e}", e=e)
    groups: dict[tuple, dict] = {}
    for ps in pf.sheets:
        if not ps.regions or not ps.tables:
            continue
        reg = ps.regions[0]
        grid = grids.get(ps.grid.sheet)
        if not reg.value_cols or not reg.header_rows or grid is None:
            continue
        hrows = [r + 1 for r in reg.header_rows]
        body = grid[max(hrows) :]

        def col_vals(c, body=body):
            return [row[c] if c < len(row) else None for row in body]

        def key_of(c, grid=grid, hrows=hrows):
            return rt.header_text(grid, hrows, c) or f"[{rt.col_letter(c)}]"

        # столбец периода — подписи строк, где больше всего распознанных периодов
        counts = {c: _period_count(col_vals(c)) for c in reg.label_cols}
        pcol = max(counts, key=lambda c: (counts[c], -c)) if counts else None
        n_rows = sum(1 for r in reg.data_rows if any(ps.grid.cell(r, c).kind == NUMBER for c in reg.value_cols))
        if pcol is None or counts[pcol] < max(2, 0.5 * n_rows):
            continue
        cols: dict[str, str] = {key_of(pcol): "период"}
        for c in reg.label_cols:
            if c == pcol or counts.get(c, 0):
                continue  # другие подписи периода (на других языках) не нужны
            k = key_of(c)
            cols.setdefault(k, _safe(k))
        vkeys = [key_of(c) for c in reg.value_cols]
        short = _short_names(vkeys, hints or [])
        for k in vkeys:
            if k not in cols:
                cols[k] = short.get(k) or _safe(k).rstrip("*").strip() or k
        sig = (tuple(hrows), tuple(cols))
        g = groups.setdefault(sig, {"cols": cols, "hrows": hrows, "sheets": []})
        g["sheets"].append(ps.grid.sheet)
    if not groups:
        return [], _("нет листов с подписями периодов в строках")
    plans = []
    all_sheets = [s.grid.sheet for s in pf.sheets]
    for i, g in enumerate(groups.values()):
        pattern, ok = sheet_pattern(g["sheets"], all_sheets)
        if not ok:
            pattern = "^(" + "|".join(re.escape(normalize(s)) for s in g["sheets"]) + ")$"
        out = f"src{start_no}" if len(groups) == 1 else f"src{start_no}_{i + 1}"
        params = {
            "file": {"$param": param_name(fname)},
            "columns": g["cols"],
            "header_row": g["hrows"] if len(g["hrows"]) > 1 else g["hrows"][0],
            "periods": ["период"],
            "dropna": ["период"],
        }
        if pattern:
            params["sheet_pattern"] = pattern
        why = _(
            "файл {fname}, листы {x}: шапка в {n} строк(и), периоды — в строках",
            fname=fname,
            x=", ".join("«" + s + "»" for s in g["sheets"]),
            n=len(g["hrows"]),
        )
        plans.append(
            SourcePlan(
                fname, rel, Step("load_sheets", out, [], params, why), list(g["cols"].values()), ["период"], g["sheets"]
            )
        )
    return plans, ""


def plan_labeled(report) -> tuple[list[Step], str] | None:
    """Стартовая таблица из общего правила сопоставления «на каждом листе строка X в блоке Y».

    Возвращает шаги чтения (extract_labeled по файлам и склейку, если файлов несколько)
    и имя итоговой таблицы — длинная таблица «лист, период, блок, значение» с пометками.
    """
    rule = report.labeled
    if rule is None:
        return None
    steps, outs = [], []
    for i, f in enumerate(rule.files):
        out = "labeled" if len(rule.files) == 1 else f"labeled{i + 1}"
        params = {
            "file": {"$param": param_name(f)},
            "blocks": rule.blocks,
            "row_contains": rule.row_contains,
            "header_period": "sheet",
            "header_granularity": rule.header_granularity,
        }
        steps.append(Step("extract_labeled", out, [], params, rule.explanation))
        outs.append(out)
    if len(outs) > 1:
        steps.append(
            Step(
                "concat_tables",
                "labeled",
                outs,
                {"dedupe_on": ["период", "блок"], "sort_by": ["период"]},
                _("значения из нескольких файлов; при повторе верим более позднему"),
            )
        )
    return steps, "labeled"
