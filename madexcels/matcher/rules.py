"""Обобщение найденных ячеек в правило.

Если каждое значение эталона нашлось в ячейке, у которой одинаковые
подписи (блок, строка) и период в шапке столбца совпадает с периодом листа,
то правило «на каждом листе взять строку X в блоке Y из столбца за месяц
листа» описывает весь столбец и будет работать на новых листах.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from ..i18n import _
from ..ops.runtime import find_period_parts
from ..text import normalize
from .values import ValueMatch


@dataclass
class LabeledRule:
    """Правило для операции extract_labeled."""

    files: list[str]  # имена файлов (как в индексе)
    blocks: dict[str, str]  # {столбец эталона: подстрока заголовка блока}
    block_texts: dict[str, str]  # {столбец эталона: полный заголовок блока}
    row_contains: str
    row_text: str
    header_granularity: str
    explanation: str
    alternatives: list[str] = field(default_factory=list)


def _sheet_period_key(sheet: str, gran: str) -> str:
    y, m, d, _q = find_period_parts(sheet)
    if y is None:
        return ""
    if gran == "year" or m is None:
        return f"{y:04d}"
    if gran == "month" or d is None:
        return f"{y:04d}-{m:02d}"
    return f"{y:04d}-{m:02d}-{d:02d}"


def _with_relation(h: pd.DataFrame) -> pd.DataFrame:
    h = h.copy()
    sp = [_sheet_period_key(s, g) for s, g in zip(h.sheet, h.granularity)]
    h["sheet_period"] = sp
    h["relation"] = ["sheet" if p and p == s else ("other" if s else "no_sheet_period") for p, s in zip(h.period, sp)]
    return h


def choose_substring(text: str, universe: list[str], prefer: list[str] | None = None) -> str:
    """Самая короткая понятная подстрока `text`, которая встречается только в нём среди `universe`.

    Сначала пробуются варианты из `prefer` (например, название столбца эталона «А-1»),
    затем части заголовка через « | » от длинных к коротким.
    """
    parts = [p.strip() for p in text.split(" | ") if p.strip()]
    cands = [p for p in (prefer or []) if p and normalize(p) in normalize(text)]
    cands += sorted(parts, key=len, reverse=True)
    uni = [normalize(u) for u in dict.fromkeys(universe)]
    for c in cands:
        if sum(normalize(c) in u for u in uni) == 1:
            return c
    return parts[0] if parts else text


def labeled_rule(matches: dict[str, ValueMatch], index_frame: pd.DataFrame) -> tuple[LabeledRule | None, str]:
    """Попробовать описать столбцы одним правилом extract_labeled. Возвращает (правило, причина отказа)."""
    chosen: dict[str, pd.DataFrame] = {}
    alternatives: list[str] = []
    for col, vm in matches.items():
        if vm.method not in ("exact",):
            return None, _("«{col}»: значения найдены не напрямую ({method})", col=col, method=vm.method)
        h = _with_relation(vm.hits)
        ok = h[(h.period_source == "шапка столбца") & (h.relation == "sheet")]
        covered = ok.trow.nunique()
        if covered < vm.total:
            return None, (
                _(
                    "«{col}»: только {covered} из {total} значений лежат в столбце, где период шапки совпадает с периодом листа",
                    col=col,
                    covered=covered,
                    total=vm.total,
                )
            )
        other = h[h.relation == "other"].trow.nunique()
        if other:
            alternatives.append(
                _(
                    "«{col}»: часть значений ({other}) есть и на соседних листах (например, в столбце за прошлый месяц) — выбран столбец за месяц самого листа",
                    col=col,
                    other=other,
                )
            )
        chosen[col] = ok.sort_values(["trow", "sheet"]).drop_duplicates("trow")

    if not chosen:
        return None, _("нет столбцов")
    allh = pd.concat(chosen.values(), ignore_index=True)
    rows = allh.row_label.unique().tolist()
    if len(rows) != 1:
        return None, _("значения взяты из разных строк ({n}): одно правило не подходит", n=len(rows))
    grans = allh.granularity.unique().tolist()
    if len(grans) != 1:
        return None, _("у столбцов-источников разная подробность периода")
    block_texts = {}
    for col, h in chosen.items():
        b = h.block.unique().tolist()
        if len(b) != 1:
            return None, _("«{col}»: значения из разных блоков ({n})", col=col, n=len(b))
        block_texts[col] = b[0]
    files = list(dict.fromkeys(allh.file))

    f = index_frame[index_frame.file.isin(files)]
    all_blocks = [b for b in f.block.unique().tolist() if b]
    blocks = {col: choose_substring(txt, all_blocks, prefer=[col]) for col, txt in block_texts.items()}
    if len(set(map(normalize, blocks.values()))) != len(blocks):
        return None, _("разным столбцам эталона соответствует один и тот же блок")
    row_universe = f[f.block.isin(block_texts.values())].row_label.unique().tolist()
    row_contains = choose_substring(rows[0], row_universe)

    sheets = allh.sheet.nunique()
    expl = _(
        "найдены все значения ({n}) на листах ({sheets}): строка «{row_contains}», столбец, где в шапке {x} самого листа; ",
        n=len(allh),
        sheets=sheets,
        row_contains=row_contains,
        x=_("месяц") if grans[0] == "month" else grans[0],
    ) + "; ".join(_("«{c}» — блок «{b}»", c=c, b=b) for c, b in blocks.items())
    return LabeledRule(files, blocks, block_texts, row_contains, rows[0], grans[0], expl, alternatives), ""
