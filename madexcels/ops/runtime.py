"""Автономные функции операций.

Этот модуль НЕ импортирует ничего из программы MADexcels: только стандартную
библиотеку, numpy, pandas, openpyxl и xlrd. Генератор кода копирует нужные
функции отсюда в сгенерированный скрипт, а программа выполняет сценарий
теми же самыми функциями. Поэтому результат программы и результат
скрипта совпадают по построению.

Правило для этого файла: каждая функция самостоятельна или зависит только
от функций, перечисленных в HELPER_DEPS. Константы и импорты — только
между метками «prelude».
"""

# --- prelude start ---
import re
from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from pathlib import Path

import numpy as np
import pandas as pd

MONTHS_RU = {
    1: ("январь", "января", "январе"),
    2: ("февраль", "февраля", "феврале"),
    3: ("март", "марта", "марте"),
    4: ("апрель", "апреля", "апреле"),
    5: ("май", "мая", "мае"),
    6: ("июнь", "июня", "июне"),
    7: ("июль", "июля", "июле"),
    8: ("август", "августа", "августе"),
    9: ("сентябрь", "сентября", "сентябре"),
    10: ("октябрь", "октября", "октябре"),
    11: ("ноябрь", "ноября", "ноябре"),
    12: ("декабрь", "декабря", "декабре"),
}
MONTHS_EN = {
    1: ("january", "jan"),
    2: ("february", "feb"),
    3: ("march", "mar"),
    4: ("april", "apr"),
    5: ("may",),
    6: ("june", "jun"),
    7: ("july", "jul"),
    8: ("august", "aug"),
    9: ("september", "sep", "sept"),
    10: ("october", "oct"),
    11: ("november", "nov"),
    12: ("december", "dec"),
}
MONTH_WORDS = {f: m for d in (MONTHS_RU, MONTHS_EN) for m, forms in d.items() for f in forms}
NOT_OBSERVED = {"-", "–", "—", "--", "- -", "...", "…", "x", "х", "н/д", "n/a", "na"}
QUARTER_WORDS = {}  # свои названия кварталов из «Знаний»: {"первый квартал": 1}
ROMAN_QUARTERS = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "і": 1, "іі": 2, "ііі": 3, "іv": 4}
# Служебные столбцы (имя начинается с «_»): пометки качества и происхождение строки.
# Единственное место, где заданы эти имена (программа берёт их отсюда же).
FLAG_INCOMPLETE = "_неполный_период"
FLAG_NOT_OBSERVED = "_нет_наблюдения"
FLAG_MANUAL = "_ручное_значение"
FLAG_TOTAL = "_итоговая_строка"
COL_SHEET = "_лист"
COL_CELL = "_ячейка"
# --- prelude end ---


# ---------------------------------------------------------------------------
# Текст, числа, даты, периоды
# ---------------------------------------------------------------------------


def norm(s):
    """Нижний регистр, ё → е, один пробел между словами, без звёздочек сносок в конце."""
    if s is None:
        return ""
    t = str(s).replace(" ", " ").replace("ё", "е").replace("Ё", "Е").lower().strip()
    t = re.sub(r"[\*¹²³]+$", "", t).strip()
    return re.sub(r"\s+", " ", t)


def parse_number(s):
    """Число из текста: «1 234,5», «1,234.5», «12». Иначе None."""
    t = str(s).strip()
    if not t:
        return None
    if re.match(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$", t):
        return float(t.replace(",", ""))
    if not re.match(r"^[+-]?(?:\d{1,3}(?:[\s  ']\d{3})+|\d+)(?:[.,]\d+)?$", t):
        return None
    try:
        return float(re.sub(r"[\s  ']", "", t).replace(",", "."))
    except ValueError:
        return None


def full_year(y):
    """Двузначный год → четырёхзначный (09 → 2009, 93 → 1993)."""
    if y >= 100:
        return y
    return 2000 + y if y < 70 else 1900 + y


def parse_date_text(s):
    """Дата, записанная текстом: «26.12.09**», «01.01.2010», «2026-10-12»."""
    t = norm(s)
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./](\d{2}|\d{4})", t)
        if not m:
            return None
        d, mo, y = int(m.group(1)), int(m.group(2)), full_year(int(m.group(3)))
    try:
        return datetime(y, mo, d)
    except ValueError:
        return None


def find_period_parts(text):
    """Период в тексте: (год, месяц, день, сноска). Неизвестные части — None.

    «Средняя цена за ноябрь 20261» → (2026, 11, None, "1"): к году прилип номер сноски.
    «2 ноября» → (None, 11, 2, None).
    """
    if text is None:
        return (None, None, None, None)
    if isinstance(text, (datetime, date)):
        return (text.year, text.month, text.day, None)
    t = norm(text).replace("_", " ")
    for rx, order in (
        (r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)", "ymd"),
        (r"(?<!\d)(\d{1,2})[./](\d{1,2})[./](\d{2}|\d{4})(?!\d)", "dmy"),
    ):
        m = re.search(rx, t)
        if m:
            a, b, c = (int(g) for g in m.groups())
            y, mo, d = (a, b, c) if order == "ymd" else (full_year(c), b, a)
            try:
                datetime(y, mo, d)
                return (y, mo, d, None)
            except ValueError:
                pass
    tokens = re.findall(r"[^\W\d_]+|\d+", t)
    month, month_idx = None, None
    # названия из нескольких слов («бирдин айы») — сначала, они точнее
    for key, mv in MONTH_WORDS.items():
        if " " in key and re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", t):
            first = key.split(" ")[0]
            month, month_idx = mv, (tokens.index(first) if first in tokens else None)
            break
    if month is None:
        for i, tok in enumerate(tokens):
            if tok in MONTH_WORDS:
                month, month_idx = MONTH_WORDS[tok], i
                break
    year, note = None, None
    m = re.search(r"(?<!\d)((?:19|20)\d{2})(\d)?(?!\d)", t)
    if m:
        year, note = int(m.group(1)), m.group(2)
    day = None
    if month_idx is not None:
        for j in (month_idx - 1, month_idx + 1):
            if 0 <= j < len(tokens) and tokens[j].isdigit() and len(tokens[j]) <= 2 and 1 <= int(tokens[j]) <= 31:
                day = int(tokens[j])
                break
    if month is None and year is None:
        return (None, None, None, None)
    return (year, month, day, note)


