"""Разбор формул эталона — самая сильная подсказка о происхождении значений.

Для каждого столбца-показателя эталона смотрятся формулы его ячеек:
- приводятся к «относительному» виду (ссылки → смещения от самой ячейки),
  чтобы понять, одна ли это формула для всего столбца;
- выделяются функции (СУММ/SUM, СРЗНАЧ/AVERAGE, ...), ссылки на другие
  листы и внешние файлы.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from ..i18n import _
from ..reader.layout import cell_text, col_letter
from ..reader.tables import column_name
from .target import TargetTable

_REF = re.compile(r"(?:(\[[^\]]+\])?('?[^'!=(),;+\-*/]+'?)!)?(\$?)([A-Z]{1,3})(\$?)(\d+)")
_FUNC = re.compile(r"([A-ZА-Я][A-ZА-Я0-9\.]*)\(")


def _col_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def relative(formula: str, r: int, c: int) -> str:
    """=B5*2 в ячейке C5 → =R[0]C[-1]*2: одинаковые формулы столбца становятся одним текстом."""

    def sub(m: re.Match) -> str:
        book, sheet, dc, col, dr, row = m.groups()
        cc, rr = _col_index(col), int(row) - 1
        cpart = f"C{cc + 1}" if dc else f"C[{cc - c}]"
        rpart = f"R{rr + 1}" if dr else f"R[{rr - r}]"
        prefix = f"{book or ''}{sheet}!" if sheet else ""
        return prefix + rpart + cpart

    return _REF.sub(sub, formula)


@dataclass
class FormulaInfo:
    column: str
    n_cells: int
    n_formulas: int
    patterns: Counter = field(default_factory=Counter)
    functions: Counter = field(default_factory=Counter)
    sheets: Counter = field(default_factory=Counter)
    books: Counter = field(default_factory=Counter)
    sample: str = ""
    expr: str | None = None  # формула через имена столбцов эталона (если она построчная)
    deps: list[str] = field(default_factory=list)

    @property
    def uniform(self) -> bool:
        """Одна формула на (почти) весь столбец."""
        if not self.n_formulas:
            return False
        cnt = self.patterns.most_common(1)[0][1]
        return cnt == self.n_formulas and self.n_formulas >= 0.8 * max(1, self.n_cells)

    def describe(self) -> str:
        if not self.n_formulas:
            return _("формул нет — значения введены как числа")
        main, cnt = self.patterns.most_common(1)[0]
        parts = [_("формулы в {n_formulas} из {n_cells} ячеек", n_formulas=self.n_formulas, n_cells=self.n_cells)]
        parts.append(
            _("одна формула на весь столбец")
            if cnt == self.n_formulas
            else _("основная формула в {cnt} ячейках, есть отличия ({n} вида)", cnt=cnt, n=len(self.patterns))
        )
        if self.functions:
            parts.append(_("функции: ") + ", ".join(self.functions))
        if self.sheets:
            parts.append(_("ссылки на листы: ") + ", ".join(s.strip("'") for s in self.sheets))
        if self.books:
            parts.append(_("ссылки на внешние файлы: ") + ", ".join(self.books))
        parts.append(_("пример: {sample}", sample=self.sample))
        if self.expr:
            parts.append(_("в сценарии: ") + re.sub(r"\{([^{}]+)\}", lambda m: f"«{m.group(1)}»", self.expr))
        return "; ".join(parts)


_RANGE = re.compile(r"\$?([A-Z]{1,3})\$?(\d+):\$?([A-Z]{1,3})\$?(\d+)")
_CELL = re.compile(r"\$?([A-Z]{1,3})\$?(\d+)")
ALLOWED_FUNCS = {"ROUND", "ABS", "SUM", "AVERAGE", "MIN", "MAX"}


def to_expr(formula: str, r: int, names: dict[int, str]) -> tuple[str | None, list[str]]:
    """Построчная формула → выражение через имена столбцов: «=ROUND(B5/C5*100,1)» → «ROUND({a}/{b}*100,1)».

    Возвращает (None, []), если формула ссылается на другие строки, листы, файлы
    или использует неподдерживаемые функции — такие формулы только описываются."""
    f = formula.lstrip("=").strip()
    if "!" in f or "[" in f or '"' in f:
        return None, []
    deps: list[str] = []

    def rng(m):
        c0, r0, c1, r1 = _col_index(m.group(1)), int(m.group(2)) - 1, _col_index(m.group(3)), int(m.group(4)) - 1
        if r0 != r or r1 != r or any(c not in names for c in range(c0, c1 + 1)):
            raise ValueError
        cols = [names[c] for c in range(c0, c1 + 1)]
        deps.extend(cols)
        return ", ".join("{" + n + "}" for n in cols)

    def cell(m):
        c, rr = _col_index(m.group(1)), int(m.group(2)) - 1
        if rr != r or c not in names:
            raise ValueError
        deps.append(names[c])
        return "{" + names[c] + "}"

    try:
        f = _RANGE.sub(rng, f)
        # ссылки вида A1 вне фигурных скобок
        f = re.sub(r"\{[^{}]*\}|" + _CELL.pattern, lambda m: m.group(0) if m.group(0).startswith("{") else cell(m), f)
    except ValueError:
        return None, []
    for fn in re.findall(r"([A-Z][A-Z0-9\.]*)\(", re.sub(r"\{[^{}]*\}", "", f)):
        if fn not in ALLOWED_FUNCS:
            return None, []
    rest = re.sub(r"\{[^{}]*\}", "", f)
    rest = re.sub(r"\b(" + "|".join(ALLOWED_FUNCS) + r")\(", "(", rest)
    if not re.fullmatch(r"[\d\s\.\+\-\*/\^\(\),%]*", rest):
        return None, []
    f = f.replace("^", "**").replace(";", ",")
    f = re.sub(r"(\d+(?:\.\d+)?)%", r"(\1/100)", f)
    return f, list(dict.fromkeys(deps))


def column_formulas(t: TargetTable) -> dict[str, FormulaInfo]:
    """Формулы по столбцам эталона — в том числе в столбцах, где у формул нет
    сохранённых значений (файл записан не из Excel и не пересчитан)."""

    g = t.parsed.sheets[0].grid
    reg = t.region
    out: dict[str, FormulaInfo] = {}
    body_rows = reg.data_rows or []
    first = min(body_rows) if body_rows else 0
    rows = range(first, g.nrows)
    cols = sorted({c for (r, c) in g.formulas if r >= first})
    for c in cols:
        if c in reg.value_cols or c in reg.label_cols:
            name = column_name(reg, c)
        else:
            name = (
                " | ".join(t for t in (cell_text(g.cell(hr, c)) for hr in (reg.header_rows or [first - 1])) if t)
                or f"[{col_letter(c)}]"
            )
        info = FormulaInfo(name, len([r for r in rows if not g.cell(r, 0).is_empty or (r, c) in g.formulas]), 0)
        for r in rows:
            f = g.formulas.get((r, c))
            if not f:
                continue
            info.n_formulas += 1
            info.patterns[relative(f, r, c)] += 1
            for fn in _FUNC.findall(f):
                info.functions[fn] += 1
            for m in _REF.finditer(f):
                if m.group(2):
                    info.sheets[m.group(2)] += 1
                if m.group(1):
                    info.books[m.group(1)] += 1
            if not info.sample:
                info.sample = f"{col_letter(c)}{r + 1}: {f}"
        # построчная формула → выражение
        names = {cc: column_name(reg, cc) for cc in reg.label_cols + reg.value_cols}
        names.pop(c, None)
        if info.uniform:
            r0 = next(r for r in rows if (r, c) in g.formulas)
            info.expr, info.deps = to_expr(g.formulas[(r0, c)], r0, names)
        out[name] = info
    return out
