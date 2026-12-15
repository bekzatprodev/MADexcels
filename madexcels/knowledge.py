"""Знания о данных: файл dictionary/Знания.xlsx, который пользователь дополняет сам.

Листы (первая строка — заголовки, данные — со второй):
- «Месяцы»     — «Как написано» | «Месяц (1–12)»: «Бирдин айы» → 2;
- «Нет данных» — «Как написано»: «н.д.», «x»;
- «Масштабы»   — «Множитель» | «Подпись»: 0.000000001 → «÷1 000 000 000»;
- «Синонимы»   — «Как написано» | «Означает»: «Альфа ш.» → «г. Альфа».

Знания применяются при чтении файлов (периоды, «нет данных»), при поиске
источников и в переборе (масштабы, синонимы категорий) и попадают в
сгенерированные скрипты (месяцы и «нет данных»), чтобы скрипт понимал файлы
так же, как программа. Ошибки в файле не останавливают работу: неверные
строки пропускаются и перечисляются с указанием листа и строки.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from .cells import index as cell_index
from .config import dictionary_folder
from .i18n import N_, _
from .ops import runtime as rt
from .ops.runtime import norm

SHEETS = {
    "Месяцы": ["Как написано", "Месяц (1–12)"],
    "Кварталы": ["Как написано", "Квартал (1–4)"],
    "Нет данных": ["Как написано"],
    "Масштабы": ["Множитель", "Подпись"],
    "Синонимы": ["Как написано", "Означает"],
}
HELP = {
    "Месяцы": "Названия месяцев, которых программа не знает (например, на киргизском). Пишите так, как в файле; "
    "регистр и звёздочки сносок не важны.",
    "Кварталы": "Свои названия кварталов. Программа сама понимает «I кв. 2025», «2 квартал», «IV квартал», «Q3 2025», "
    "«2025Q1», «III чейрек»; сюда — то, чего она не знает (например, «первый квартал»).",
    "Нет данных": "Как в файлах обозначают отсутствие данных. Такие ячейки читаются как «пусто, нет наблюдения», а не ноль. "
    "Встроенные: «-», «–», «—», «...», «…», «x», «х», «н/д», «n/a».",
    "Масштабы": "Дополнительные множители между источником и эталоном (встроенные: ×1000, ÷1000, ×1 000 000, "
    "÷1 000 000, ×100, ÷100, смена знака). Например, 0.000000001 — из единиц в млрд единиц.",
    "Синонимы": "Разные написания одной категории в источнике и эталоне. В результате будет написание из эталона.",
}
# Страница «Словарь»: каждый лист — вид правила «в файлах встречается X — это …».
# Ключ — короткое имя вида для формы, значение — (лист, подпись вида, подсказка к значению).
RULE_KINDS = {
    "month": ("Месяцы", N_("название месяца"), N_("какой это месяц")),
    "quarter": ("Кварталы", N_("название квартала"), N_("какой это квартал")),
    "missing": ("Нет данных", N_("обозначение «нет данных»"), ""),
    "synonym": ("Синонимы", N_("другое написание"), N_("как писать в результате")),
    "scale": ("Масштабы", N_("множитель (масштаб)"), N_("подпись, необязательно")),
}
MONTH_NAMES = [
    N_("январь"), N_("февраль"), N_("март"), N_("апрель"), N_("май"), N_("июнь"),
    N_("июль"), N_("август"), N_("сентябрь"), N_("октябрь"), N_("ноябрь"), N_("декабрь"),
]  # fmt: skip

FILE_NAME = "Знания.xlsx"


@dataclass
class Knowledge:
    months: dict[str, int] = field(default_factory=dict)  # нормализованный текст → месяц
    quarters: dict[str, int] = field(default_factory=dict)  # нормализованный текст → квартал
    not_observed: list[str] = field(default_factory=list)
    scales: list[tuple[float, str]] = field(default_factory=list)
    synonyms: dict[str, str] = field(default_factory=dict)  # нормализованный → нормализованный
    rows: dict[str, list[list]] = field(default_factory=dict)  # как в файле — для страницы правки
    errors: list[str] = field(default_factory=list)
    path: str = ""


CURRENT = Knowledge()
_BASE: dict | None = None


def _norm(s) -> str:

    return norm(s)


def knowledge_path(folder: str | Path | None = None) -> Path:

    return Path(folder or dictionary_folder()) / FILE_NAME


def parse_rows(rows: dict[str, list[list]]) -> Knowledge:
    """Проверить строки листов и собрать знания. Неверные строки — в errors с адресом."""

    k = Knowledge(rows={s: [list(r) for r in rows.get(s, [])] for s in SHEETS})
    builtin = dict(rt.MONTHS_BASE) if hasattr(rt, "MONTHS_BASE") else dict(rt.MONTH_WORDS)

    for i, r in enumerate(k.rows["Месяцы"], start=2):
        text, num = (list(r) + [None, None])[:2]
        if not str(text or "").strip() and (num is None or str(num).strip() == ""):
            continue
        where = _("лист «Месяцы», строка {i}", i=i)
        t = _norm(text)
        if not t:
            k.errors.append(_("{where}: не заполнено «Как написано»", where=where))
            continue
        try:
            m = int(float(str(num).replace(",", ".")))
            if not 1 <= m <= 12 or float(str(num).replace(",", ".")) != m:
                raise ValueError
        except (TypeError, ValueError):
            k.errors.append(
                _(
                    "{where}: «{text}» — месяц должен быть числом от 1 до 12, а указано «{num}»",
                    where=where,
                    text=text,
                    num=num,
                )
            )
            continue
        if re.search(r"\d", t):
            k.errors.append(
                _(
                    "{where}: «{text}» — в названии месяца не должно быть цифр (год программа найдёт сама)",
                    where=where,
                    text=text,
                )
            )
            continue
        if t in builtin and builtin[t] != m:
            k.errors.append(
                _(
                    "{where}: «{text}» программа уже знает как месяц {x}, а здесь указан {m}",
                    where=where,
                    text=text,
                    x=builtin[t],
                    m=m,
                )
            )
            continue
        if t in k.months and k.months[t] != m:
            k.errors.append(
                _("{where}: «{text}» уже записан выше как месяц {x}", where=where, text=text, x=k.months[t])
            )
            continue
        k.months[t] = m

    for i, r in enumerate(k.rows["Кварталы"], start=2):
        text, num = (list(r) + [None, None])[:2]
        if not str(text or "").strip() and (num is None or str(num).strip() == ""):
            continue
        where = _("лист «Кварталы», строка {i}", i=i)
        t = _norm(text)
        if not t:
            k.errors.append(_("{where}: не заполнено «Как написано»", where=where))
            continue
        try:
            q = float(str(num).replace(",", "."))
            if q != int(q) or not 1 <= q <= 4:
                raise ValueError
            q = int(q)
        except (TypeError, ValueError):
            k.errors.append(
                _(
                    "{where}: «{text}» — квартал должен быть числом от 1 до 4, а указано «{num}»",
                    where=where,
                    text=text,
                    num=num,
                )
            )
            continue
        if re.search(r"(?:19|20)\d\d", t):
            k.errors.append(
                _("{where}: «{text}» — без года, пожалуйста (год программа найдёт сама)", where=where, text=text)
            )
            continue
        if t in k.months:
            k.errors.append(_("{where}: «{text}» уже записан на листе «Месяцы»", where=where, text=text))
            continue
        if t in k.quarters and k.quarters[t] != q:
            k.errors.append(
                _("{where}: «{text}» уже записан выше как квартал {x}", where=where, text=text, x=k.quarters[t])
            )
            continue
        k.quarters[t] = q

    for i, r in enumerate(k.rows["Нет данных"], start=2):
        text = (list(r) + [None])[0]
        t = str(text or "").strip().lower()
        if not t:
            continue
        if re.fullmatch(r"[+-]?\d+([.,]\d+)?", t):
            k.errors.append(
                _(
                    "лист «Нет данных», строка {i}: «{text}» — это число, его нельзя считать «нет данных»",
                    i=i,
                    text=text,
                )
            )
            continue
        if t not in k.not_observed:
            k.not_observed.append(t)

    for i, r in enumerate(k.rows["Масштабы"], start=2):
        num, label = (list(r) + [None, None])[:2]
        if num is None or str(num).strip() == "":
            continue
        where = _("лист «Масштабы», строка {i}", i=i)
        try:
            f = float(str(num).replace(" ", "").replace(",", "."))
        except ValueError:
            k.errors.append(_("{where}: «{num}» — не число", where=where, num=num))
            continue
        if f == 0 or f == 1:
            k.errors.append(_("{where}: множитель {num} не меняет значения или обнуляет их", where=where, num=num))
            continue
        if any(abs(f - x) <= 1e-12 * abs(x) for x, _ in k.scales):
            continue
        k.scales.append((f, str(label).strip() if label else f"×{f:g}"))

    for i, r in enumerate(k.rows["Синонимы"], start=2):
        a, b = (list(r) + [None, None])[:2]
        if not str(a or "").strip() and not str(b or "").strip():
            continue
        where = _("лист «Синонимы», строка {i}", i=i)
        na, nb = _norm(a), _norm(b)
        if not na or not nb:
            k.errors.append(_("{where}: нужно заполнить оба столбца", where=where))
            continue
        if na == nb:
            continue
        if na in k.synonyms and k.synonyms[na] != nb:
            k.errors.append(_("{where}: «{a}» уже записан выше как синоним другого написания", where=where, a=a))
            continue
        k.synonyms[na] = nb
    # цепочки «a → b → c» сводим к конечному написанию
    for a in list(k.synonyms):
        seen, b = {a}, k.synonyms[a]
        while b in k.synonyms and b not in seen:
            seen.add(b)
            b = k.synonyms[b]
        k.synonyms[a] = b
    return k


def read_file(path: Path) -> Knowledge:
    if not path.exists():
        k = parse_rows({})
        k.path = str(path)
        return k
    import openpyxl

    try:
        wb = openpyxl.load_workbook(path, data_only=True)
    except Exception as e:  # noqa: BLE001
        k = parse_rows({})
        k.errors.append(_("файл {name} не читается: {e}", name=path.name, e=e))
        k.path = str(path)
        return k
    rows: dict[str, list[list]] = {}
    missing = []
    for s, cols in SHEETS.items():
        if s not in wb.sheetnames:
            missing.append(s)
            continue
        ws = wb[s]
        rows[s] = [[v for v in r[: len(cols)]] for r in ws.iter_rows(min_row=2, values_only=True)]
    k = parse_rows(rows)
    k.errors = [
        _("нет листа «{s}» — он будет создан при сохранении на странице «Знания»", s=s) for s in missing
    ] + k.errors
    k.path = str(path)
    return k


def write_file(path: Path, rows: dict[str, list[list]]) -> None:
    """Записать знания в Excel: по листу на вид знаний, со строкой заголовков и пояснением."""
    import openpyxl
    from openpyxl.comments import Comment
    from openpyxl.styles import Font, PatternFill

    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for s, cols in SHEETS.items():
        ws = wb.create_sheet(s)
        ws.append(cols)
        for c in ws[1]:
            c.font = Font(bold=True)
            c.fill = PatternFill("solid", fgColor="E8EEFC")
        ws["A1"].comment = Comment(HELP[s], "MADexcels")
        for r in rows.get(s, []):
            vals = list(r)[: len(cols)]
            if any(v is not None and str(v).strip() != "" for v in vals):
                ws.append(vals)
        for i in range(len(cols)):
            ws.column_dimensions["ABCD"[i]].width = 34
        ws.freeze_panes = "A2"
    wb.save(path)


# ---------------------------------------------------------------------------
# Применение к программе
# ---------------------------------------------------------------------------


def apply(k: Knowledge) -> None:
    """Подключить знания (заменяя прежние пользовательские; встроенные остаются)."""
    global _BASE, CURRENT

    if _BASE is None:
        _BASE = {"months": dict(rt.MONTH_WORDS), "not_obs": set(rt.NOT_OBSERVED), "quarters": dict(rt.QUARTER_WORDS)}
        rt.MONTHS_BASE = dict(_BASE["months"])
    rt.MONTH_WORDS.clear()
    rt.MONTH_WORDS.update(_BASE["months"])
    rt.MONTH_WORDS.update(k.months)
    rt.QUARTER_WORDS.clear()
    rt.QUARTER_WORDS.update(_BASE["quarters"])
    rt.QUARTER_WORDS.update(k.quarters)
    rt.NOT_OBSERVED.clear()
    rt.NOT_OBSERVED.update(_BASE["not_obs"])
    rt.NOT_OBSERVED.update(k.not_observed)
    cell_index._text_period.cache_clear()
    CURRENT = k


def extra_scales() -> list[tuple[float, str]]:
    return list(CURRENT.scales)


def load(folder: str | Path | None = None) -> Knowledge:
    k = read_file(knowledge_path(folder))
    apply(k)
    return k


# Синонимы, найденные сопоставлением по совпадающим числам (matcher/synonyms.py): действуют только
# внутри `learned_synonyms(...)` — на время перебора одной задачи (свои у каждого потока веб-сервера)
_LEARNED: ContextVar[dict[str, str] | None] = ContextVar("learned_synonyms", default=None)


@contextmanager
def learned_synonyms(mapping: dict[str, str]) -> Iterator[None]:
    token = _LEARNED.set({**(_LEARNED.get() or {}), **mapping})
    try:
        yield
    finally:
        _LEARNED.reset(token)


def is_learned(s) -> bool:
    """Написание узнано по числам, а не записано в «Знаниях»."""
    t = _norm(s)
    return t not in CURRENT.synonyms and t in (_LEARNED.get() or {})


def canon(s) -> str:
    """Нормализованный текст с учётом синонимов (для сравнения категорий)."""
    t = _norm(s)
    t = CURRENT.synonyms.get(t, t)
    return (_LEARNED.get() or {}).get(t, t)


def script_lines() -> str:
    """Строки для сгенерированного скрипта: пользовательские месяцы и обозначения «нет данных»."""
    k = CURRENT
    out = []
    if k.months:
        out.append("# Знания из dictionary/" + FILE_NAME)
        out.append("MONTH_WORDS.update(" + repr(dict(sorted(k.months.items()))) + ")")
    if k.quarters:
        if not out:
            out.append("# Знания из dictionary/" + FILE_NAME)
        out.append("QUARTER_WORDS.update(" + repr(dict(sorted(k.quarters.items()))) + ")")
    if k.not_observed:
        if not out:
            out.append("# Знания из dictionary/" + FILE_NAME)
        out.append("NOT_OBSERVED.update(" + repr(sorted(k.not_observed)) + ")")
    return "\n".join(out)


def mtime(folder: str | Path | None = None) -> float:
    p = knowledge_path(folder)
    return p.stat().st_mtime if p.exists() else 0.0


__all__ = [
    "Knowledge",
    "CURRENT",
    "SHEETS",
    "HELP",
    "load",
    "apply",
    "parse_rows",
    "read_file",
    "write_file",
    "canon",
    "learned_synonyms",
    "is_learned",
    "script_lines",
    "knowledge_path",
    "extra_scales",
]