def find_quarter_parts(text):
    """Квартал в тексте: (год, квартал) или None.

    «I кв. 2025», «2 квартал 2024 г.», «IV квартал», «Q3 2025», «2025Q1», «2025-Q1»,
    «1-й кв.», «III чейрек» (киргизский), «2nd quarter»; свои названия — QUARTER_WORDS.
    """
    if text is None or isinstance(text, (datetime, date, int, float)):
        return None
    t = norm(text).replace("_", " ")
    if not t:
        return None
    q = None
    for key, v in QUARTER_WORDS.items():
        if re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", t):
            q = v
            break
    if q is None:
        m = re.search(
            r"(?<![\w])(iv|i{1,3}|і{1,3}|іv|[1-4])\s*(?:-?\s*(?:й|ый|ой|ий|st|nd|rd|th))?\s*"
            r"(?:(?:кв\b\.?|кв\.)(?!\.?\s*к?м(?:\b|\d))|квартал\w*|чейрек\w*|quarter\w*|qtr\w*)",
            t,
        )
        if m:
            g = m.group(1)
            q = int(g) if g.isdigit() else ROMAN_QUARTERS.get(g)
    if q is None:
        m = re.search(r"(?:(?<![a-z])q\s*([1-4])(?!\d)|(?<!\d)([1-4])\s*q(?![a-z]))", t)
        if m:
            q = int(m.group(1) or m.group(2))
    if q is None:
        m = re.search(r"(?<!\w)(?:кв(?:артал)?\.?\s*)([1-4]|iv|i{1,3})(?!\w)", t)
        if m:
            g = m.group(1)
            q = int(g) if g.isdigit() else ROMAN_QUARTERS.get(g)
    if q is None:
        return None
    ym = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", t.replace("q", " "))
    return (int(ym.group(1)) if ym else None, q)


def vote_period(levels):
    """Период шапки из нескольких строк (языков) — по большинству.

    Возвращает (год, месяц, день, есть_расхождение). Нужен для опечаток в одной
    из строк шапки: «май айына» над «April» и «апрель» даст апрель.
    """
    parts = [find_period_parts(t) for t in levels if t]
    result, conflict = [], False
    for i in range(3):
        vals = [p[i] for p in parts if p[i] is not None]
        if not vals:
            result.append(None)
            continue
        best = max(dict.fromkeys(vals), key=vals.count)  # при равенстве — первый
        conflict = conflict or len(set(vals)) > 1
        result.append(best)
    return (result[0], result[1], result[2], conflict)


def cell_str(v):
    """Текст ячейки для сравнения подписей."""
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    return str(v).strip()


