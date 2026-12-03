"""Разметка листа: где шапка, где подписи, где данные, где блоки и сноски.

Логика (по шагам):
1. Столбцы-показатели — те, где среди заполненных ячеек больше половины чисел.
   Столбцы из одних «годов» (целые 1900–2100) и дат считаются подписями.
2. Строки данных — строки, где в столбцах-показателях есть число или знак
   «нет наблюдения» («-»).
3. Шапка — идущие подряд строки над первой строкой данных, в которых в
   столбцах-показателях есть текст или даты. Всё, что выше, — служебные
   строки (название таблицы, единицы измерения).
4. Блоки — строки между шапкой и концом данных, где есть только подписи,
   а столбцы-показатели пусты («Товар первой группы марки А-1»).
5. Сноски — заполненные строки после последней строки данных.
6. Пропуски в столбцах-подписях внутри блока заполняются значением сверху
   (так обычно выглядят иерархические подписи: год указан один раз).

Если чисел на листе нет вовсе, лист считается текстовой таблицей
(справочником): шапка — первая «широкая» строка, данные — всё ниже.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from ..config import DEFAULTS as TH
from ..i18n import _
from ..model import DATE, EMPTY, NUMBER, TEXT, RawCell, Region, SheetGrid
from ..periods import find_period
from ..text import normalize

HEADER_KEY_WORDS = ("код", "code", "id", "№", "год", "year", "дата", "date", "период", "period", "month", "месяц")


def _is_year(c: RawCell) -> bool:
    return c.kind == NUMBER and float(c.value).is_integer() and 1900 <= c.value <= 2100


def _has_not_observed(c: RawCell) -> bool:
    return c.kind == EMPTY and c.note == "нет наблюдения"


def col_letter(c: int) -> str:
    s = ""
    c += 1
    while c:
        c, rem = divmod(c - 1, 26)
        s = chr(65 + rem) + s
    return s


def cell_text(c: RawCell) -> str:
    """Текст ячейки для подписи или шапки."""
    if c.kind == EMPTY:
        return ""
    if c.kind == DATE and isinstance(c.value, datetime):
        return c.value.strftime("%Y-%m-%d") if c.text is None else str(c.text).strip()
    if c.kind == NUMBER:
        v = c.value
        return str(int(v)) if float(v).is_integer() else repr(v)
    return str(c.text if c.text is not None and c.kind != TEXT else c.value).strip()


def detect_regions(
    g: SheetGrid, header_text_share: float = TH.header_text_share, value_share: float = TH.value_col_numeric_share
) -> list[Region]:
    """Найти области данных на листе. Пока поддерживается одна область на лист."""
    reg = Region(file=g.file, sheet=g.sheet)
    reg.period, _gran = find_period(g.sheet)

    if g.nrows == 0 or g.ncols == 0:
        reg.warnings.append(_("пустой лист"))
        return [reg]

    n, m = g.nrows, g.ncols

    # --- 1. Предварительные столбцы-показатели по всему листу -------------
    value_cols = _value_columns(g, range(n), value_share)

    if not value_cols:
        _text_table(g, reg, header_text_share)
        return [reg]

    # --- 2. Строки данных ----------------------------------------------------
    def is_data_row(r: int, cols: list[int]) -> bool:
        return any(g.cell(r, c).kind == NUMBER or _has_not_observed(g.cell(r, c)) for c in cols)

    data_rows = [r for r in range(n) if is_data_row(r, value_cols)]
    if not data_rows:
        _text_table(g, reg, header_text_share)
        return [reg]

    # Первая «строка данных» из одних лет — на самом деле шапка с годами.
    while len(data_rows) > 1:
        r0 = data_rows[0]
        nums = [g.cell(r0, c) for c in value_cols if g.cell(r0, c).kind == NUMBER]
        if nums and all(_is_year(c) for c in nums) and len(nums) >= 2:
            data_rows.pop(0)
        else:
            break

    first, last = data_rows[0], data_rows[-1]

    # --- 3. Уточнение столбцов по телу таблицы ------------------------------
    body = range(first, last + 1)
    value_cols = _value_columns(g, body, value_share)
    data_rows = [r for r in body if is_data_row(r, value_cols)]
    first, last = data_rows[0], data_rows[-1]
    used_cols = [c for c in range(m) if any(not g.cell(r, c).is_empty for r in data_rows)]
    label_cols = [c for c in used_cols if c not in value_cols]

    # --- 4. Шапка и служебные строки ------------------------------------------
    r = first - 1
    # пропускаем пустые строки и строки-блоки (подписи без значений)
    while r >= 0 and not _has_content_in(g, r, value_cols):
        r -= 1
    header_rows = []
    while r >= 0 and _is_header_row(g, r, value_cols):
        header_rows.append(r)
        r -= 1
    header_rows.sort()

    # Целочисленный столбец с «код / № / год» в шапке — это подпись, а не показатель.
    for c in list(value_cols):
        head = normalize(" ".join(cell_text(g.cell(hr, c)) for hr in header_rows))
        nums = [g.cell(rr, c) for rr in data_rows if g.cell(rr, c).kind == NUMBER]
        if (
            nums
            and all(float(x.value).is_integer() for x in nums)
            and any(w in head.split() or head.startswith(w) for w in HEADER_KEY_WORDS)
        ):
            value_cols.remove(c)
            label_cols.append(c)
    data_rows = [rr for rr in data_rows if is_data_row(rr, value_cols)]
    if not data_rows:
        _text_table(g, reg, header_text_share)
        return [reg]
    first, last = data_rows[0], data_rows[-1]
    top = min(header_rows) if header_rows else first
    title_rows = [rr for rr in range(0, top) if _row_has_content(g, rr)]

    # --- 5. Блоки -----------------------------------------------------------------
    start = (max(header_rows) + 1) if header_rows else 0
    block_rows: dict[int, str] = {}
    block_of_row: dict[int, str] = {}
    current = ""
    data_set = set(data_rows)
    for rr in range(start, last + 1):
        if rr in data_set:
            if current:
                block_of_row[rr] = current
            continue
        if _row_has_content(g, rr) and not _has_content_in(g, rr, value_cols):
            current = _row_label(g, rr, label_cols or list(range(m)))
            block_rows[rr] = current

    # --- 6. Сноски -------------------------------------------------------------
    note_rows = [rr for rr in range(last + 1, n) if _row_has_content(g, rr)]

    # --- 7. Шапки столбцов ---------------------------------------------------------
    col_headers: dict[int, list[str]] = {}
    for c in label_cols + value_cols:
        levels: list[str] = []
        for hr in header_rows:
            t = cell_text(g.cell(hr, c))
            if t and t not in levels:
                levels.append(t)
        col_headers[c] = levels

    # --- 8. Заполнение пропусков в подписях сверху вниз -------------------------
    filled = _ffill_labels(g, data_rows, label_cols, block_of_row)
    if filled:
        reg.warnings.append(_("заполнено сверху пустых подписей: {filled}", filled=filled))

    reg.header_rows = header_rows
    reg.title_rows = title_rows
    reg.label_cols = sorted(label_cols)
    reg.value_cols = sorted(value_cols)
    reg.data_rows = data_rows
    reg.block_rows = block_rows
    reg.block_of_row = block_of_row
    reg.note_rows = note_rows
    reg.col_headers = col_headers

    if reg.period.is_empty:
        for rr in title_rows:
            p, _gran = find_period(" ".join(cell_text(c) for c in g.cells[rr]))
            if not p.is_empty:
                reg.period = p
                break
    return [reg]


# ---------------------------------------------------------------------------


def _value_columns(g: SheetGrid, rows, value_share: float) -> list[int]:
    out = []
    rows = list(rows)
    for c in range(g.ncols):
        cells = [g.cell(r, c) for r in rows]
        filled = [x for x in cells if not x.is_empty]
        nums = [x for x in filled if x.kind == NUMBER]
        if len(nums) < 1 or not filled:
            continue
        if len(nums) / len(filled) < value_share:
            continue
        # столбец из одних «годов» — это подпись (измерение), а не показатель
        if all(_is_year(x) for x in nums):
            continue
        out.append(c)
    return out


def _is_header_row(g: SheetGrid, r: int, value_cols: list[int]) -> bool:
    """В столбцах-показателях есть текст, даты или годы, и нет обычных чисел."""
    cells = [g.cell(r, c) for c in value_cols]
    filled = [x for x in cells if not x.is_empty]
    if not filled:
        return False
    return all(x.kind != NUMBER or _is_year(x) for x in filled)


def _has_content_in(g: SheetGrid, r: int, cols: list[int]) -> bool:
    return any(not g.cell(r, c).is_empty for c in cols)


def _row_has_content(g: SheetGrid, r: int) -> bool:
    return any(not c.is_empty for c in g.cells[r])


def _row_label(g: SheetGrid, r: int, cols: list[int]) -> str:
    parts: list[str] = []
    for c in cols:
        t = cell_text(g.cell(r, c))
        if t and normalize(t) not in {normalize(p) for p in parts}:
            parts.append(t)
    return " | ".join(parts)


def _ffill_labels(g: SheetGrid, data_rows: list[int], label_cols: list[int], block_of_row: dict[int, str]) -> int:
    filled = 0
    for c in label_cols:
        col = [g.cell(r, c) for r in data_rows]
        n_empty = sum(1 for x in col if x.is_empty)
        if n_empty == 0 or n_empty == len(col) or col[0].is_empty:
            continue
        prev: RawCell | None = None
        prev_block = None
        for r in data_rows:
            x = g.cell(r, c)
            blk = block_of_row.get(r, "")
            if blk != prev_block:
                prev = None
                prev_block = blk
            if x.is_empty and prev is not None and x.note != "нет наблюдения":
                g.cells[r][c] = replace(prev, merged=True, note="заполнено сверху")
                filled += 1
            elif not x.is_empty:
                prev = x
    return filled


def _text_table(g: SheetGrid, reg: Region, header_text_share: float) -> None:
    """Лист без чисел: справочник или текст. Шапка — первая широкая строка."""
    # ширина строки без скопированных из объединений ячеек
    widths = [sum(1 for c in row if not c.is_empty and not c.merged) for row in g.cells]
    maxw = max(widths) if widths else 0
    if maxw == 0:
        reg.warnings.append(_("пустой лист"))
        return
    hdr = next(i for i, w in enumerate(widths) if w >= max(2, maxw * header_text_share) or w == maxw)
    # шапка продолжается вниз, пока её ячейки объединены по вертикали
    last_hdr = hdr
    for r0, r1, _c0, _c1 in g.merged_ranges:
        if r0 == hdr and r1 > hdr:
            last_hdr = max(last_hdr, r1)
    reg.header_rows = list(range(hdr, last_hdr + 1))
    reg.title_rows = [r for r in range(hdr) if widths[r] or _row_has_content(g, r)]
    reg.data_rows = [r for r in range(last_hdr + 1, g.nrows) if _row_has_content(g, r)]
    reg.label_cols = [
        c for c in range(g.ncols) if any(not g.cell(r, c).is_empty for r in reg.header_rows + reg.data_rows)
    ]
    reg.col_headers = {}
    for c in reg.label_cols:
        levels: list[str] = []
        for hr in reg.header_rows:
            t = cell_text(g.cell(hr, c))
            if t and t not in levels:
                levels.append(t)
        reg.col_headers[c] = levels
    reg.warnings.append(_("на листе нет чисел: прочитан как текстовая таблица"))


# ---------------------------------------------------------------------------
# Несколько таблиц на одном листе
# ---------------------------------------------------------------------------


def _runs(flags: list[bool], min_gap: int) -> list[tuple[int, int]]:
    """Отрезки, где flags=True, разделённые не меньше чем min_gap значениями False."""
    out, start, last, gap = [], None, None, 0
    for i, f in enumerate(flags):
        if f:
            if start is None:
                start = i
            elif gap >= min_gap:
                out.append((start, last))
                start = i
            last, gap = i, 0
        elif start is not None:
            gap += 1
    if start is not None:
        out.append((start, last))
    return out


def _has_table(g: SheetGrid, r0: int, r1: int, c0: int, c1: int) -> bool:
    """В прямоугольнике есть числа и текст над ними (шапка)."""
    first_num = None
    for r in range(r0, r1 + 1):
        if any(g.cell(r, c).kind == NUMBER and not _is_year(g.cell(r, c)) for c in range(c0, c1 + 1)):
            first_num = r
            break
    if first_num is None:
        return False
    return any(g.cell(r, c).kind == TEXT for r in range(r0, first_num) for c in range(c0, c1 + 1))


def split_tables(g: SheetGrid) -> list[tuple[int, int, int, int]]:
    """Прямоугольники (r0, r1, c0, c1) с отдельными таблицами листа.

    Делит лист по пустым столбцам (таблицы рядом) и по двум и более пустым
    строкам (таблицы одна под другой). Делит, только если таблиц получилось
    больше одной; части без чисел (названия, сноски) присоединяются к соседней
    таблице. Иначе — весь лист одним прямоугольником.
    """
    n, m = g.nrows, g.ncols
    whole = [(0, n - 1, 0, m - 1)] if n and m else []
    if n == 0 or m == 0:
        return whole
    col_used = [any(not g.cell(r, c).is_empty and not g.cell(r, c).merged for r in range(n)) for c in range(m)]
    col_segs = _runs(col_used, 1)
    rects = []
    for c0, c1 in col_segs:
        row_used = [any(not g.cell(r, c).is_empty for c in range(c0, c1 + 1)) for r in range(n)]
        segs = _runs(row_used, 2)
        numeric = [
            s
            for s in segs
            if any(
                g.cell(r, c).kind == NUMBER and not _is_year(g.cell(r, c))
                for r in range(s[0], s[1] + 1)
                for c in range(c0, c1 + 1)
            )
        ]
        if len(numeric) < 2:
            if segs:
                rects.append((segs[0][0], segs[-1][1], c0, c1))
            continue
        # части без чисел — к следующей таблице (название), хвост — к последней (сноски)
        groups: list[list[tuple[int, int]]] = []
        pending: list[tuple[int, int]] = []
        for s in segs:
            pending.append(s)
            if s in numeric:
                groups.append(pending)
                pending = []
        if pending and groups:
            groups[-1] += pending
        for grp in groups:
            rects.append((grp[0][0], grp[-1][1], c0, c1))
    real = [r for r in rects if _has_table(g, *r)]
    if len(real) < 2:
        return whole
    return real


def sub_grid(g: SheetGrid, rect: tuple[int, int, int, int]) -> SheetGrid:
    r0, r1, c0, c1 = rect
    cells = [row[c0 : c1 + 1] for row in g.cells[r0 : r1 + 1]]
    formulas = {(r - r0, c - c0): f for (r, c), f in g.formulas.items() if r0 <= r <= r1 and c0 <= c <= c1}
    merged = [
        (a - r0, b - r0, x - c0, y - c0)
        for a, b, x, y in g.merged_ranges
        if a >= r0 and b <= r1 and x >= c0 and y <= c1
    ]
    return SheetGrid(g.file, g.sheet, cells, formulas=formulas, merged_ranges=merged)


def shift_region(reg: Region, dr: int, dc: int) -> Region:
    reg.header_rows = [r + dr for r in reg.header_rows]
    reg.title_rows = [r + dr for r in reg.title_rows]
    reg.label_cols = [c + dc for c in reg.label_cols]
    reg.value_cols = [c + dc for c in reg.value_cols]
    reg.data_rows = [r + dr for r in reg.data_rows]
    reg.block_rows = {r + dr: v for r, v in reg.block_rows.items()}
    reg.block_of_row = {r + dr: v for r, v in reg.block_of_row.items()}
    reg.note_rows = [r + dr for r in reg.note_rows]
    reg.col_headers = {c + dc: v for c, v in reg.col_headers.items()}
    return reg