def as_number(v):
    """Число из ячейки (в том числе из текста). «-» и пустое → None."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float, np.integer, np.floating)):
        return None if v != v else float(v)
    if isinstance(v, str):
        t = v.strip()
        if not t or t.lower() in NOT_OBSERVED:
            return None
        if t.endswith("%"):
            x = parse_number(t[:-1])
            return None if x is None else x / 100.0
        if re.fullmatch(r"0\d+", t):
            return None
        return parse_number(t)
    return None


def as_date(v):
    """Дата из ячейки (datetime или текст). Иначе NaT."""
    if isinstance(v, (datetime, date, pd.Timestamp)):
        return pd.Timestamp(v)
    if isinstance(v, str):
        d = parse_date_text(v)
        return pd.Timestamp(d) if d is not None else pd.NaT
    return pd.NaT


def col_letter(c):
    """Номер столбца (с нуля) → буква Excel."""
    s = ""
    c += 1
    while c:
        c, rem = divmod(c - 1, 26)
        s = chr(65 + rem) + s
    return s


# ---------------------------------------------------------------------------
# Чтение файлов
# ---------------------------------------------------------------------------


def read_book(path, sheet_pattern=None, formulas=False, errors=None, large_bytes=30 * 1024 * 1024):
    """Прочитать файл: по листу на элемент списка, объединённые ячейки НЕ раскрыты.

    Элемент: {"sheet": имя, "rows": строки значений, "merged": [(r0, r1, c0, c1) включительно],
              "formulas": {(r, c): "=..."}, "streamed": большой файл прочитан построчно}.
    Значения: None, float, datetime, bool или str. Ячейки-ошибки Excel: errors=None — пусто,
    errors="text" — текст («#N/A»). formulas=True — сохранить формулы .xlsx.
    sheet_pattern — регулярное выражение для нормализованных названий листов.
    Файл не изменяется.
    """
    path = Path(path)
    ext = path.suffix.lower()
    book = []

    def wanted(name):
        return sheet_pattern is None or re.search(sheet_pattern, norm(name)) is not None

    def sheet(name, rows, merged=(), found=None, streamed=False):
        book.append(
            {"sheet": name, "rows": rows, "merged": list(merged), "formulas": found or {}, "streamed": streamed}
        )

    if ext == ".xls":
        import xlrd

        try:
            wb = xlrd.open_workbook(str(path), formatting_info=True, on_demand=True)
        except NotImplementedError:
            wb = xlrd.open_workbook(str(path), on_demand=True)
        try:
            for i in range(wb.nsheets):
                sh = wb.sheet_by_index(i)
                if not wanted(sh.name):
                    continue
                rows = []
                for r in range(sh.nrows):
                    row = []
                    for c in range(sh.ncols):
                        cell = sh.cell(r, c)
                        t = cell.ctype
                        if t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                            row.append(None)
                        elif t == xlrd.XL_CELL_DATE:
                            try:
                                row.append(xlrd.xldate_as_datetime(cell.value, wb.datemode))
                            except Exception:
                                row.append(float(cell.value))
                        elif t == xlrd.XL_CELL_NUMBER:
                            row.append(float(cell.value))
                        elif t == xlrd.XL_CELL_BOOLEAN:
                            row.append(bool(cell.value))
                        elif t == xlrd.XL_CELL_TEXT:
                            row.append(cell.value if cell.value.strip() else None)
                        elif t == xlrd.XL_CELL_ERROR and errors == "text":
                            row.append(xlrd.error_text_from_code.get(cell.value, "#ERR"))
                        else:
                            row.append(None)
                    rows.append(row)
                merged = [(r0, r1 - 1, c0, c1 - 1) for r0, r1, c0, c1 in getattr(sh, "merged_cells", [])]
                sheet(sh.name, rows, merged)
                wb.unload_sheet(i)
        finally:
            wb.release_resources()
    elif ext in (".xlsx", ".xlsm"):
        import openpyxl

        big = path.stat().st_size > large_bytes  # большой файл — построчно, без объединений и формул
        wb = openpyxl.load_workbook(str(path), data_only=True, read_only=big)
        wb_f = openpyxl.load_workbook(str(path), data_only=False) if formulas and not big else None
        try:
            for ws in wb.worksheets:
                if not wanted(ws.title):
                    continue
                rows = []
                for row in ws.iter_rows(values_only=True):
                    out = []
                    for v in row:
                        if isinstance(v, (int, float)) and not isinstance(v, bool):
                            v = float(v)
                        elif isinstance(v, str) and not v.strip():
                            v = None
                        out.append(v)
                    rows.append(out)
                merged = []
                if not big:
                    merged = [
                        (m.min_row - 1, m.max_row - 1, m.min_col - 1, m.max_col - 1) for m in ws.merged_cells.ranges
                    ]
                found = {}
                if wb_f is not None:
                    for row in wb_f[ws.title].iter_rows():
                        for cell in row:
                            if isinstance(cell.value, str) and cell.value.startswith("="):
                                found[(cell.row - 1, cell.column - 1)] = cell.value
                sheet(ws.title, rows, merged, found, streamed=big)
        finally:
            wb.close()
            if wb_f is not None:
                wb_f.close()
    elif ext in (".csv", ".txt", ".tsv"):
        import csv
        import io

        raw = path.read_bytes()
        for enc in ("utf-8-sig", "cp1251", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        try:
            dialect = csv.Sniffer().sniff(text[:20000], delimiters=";,\t|")
        except csv.Error:
            dialect = csv.excel
        sheet(path.stem, [[v if v.strip() else None for v in r] for r in csv.reader(io.StringIO(text), dialect)])
    else:
        raise ValueError(f"Неизвестный формат файла: {path.name}")
    return book


def read_grids(path, sheet_pattern=None):
    """Все листы файла (или листы, чьё нормализованное имя подходит под шаблон): {лист: строки}.

    Значения ячеек: None, float, datetime, bool или str. Объединённые ячейки
    раскрываются (значение копируется на весь диапазон). Файл не изменяется.
    """
    grids = {}
    for b in read_book(path, sheet_pattern):
        rows = b["rows"]
        for r0, r1, c0, c1 in b["merged"]:
            for r in range(r0, r1 + 1):
                for c in range(c0, c1 + 1):
                    if (r, c) != (r0, c0) and r < len(rows) and c < len(rows[r]) and rows[r][c] is None:
                        rows[r][c] = rows[r0][c0]
        grids[b["sheet"]] = rows
    return grids


def header_text(grid, header_rows, c):
    """Заголовок столбца `c` по строкам шапки (номера с единицы), уровни через « | ».

    Повторы (объединённые ячейки, раскрытые по вертикали) не дублируются.
    """
    parts = []
    for r in header_rows:
        row = grid[r - 1] if 0 < r <= len(grid) else []
        t = cell_str(row[c]) if c < len(row) else ""
        if t and norm(t) not in [norm(x) for x in parts]:
            parts.append(t)
    return " | ".join(parts)


def periods_from_labels(values):
    """Подписи периодов → дата начала периода (Timestamp) или NaT.

    Понимает «Январь'2002», «Январь 1996 г.», «I кв. 2025», «2025», даты. У подписей без года
    («Февраль», «Март» …) год берётся из строки выше; если месяц стал меньше
    прошлого («Декабрь» → «Январь»), год увеличивается. Строки без периода
    (сноски, пустые) получают NaT и не сбивают счёт.
    """
    out, year, prev_month = [], None, None
    for v in values:
        if v is None or (isinstance(v, float) and v != v):
            out.append(pd.NaT)
            continue
        if isinstance(v, (datetime, date, pd.Timestamp)):
            ts = pd.Timestamp(v)
            year, prev_month = ts.year, ts.month
            out.append(ts)
            continue
        if isinstance(v, (int, float)):
            if float(v).is_integer() and 1900 <= v <= 2100:
                year, prev_month = int(v), None
                out.append(pd.Timestamp(int(v), 1, 1))
            else:
                out.append(pd.NaT)
            continue
        qp = find_quarter_parts(v)
        if qp is not None:
            y, q = qp
            m = 3 * (q - 1) + 1
            if y is None:
                if year is None:
                    out.append(pd.NaT)
                    continue
                y = year + 1 if (prev_month is not None and m < prev_month) else year
            year, prev_month = y, m
            out.append(pd.Timestamp(y, m, 1))
            continue
        y, m, d, _ = find_period_parts(v)
        if y is None and m is None:
            out.append(pd.NaT)
            continue
        if y is None:
            if year is None:
                out.append(pd.NaT)
                continue
            y = year + 1 if (prev_month is not None and m is not None and m < prev_month) else year
        year = y
        if m is None:
            prev_month = None
            out.append(pd.Timestamp(y, 1, 1))
            continue
        prev_month = m
        try:
            out.append(pd.Timestamp(y, m, d or 1))
        except ValueError:
            out.append(pd.NaT)
    return pd.Series(pd.to_datetime(pd.Series(out, dtype="object")), dtype="datetime64[ns]")


def load_sheets(
    path,
    columns,
    sheet_pattern=None,
    header_row=1,
    dates=None,
    dropna=None,
    optional=None,
    add_sheet=True,
    periods=None,
):
    """Прочитать обычные таблицы с листов файла и сложить их друг под другом.

    columns   — {заголовок в файле: новое имя}; заголовки сравниваются после нормализации;
                у многоуровневой шапки уровни записываются через « | »; столбец без
                заголовка можно указать буквой: «[A]»;
    header_row — номер строки шапки (с единицы) или список номеров для многоуровневой шапки;
                данные — ниже последней из них;
    dates     — столбцы (новые имена), которые надо прочитать как даты;
    periods   — столбцы (новые имена) с подписями периодов («Январь'2002», «Февраль» …):
                читаются как дата начала периода, год протягивается вниз;
    dropna    — строки без значения в этих столбцах отбрасываются (сноски, пустые строки);
    optional  — столбцы, которых может не быть на части листов (тогда пусто).
    """
    dates = list(dates or [])
    periods = list(periods or [])
    optional = set(optional or [])
    hrows = [header_row] if isinstance(header_row, int) else [int(r) for r in header_row]
    frames, issues = [], []
    for sheet, grid in read_grids(path, sheet_pattern).items():
        if len(grid) < max(hrows):
            raise ValueError(f"Лист «{sheet}»: нет строки шапки {max(hrows)}")
        width = max((len(grid[r - 1]) for r in hrows), default=0)
        header = [norm(header_text(grid, hrows, c)) for c in range(width)]
        data = {}
        body = grid[max(hrows) :]
        for src, dst in columns.items():
            key = norm(src)
            m = re.fullmatch(r"\[([a-z]+)\]", key)
            if m and key not in header:
                i = 0
                for ch in m.group(1).upper():
                    i = i * 26 + ord(ch) - 64
                i -= 1
            elif key not in header:
                if dst in optional:
                    data[dst] = [None] * len(body)
                    continue
                raise ValueError(f"Лист «{sheet}»: нет столбца «{src}». Структура файла изменилась?")
            else:
                i = header.index(key)
            data[dst] = [row[i] if i < len(row) else None for row in body]
        df = pd.DataFrame(data)
        for col in df.columns:
            if col in dates:
                df[col] = pd.to_datetime(df[col].map(as_date))
            elif col in periods:
                df[col] = periods_from_labels(df[col].tolist()).to_numpy()
            else:
                nums = df[col].map(as_number)
                filled = df[col].notna().sum()
                if filled and nums.notna().sum() >= 0.5 * filled:
                    df[col] = nums.astype(float)
        if dropna:
            keep = df.dropna(subset=list(dropna))
            # строки, где есть значения, но дата (или ключ) не распознана: вероятно, сменился формат
            lost = df.drop(keep.index)
            others = [c for c in df.columns if c not in dates and c not in periods]
            suspicious = lost[lost[others].notna().any(axis=1)] if others else lost.iloc[0:0]
            for c in dates + periods:
                if c in dropna and len(suspicious):
                    raw_vals = [str(v) for v in pd.DataFrame(data)[c].iloc[suspicious.index][:3]]
                    issues.append(
                        f"лист «{sheet}»: отброшено строк {len(suspicious)}, где «{c}» не распознана "
                        f"как {'дата' if c in dates else 'период'} (например: {', '.join(raw_vals)})"
                    )
            df = keep
        if add_sheet:
            df.insert(0, COL_SHEET, sheet)
        frames.append(df)
    if not frames:
        raise ValueError(f"В файле {Path(path).name} нет листов под шаблон {sheet_pattern!r}")
    out = pd.concat(frames, ignore_index=True)
    out.attrs["issues"] = issues
    return out


def extract_labeled(
    path,
    blocks,
    row_contains,
    sheet_pattern=None,
    header_contains=None,
    header_period="sheet",
    header_granularity="month",
    block_col="блок",
    value_col="значение",
    min_last_day_gap=4,
):
    """Взять значения из листов-бюллетеней по подписям, а не по номерам строк и столбцов.

    На каждом листе (период листа берётся из его названия):
    - блок — строка без чисел, в тексте которой есть одна из подстрок `blocks`
      ({имя в результате: подстрока}); строки до следующего блока относятся к нему;
      строка без чисел с другим текстом закрывает блок;
    - строка — строка блока, в тексте которой есть `row_contains`;
    - столбец — тот, в шапке которого период совпадает с периодом листа
      (header_period="sheet") и имеет нужную подробность (header_granularity:
      "month" — месяц без дня); при желании ещё и содержит `header_contains`.

    Пометка «_неполный_период»: если последний день, для которого на листе есть
    столбец, раньше последнего рабочего дня месяца больше чем на
    `min_last_day_gap` дней (например, на листе пока только 1 декабря).
    """
    out, issues = [], []
    want_row = norm(row_contains)
    want_blocks = {k: norm(v) for k, v in blocks.items()}
    for sheet, grid in read_grids(path, sheet_pattern).items():
        sy, sm, _, _ = find_period_parts(sheet)
        if sy is None or sm is None:
            issues.append(f"лист «{sheet}»: в названии нет месяца и года — пропущен")
            continue
        ncols = max((len(r) for r in grid), default=0)

        def is_num(v):
            x = as_number(v)
            return x is not None and not (isinstance(v, float) and v.is_integer() and 1900 <= v <= 2100)

        first_num = next((r for r, row in enumerate(grid) if sum(is_num(v) for v in row) >= 1), len(grid))
        headers = {}
        for c in range(ncols):
            parts = []
            for r in range(first_num):
                v = grid[r][c] if c < len(grid[r]) else None
                t = cell_str(v)
                if t and t not in parts:
                    parts.append(t)
            headers[c] = parts

        # кандидаты — только столбцы, где ниже шапки есть числа (не подписи)
        numeric_cols = {c for row in grid[first_num:] for c, v in enumerate(row) if is_num(v)}
        chosen, days = [], []
        for c, parts in headers.items():
            if c not in numeric_cols:
                continue
            h = " | ".join(parts)
            y, m, d, conflict = vote_period(parts)
            if conflict:
                issues.append(
                    f"лист «{sheet}», столбец {col_letter(c)}: строки шапки называют разные периоды "
                    f"({' / '.join(parts)}); выбран период по большинству"
                )
            if d is not None and m == sm:
                days.append(d)
            gran = "day" if d else ("month" if m else ("year" if y else ""))
            if header_granularity and gran != header_granularity:
                continue
            if header_contains and norm(header_contains) not in norm(h):
                continue
            if header_period == "sheet" and ((y if y is not None else sy), m) != (sy, sm):
                continue
            chosen.append(c)
        if len(chosen) != 1:
            issues.append(f"лист «{sheet}»: подходящих столбцов {len(chosen)} вместо одного")
            if not chosen:
                continue
        c = chosen[-1]
        last_bday = (pd.Timestamp(sy, sm, 1) + pd.offsets.BMonthEnd(0)).day
        last_day = max(days) if days else None
        incomplete = bool(last_day is not None and last_day < last_bday - min_last_day_gap)

        current = None
        for r, row in enumerate(grid):
            has_num = any(is_num(v) for v in row)
            text = norm(" ".join(cell_str(v) for v in row if isinstance(v, str)))
            if not has_num:
                if text:
                    current = next((k for k, pat in want_blocks.items() if pat in text), None)
                continue
            if current is not None and want_row in text:
                v = row[c] if c < len(row) else None
                x = as_number(v)
                # «-» в источнике — «нет наблюдения», а не ноль и не пропуск
                not_obs = x is None and isinstance(v, str) and v.strip().lower() in NOT_OBSERVED
                out.append(
                    {
                        COL_SHEET: sheet,
                        "период": pd.Timestamp(sy, sm, 1),
                        block_col: current,
                        value_col: x,
                        COL_CELL: f"{col_letter(c)}{r + 1}",
                        FLAG_INCOMPLETE: incomplete,
                        FLAG_NOT_OBSERVED: bool(not_obs),
                    }
                )
    df = pd.DataFrame(
        out, columns=[COL_SHEET, "период", block_col, value_col, COL_CELL, FLAG_INCOMPLETE, FLAG_NOT_OBSERVED]
    )
    df[value_col] = pd.to_numeric(df[value_col], errors="coerce").astype(float)
    df.attrs["issues"] = issues
    return df


# ---------------------------------------------------------------------------
# Таблицы
# ---------------------------------------------------------------------------


def geomean(x):
    """Среднее геометрическое (пропуски и неположительные значения не учитываются)."""
    x = pd.Series(x, dtype=float)
    x = x[x > 0]
    return float(np.exp(np.log(x).mean())) if len(x) else np.nan


def _agg_func(name):
    return geomean if name == "geomean" else name


# ---------------------------------------------------------------------------
# Столбцы, строки, несколько таблиц
# ---------------------------------------------------------------------------


def select_columns(df, columns):
    """Оставить столбцы (список) или оставить и переименовать ({старое имя: новое})."""
    if isinstance(columns, dict):
        return df[list(columns.keys())].rename(columns=columns)
    return df[columns].copy()


def rename_columns(df, mapping):
    """Переименовать столбцы: {старое имя: новое}."""
    return df.rename(columns=mapping)


def filter_rows(df, column, cond, value=None):
    """Оставить строки по условию: eq, ne, gt, ge, lt, le, in, not_in, between, contains, notna, isna."""
    c = df[column]
    if cond == "eq":
        m = c == value
    elif cond == "ne":
        m = c != value
    elif cond == "gt":
        m = c > value
    elif cond == "ge":
        m = c >= value
    elif cond == "lt":
        m = c < value
    elif cond == "le":
        m = c <= value
    elif cond == "in":
        m = c.isin(value)
    elif cond == "not_in":
        m = ~c.isin(value)
    elif cond == "between":
        m = c.between(value[0], value[1])
    elif cond == "contains":
        m = c.astype(str).str.contains(value, regex=False)
    elif cond == "notna":
        m = c.notna()
    elif cond == "isna":
        m = c.isna()
    else:
        raise ValueError(f"Неизвестное условие фильтра: {cond}")
    return df[m].reset_index(drop=True)


def sort_rows(df, by, ascending=True):
    """Упорядочить строки (устойчиво: равные строки сохраняют порядок)."""
    return df.sort_values(by, ascending=ascending, kind="stable").reset_index(drop=True)


def drop_duplicates(df, subset=None, keep="first"):
    """Удалить повторы строк (по столбцам subset или целиком)."""
    return df.drop_duplicates(subset=subset, keep=keep).reset_index(drop=True)


def fill_missing(df, columns, value=None, method=None):
    """Заполнить пропуски значением или соседним значением (method: ffill / bfill)."""
    out = df.copy()
    if method:
        out[columns] = getattr(out[columns], method)()
    else:
        out[columns] = out[columns].fillna(value)
    return out


def concat_tables(tables, dedupe_on=None, sort_by=None):
    """Сложить таблицы друг под другом; при повторе dedupe_on верить более поздней таблице."""
    out = pd.concat(tables, ignore_index=True)
    if dedupe_on:
        out = out.drop_duplicates(subset=dedupe_on, keep="last")
    if sort_by:
        out = out.sort_values(sort_by, kind="stable").reset_index(drop=True)
    return out


def join_tables(left, right, on, how="left"):
    """Соединить две таблицы по столбцам-ключам."""
    return left.merge(right, on=on, how=how)


def lookup_values(df, column, mapping, out=None):
    """Заменить значения столбца по справочнику {код: значение} (результат — в out или в тот же столбец)."""
    res = df.copy()
    res[out or column] = res[column].map(mapping)
    return res


def unpivot(df, id_vars, value_vars=None, var_name="показатель", value_name="значение"):
    """Столбцы → строки (обратная сводная)."""
    return df.melt(id_vars=id_vars, value_vars=value_vars, var_name=var_name, value_name=value_name)


# ---------------------------------------------------------------------------
# Вычисления
# ---------------------------------------------------------------------------


def calc_column(df, out, op, left, right=None, right_value=None):
    """Новый столбец: left (+ − × /) right — столбец или число."""
    res = df.copy()
    b = res[right] if right is not None else right_value
    a = res[left]
    if op == "add":
        res[out] = a + b
    elif op == "sub":
        res[out] = a - b
    elif op == "mul":
        res[out] = a * b
    elif op == "div":
        res[out] = a / b
    else:
        raise ValueError(f"Неизвестное действие: {op}")
    return res


def share_of_total(df, column, out, by=None, percent=False):
    """Доля значения в итоге столбца (или в итоге своей группы by)."""
    res = df.copy()
    total = res.groupby(by)[column].transform("sum") if by else res[column].sum()
    res[out] = res[column] / total * 100 if percent else res[column] / total
    return res


def cumulative_sum(df, column, out, order_by, by=None):
    """Накопленный итог в порядке order_by (внутри групп by)."""
    res = df.sort_values(order_by, kind="stable").copy()
    res[out] = res.groupby(by)[column].cumsum() if by else res[column].cumsum()
    return res


def rolling_mean(df, column, out, window, order_by, by=None):
    """Скользящее среднее за window строк в порядке order_by (внутри групп by)."""
    res = df.sort_values(order_by, kind="stable").copy()
    if by:
        res[out] = res.groupby(by)[column].transform(lambda s: s.rolling(window).mean())
    else:
        res[out] = res[column].rolling(window).mean()
    return res


def scale_values(df, columns, factor):
    """Умножить столбцы на число (пересчёт масштаба)."""
    res = df.copy()
    res[columns] = res[columns] * factor
    return res


# ---------------------------------------------------------------------------
# Группировка и форма таблицы
# ---------------------------------------------------------------------------


def group_aggregate(df, by, aggs):
    """Группировка: aggs = {новый столбец: [исходный столбец, функция]}.

    Функции: sum, mean, min, max, count, first, last, median, geomean.
    Служебные столбцы-пометки (имя с «_», тип bool) переносятся: «есть ли пометка в группе».
    """
    by = [by] if isinstance(by, str) else list(by)
    g = df.groupby(by, sort=False, dropna=False)
    out = pd.DataFrame({new: g[col].agg(_agg_func(fn)) for new, (col, fn) in aggs.items()}).reset_index()
    flags = [c for c in df.columns if str(c).startswith("_") and df[c].dtype == bool and c not in by]
    if flags:
        out = out.merge(g[flags].any().reset_index(), on=by, how="left")
    return out


def pivot_wide(df, index, columns, values, aggfunc="first"):
    """Сводная таблица: строки — index, столбцы — значения `columns`, ячейки — `values`.

    Порядок столбцов — порядок первого появления. Пометки (bool, имя с «_») переносятся.
    """
    index = [index] if isinstance(index, str) else list(index)
    order = list(dict.fromkeys(df[columns].tolist()))
    w = df.groupby(index + [columns], sort=False)[values].agg(_agg_func(aggfunc)).unstack(columns)
    w = w.reindex(columns=order)
    w.columns.name = None
    w = w.reset_index()
    flags = [c for c in df.columns if str(c).startswith("_") and df[c].dtype == bool]
    if flags:
        w = w.merge(df.groupby(index, sort=False)[flags].any().reset_index(), on=index, how="left")
    return w


def resample_period(df, date, aggs, freq="M", fill=None, by=None, out_date=None):
    """Смена периодичности: день → месяц / квартал / год.

    aggs  — {новый столбец: [исходный столбец, функция]}: mean, sum, min, max, first, last, geomean, count;
    fill  — "ffill_calendar": сначала растянуть ряд на каждый календарный день,
            перенося последнее известное значение (курс «действует с даты»);
    by    — группировка (например, по валюте).
    Пометка «_неполный_период»: данные начинаются позже начала периода или
    заканчиваются раньше его конца.
    """
    out_date = out_date or date
    groups = [(None, df)] if not by else list(df.groupby(by, sort=False))
    alias = {"M": "M", "Q": "Q", "Y": "Y", "A": "Y"}[freq]
    frames = []
    for key, part in groups:
        cols = list(dict.fromkeys(col for col, _ in aggs.values()))
        s = part[[date] + cols].dropna(subset=[date]).sort_values(date, kind="stable")
        s = s.drop_duplicates(date, keep="last").set_index(date)
        # покрытие данными: только строки, где есть хоть одно значение
        has = s[cols].notna().any(axis=1)
        valid = s.index[has.to_numpy()] if has.any() else s.index
        first, last = valid.min(), valid.max()
        # ряд «на первое число» (месяцы, кварталы): последнее значение покрывает свой период целиком
        if len(valid) > 1 and (valid.day == 1).all():
            months = pd.Series(valid.year * 12 + valid.month).diff().dropna()
            step = int(months[months > 0].min()) if (months > 0).any() else 1
            if step in (1, 3, 6, 12):
                last = (pd.Period(last, "M") + (step - 1)).end_time.normalize()
        if fill == "ffill_calendar":
            s = s.reindex(pd.date_range(s.index.min(), s.index.max(), freq="D")).ffill()
        per = s.index.to_period(alias)
        g = s.groupby(per)
        res = pd.DataFrame({new: g[col].agg(_agg_func(fn)) for new, (col, fn) in aggs.items()})
        starts = res.index.to_timestamp(how="start")
        ends = res.index.to_timestamp(how="end").normalize()
        res.insert(0, out_date, starts)
        res[FLAG_INCOMPLETE] = (starts < first.normalize()) | (ends > last.normalize())
        if by:
            keys = key if isinstance(key, tuple) else (key,)
            for b, k in zip([by] if isinstance(by, str) else by, keys):
                res.insert(0, b, k)
        frames.append(res.reset_index(drop=True))
    return pd.concat(frames, ignore_index=True)


def spread_to_days(df, date, freq="M"):
    """Растянуть значения периода на каждый его календарный день.

    Строка за месяц (дата — первое число) превращается в строки за все дни этого
    месяца с теми же значениями: так месячный ряд (остатки на конец месяца)
    становится дневным. freq: M — месяц, Q — квартал, Y — год.
    """
    alias = {"M": "M", "Q": "Q", "Y": "Y", "A": "Y"}[freq]
    src = df.dropna(subset=[date]).copy()
    src[date] = pd.to_datetime(src[date])
    per = src[date].dt.to_period(alias)
    starts = per.dt.to_timestamp(how="start")
    ends = per.dt.to_timestamp(how="end").dt.normalize()
    counts = ((ends - starts).dt.days + 1).to_numpy()
    out = src.loc[src.index.repeat(counts)].reset_index(drop=True)
    offs = np.concatenate([np.arange(n) for n in counts]) if len(counts) else np.array([], dtype=int)
    out[date] = np.repeat(starts.to_numpy(), counts) + pd.to_timedelta(offs, unit="D")
    return out


def replace_values(df, column, mapping):
    """Заменить написания в столбце: {"как в источнике": "как в результате"} (синонимы категорий)."""
    out = df.copy()
    out[column] = out[column].map(lambda v: mapping.get(v, v) if isinstance(v, str) else v)
    return out


def blank_zero_rows(df, columns):
    """Строки, где во всех `columns` стоит 0, считаются «нет данных»: значения → пусто.

    Так бывает в шаблонах статистики: за ещё не наступившие месяцы стоят нули.
    Такие строки получают пометку «_нет_наблюдения».
    """
    out = df.copy()
    cols = list(columns)
    vals = out[cols].apply(pd.to_numeric, errors="coerce")
    mask = (vals.fillna(0) == 0).all(axis=1) & vals.notna().any(axis=1)
    out.loc[mask, cols] = np.nan
    prev = out[FLAG_NOT_OBSERVED] if FLAG_NOT_OBSERVED in out.columns else False
    out[FLAG_NOT_OBSERVED] = mask | prev
    return out


def add_period_columns(df, period, year="год", month="месяц", month_style="name", quarter=None):
    """Добавить столбцы «год», «месяц» (название по-русски или номер) и «квартал» (номер 1–4) из даты периода."""
    out = df.copy()
    d = pd.to_datetime(out[period])
    if year:
        out[year] = d.dt.year
    if month:
        out[month] = d.dt.month.map(lambda m: MONTHS_RU[m][0]) if month_style == "name" else d.dt.month
    if quarter:
        out[quarter] = d.dt.quarter
    return out


def parse_periods(df, column, out):
    """Подписи периодов в столбце («I кв. 2025», «Январь'2002», «Февраль» …) → дата начала периода."""
    res = df.copy()
    res[out] = periods_from_labels(res[column].tolist()).to_numpy()
    return res


def format_period(df, period, out, fmt):
    """Подпись периода по образцу: fmt с полями {y} год, {q} квартал, {qr} квартал римской цифрой,
    {m} месяц, {mm} месяц двумя цифрами, {mon}/{Mon} название месяца. Пример: "{qr} кв. {y}" → «I кв. 2025»."""
    roman = {1: "I", 2: "II", 3: "III", 4: "IV"}
    res = df.copy()
    d = pd.to_datetime(res[period])

    def one(x):
        if pd.isna(x):
            return None
        name = MONTHS_RU[x.month][0]
        return fmt.format(
            y=x.year, q=x.quarter, qr=roman[x.quarter], m=x.month, mm=f"{x.month:02d}", mon=name, Mon=name.capitalize()
        )

    res[out] = d.map(one)
    return res


def time_shift(df, value, date, out, kind="pct", step=None, by=None):
    """Сравнение с прошлым периодом.

    kind: lag (прошлое значение), diff (разность), pct (темп прироста, %), ratio (темп роста, %);
    step: {"months": 1} — к прошлому месяцу, {"years": 1} — к тому же периоду прошлого года,
          {"rows": n} — на n строк назад.
    """
    step = step or {"rows": 1}
    res = df.copy()
    by_l = [by] if isinstance(by, str) else list(by or [])
    if "rows" in step:
        prev = res.groupby(by_l, sort=False)[value].shift(step["rows"]) if by_l else res[value].shift(step["rows"])
    else:
        offset = pd.DateOffset(**step)
        key = res[by_l + [date, value]].copy()
        key[date] = pd.to_datetime(key[date]) + offset
        merged = (
            res[by_l + [date]]
            .assign(**{date: pd.to_datetime(res[date])})
            .merge(key.rename(columns={value: "__prev"}), on=by_l + [date], how="left")
        )
        prev = merged["__prev"].to_numpy()
    cur = res[value].to_numpy(dtype=float)
    prev = np.asarray(prev, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        return _shift_result(res, out, kind, cur, prev)


def _shift_result(res, out, kind, cur, prev):
    if kind == "lag":
        res[out] = prev
    elif kind == "diff":
        res[out] = cur - prev
    elif kind == "pct":
        res[out] = (cur / prev - 1.0) * 100.0
    elif kind == "ratio":
        res[out] = cur / prev * 100.0
    else:
        raise ValueError(f"Неизвестный вид сравнения: {kind}")
    return res


def round_values(df, columns, digits, mode="half_even"):
    """Округление по десятичным правилам.

    mode: half_even — половина к чётной цифре (68,06045 → 68,0604);
          half_up   — половина вверх, как ОКРУГЛ в Excel (68,06045 → 68,0605);
          binary    — как round() в Python по двоичному float, без поправок.
    Для half_even/half_up сначала убирается двоичный «шум» float
    (87,44994999999996 → 87,44995), иначе половинки распознаются неверно.
    """
    q = Decimal(1).scaleb(-digits)
    rounding = ROUND_HALF_UP if mode == "half_up" else ROUND_HALF_EVEN
    out = df.copy()
    for c in columns:
        if mode == "binary":
            out[c] = out[c].map(lambda x: x if pd.isna(x) else round(float(x), digits))
            continue
        out[c] = out[c].map(
            lambda x: x if pd.isna(x) else float(Decimal(repr(round(float(x), digits + 6))).quantize(q, rounding))
        )
    return out


def split_multiplier_columns(df, columns=None):
    """«10 BEF» → столбец «BEF», значения делятся на 10 (курс за одну единицу)."""
    out = df.copy()
    ren = {}
    for c in list(out.columns):
        if columns is not None and c not in columns:
            continue
        m = re.fullmatch(r"\s*(\d+)\s*([A-Za-zА-Яа-я]{3})\s*", str(c))
        if m:
            out[c] = out[c] / float(m.group(1))
            ren[c] = m.group(2).upper()
    return out.rename(columns=ren)


def convert_by_rate(df, rates, on, columns, rate_col, how="divide"):
    """Пересчёт в другую валюту по курсу из таблицы `rates` (соединение по столбцам `on`)."""
    on = [on] if isinstance(on, str) else list(on)
    m = df.merge(rates[on + [rate_col]], on=on, how="left")
    for c in columns:
        m[c] = m[c] / m[rate_col] if how == "divide" else m[c] * m[rate_col]
    return m.drop(columns=[rate_col])


def set_values(df, keys, values):
    """Ручные значения (исключения): значения эталона, которые не воспроизводятся из источников.

    keys   — столбцы, по которым находится строка (например, ["год", "месяц"]);
    values — [{"key": [2025, "март"], "column": "А-1", "value": 71.5, "note": "почему"}, ...].
    Изменённые строки получают пометку «_ручное_значение».
    """
    out = df.copy()
    flag = pd.Series(False, index=out.index)
    for item in values:
        mask = pd.Series(True, index=out.index)
        for k, v in zip(keys, item["key"]):
            col = out[k]
            if pd.api.types.is_datetime64_any_dtype(col):
                mask &= col == pd.Timestamp(v)
            else:
                mask &= col.astype(str) == str(v)
        if not mask.any():
            raise ValueError(f"Ручное значение: строка {item['key']} не найдена")
        out.loc[mask, item["column"]] = item["value"]
        flag |= mask
    out[FLAG_MANUAL] = flag | (out[FLAG_MANUAL] if FLAG_MANUAL in out.columns else False)
    return out


def _excel_round(x, n):
    """ОКРУГЛ как в Excel: половина — от нуля; с поправкой на двоичный шум float."""
    n = int(n)
    a = np.abs(np.asarray(x, dtype=float)) * 10.0**n
    a = np.floor(np.round(a, 6) + 0.5)
    return np.sign(x) * a / 10.0**n


def eval_formula(df, out, expr):
    """Вычисляемый столбец по формуле из эталона.

    expr — выражение со ссылками на столбцы в фигурных скобках, например
    "ROUND(({выручка} - {затраты}) / {выручка} * 100, 1)". Допустимы + - * / **,
    числа и функции ROUND, ABS, SUM, AVERAGE, MIN, MAX (как в Excel: пустые
    ячейки в SUM/AVERAGE/MIN/MAX пропускаются).
    """
    import ast

    names = list(dict.fromkeys(re.findall(r"\{([^{}]+)\}", expr)))
    code, env = expr, {}
    for i, n in enumerate(names):
        code = code.replace("{" + n + "}", f"_v{i}")
        env[f"_v{i}"] = pd.to_numeric(df[n], errors="coerce").to_numpy(dtype=float)
    funcs = {
        "ROUND": lambda x, n=0: _excel_round(x, n),
        "ABS": lambda x: np.abs(x),
        "SUM": lambda *a: np.nansum(np.vstack([np.broadcast_to(v, (len(df),)) for v in a]), axis=0),
        "AVERAGE": lambda *a: np.nanmean(np.vstack([np.broadcast_to(v, (len(df),)) for v in a]), axis=0),
        "MIN": lambda *a: np.nanmin(np.vstack([np.broadcast_to(v, (len(df),)) for v in a]), axis=0),
        "MAX": lambda *a: np.nanmax(np.vstack([np.broadcast_to(v, (len(df),)) for v in a]), axis=0),
    }

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name) and node.id in env:
            return env[node.id]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            v = ev(node.operand)
            return -v if isinstance(node.op, ast.USub) else v
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)):
            a, b = ev(node.left), ev(node.right)
            with np.errstate(divide="ignore", invalid="ignore"):
                if isinstance(node.op, ast.Add):
                    return a + b
                if isinstance(node.op, ast.Sub):
                    return a - b
                if isinstance(node.op, ast.Mult):
                    return a * b
                if isinstance(node.op, ast.Div):
                    return a / b
                return a**b
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in funcs:
            return funcs[node.func.id](*[ev(x) for x in node.args])
        raise ValueError(f"В формуле недопустимый элемент: {ast.dump(node)[:80]}")

    res = df.copy()
    with np.errstate(divide="ignore", invalid="ignore"):
        v = ev(ast.parse(code, mode="eval"))
    res[out] = np.broadcast_to(v, (len(df),)).astype(float) if len(df) else []
    return res


def add_totals(df, label_col, label, funcs, by=None, position="bottom"):
    """Итоговые строки: общий итог (by=None) или подытог после/перед каждой группой `by`.

    funcs — {столбец: функция}: sum, mean, min, max, median. Итоговые строки
    получают пометку «_итоговая_строка»; в столбце label_col — подпись (например, «Итого»).
    """
    out = df.copy()
    out[FLAG_TOTAL] = False
    parts = []
    groups = [(None, out)] if by is None else list(out.groupby(by, sort=False))
    for key, part in groups:
        row = {c: None for c in out.columns}
        for c, f in funcs.items():
            v = pd.to_numeric(part[c], errors="coerce")
            row[c] = float(getattr(v, f)()) if f != "median" else float(v.median())
        for c in out.columns:
            if out[c].dtype == bool:
                row[c] = False
        row[FLAG_TOTAL] = True
        row[label_col] = label
        if by is not None:
            row[by] = key[0] if isinstance(key, tuple) else key
        tot = pd.DataFrame([row], columns=out.columns)
        parts += [tot, part] if position == "top" else [part, tot]
    res = pd.concat(parts, ignore_index=True)
    for c in out.columns:
        if out[c].dtype == bool:
            res[c] = res[c].fillna(False).astype(bool)
    return res


def save_excel(df, path, sheet="Результат"):
    """Записать результат в Excel. Служебные столбцы (с «_») не попадают в основной лист;
    строки с пометками качества выносятся на лист «Пометки»."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    service = [c for c in df.columns if str(c).startswith("_")]
    flags = [c for c in service if df[c].dtype == bool]
    with pd.ExcelWriter(path, engine="openpyxl") as xw:
        df.drop(columns=service).to_excel(xw, sheet_name=sheet, index=False)
        if flags:
            marked = df[df[flags].any(axis=1)]
            if len(marked):
                marked.to_excel(xw, sheet_name="Пометки", index=False)
    return path


# Какие функции нужны каждой функции (для копирования в скрипт).
HELPER_DEPS = {
    "norm": [],
    "parse_number": [],
    "full_year": [],
    "parse_date_text": ["norm", "full_year"],
    "find_period_parts": ["norm", "full_year"],
    "vote_period": ["find_period_parts"],
    "cell_str": [],
    "as_number": ["parse_number"],
    "as_date": ["parse_date_text"],
    "col_letter": [],
    "read_book": ["norm"],
    "read_grids": ["read_book"],
    "header_text": ["cell_str", "norm"],
    "periods_from_labels": ["find_period_parts", "find_quarter_parts"],
    "load_sheets": ["read_grids", "norm", "cell_str", "as_date", "as_number", "header_text", "periods_from_labels"],
    "spread_to_days": [],
    "blank_zero_rows": [],
    "replace_values": [],
    "extract_labeled": [
        "read_grids",
        "norm",
        "cell_str",
        "as_number",
        "find_period_parts",
        "vote_period",
        "col_letter",
    ],
    "geomean": [],
    "_agg_func": ["geomean"],
    "select_columns": [],
    "rename_columns": [],
    "filter_rows": [],
    "sort_rows": [],
    "drop_duplicates": [],
    "fill_missing": [],
    "concat_tables": [],
    "join_tables": [],
    "lookup_values": [],
    "unpivot": [],
    "calc_column": [],
    "share_of_total": [],
    "cumulative_sum": [],
    "rolling_mean": [],
    "scale_values": [],
    "group_aggregate": ["_agg_func"],
    "pivot_wide": ["_agg_func"],
    "resample_period": ["_agg_func"],
    "add_period_columns": [],
    "format_period": [],
    "parse_periods": ["periods_from_labels"],
    "find_quarter_parts": ["norm"],
    "time_shift": ["_shift_result"],
    "_shift_result": [],
    "round_values": [],
    "split_multiplier_columns": [],
    "convert_by_rate": [],
    "set_values": [],
    "_excel_round": [],
    "eval_formula": ["_excel_round"],
    "add_totals": [],
    "save_excel": [],
}
