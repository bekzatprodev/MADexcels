"""Общие структуры данных программы.

Здесь только описания данных, без логики: что знает программа о файле,
листе, ячейке, гипотезе и сценарии. Модули обмениваются именно этими
объектами.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

# ---------------------------------------------------------------------------
# Сырые ячейки и листы
# ---------------------------------------------------------------------------

# Виды ячеек после чтения.
EMPTY = "empty"
TEXT = "text"
NUMBER = "number"
DATE = "date"
BOOL = "bool"
ERROR = "error"


@dataclass
class RawCell:
    """Ячейка листа после чтения и приведения типа.

    kind  — вид значения (EMPTY, TEXT, NUMBER, DATE, BOOL, ERROR);
    value — значение Python (float, datetime, str, bool или None);
    text  — исходный текст ячейки, если он был (для чисел из текста и дат);
    note  — служебная пометка разбора: «число из текста», «процент»,
            «дата из текста», «сноска» и т. п.
    merged — значение скопировано из объединённой ячейки.
    """

    kind: str = EMPTY
    value: Any = None
    text: str | None = None
    note: str | None = None
    merged: bool = False

    @property
    def is_empty(self) -> bool:
        return self.kind == EMPTY


@dataclass
class SheetGrid:
    """Лист как прямоугольная сетка ячеек (индексы с нуля)."""

    file: str
    sheet: str
    cells: list[list[RawCell]]
    formulas: dict[tuple[int, int], str] = field(default_factory=dict)
    merged_ranges: list[tuple[int, int, int, int]] = field(default_factory=list)  # r0, r1, c0, c1 включительно

    @property
    def nrows(self) -> int:
        return len(self.cells)

    @property
    def ncols(self) -> int:
        return max((len(r) for r in self.cells), default=0)

    def cell(self, r: int, c: int) -> RawCell:
        if r < len(self.cells) and c < len(self.cells[r]):
            return self.cells[r][c]
        return RawCell()


# ---------------------------------------------------------------------------
# Периоды
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Period:
    """Период, распознанный в тексте или дате.

    Заполнены только известные части: например, только год и месяц.
    Квартал (1–4) — отдельная подробность: «I кв. 2025» → year=2025, quarter=1.
    """

    year: int | None = None
    month: int | None = None
    day: int | None = None
    quarter: int | None = None

    @property
    def is_empty(self) -> bool:
        return self.year is None and self.month is None and self.day is None and self.quarter is None

    @property
    def is_complete(self) -> bool:
        """Есть год (а если есть день, то и месяц)."""
        return self.year is not None and (self.day is None or self.month is not None)

    def merge(self, other: Period) -> Period:
        """Дополнить недостающие части значениями из `other`."""
        q = self.quarter if self.quarter is not None else (other.quarter if self.month is None else None)
        return Period(
            year=self.year if self.year is not None else other.year,
            month=self.month if self.month is not None else (other.month if q is None else None),
            day=self.day if self.day is not None else (other.day if q is None else None),
            quarter=q,
        )

    def key(self) -> str:
        """Строковый ключ: 'YYYY', 'YYYY-Qn', 'YYYY-MM', 'YYYY-MM-DD' или '' / '?-MM-DD'."""
        if self.is_empty:
            return ""
        y = f"{self.year:04d}" if self.year is not None else "?"
        if self.quarter is not None and self.month is None:
            return f"{y}-Q{self.quarter}"
        if self.month is None:
            return y
        if self.day is None:
            return f"{y}-{self.month:02d}"
        return f"{y}-{self.month:02d}-{self.day:02d}"

    @property
    def granularity(self) -> str:
        if self.day is not None:
            return "day"
        if self.month is not None:
            return "month"
        if self.quarter is not None:
            return "quarter"
        if self.year is not None:
            return "year"
        return ""


def period_granularity(key: str) -> str:
    """Подробность по строковому ключу периода."""
    if not key:
        return ""
    if "-Q" in key:
        return "quarter"
    return {10: "day", 7: "month", 4: "year"}.get(len(key), "")


def period_start(key: str) -> str:
    """Дата начала периода по ключу: '2025-Q2' → '2025-04-01', '2025-03' → '2025-03-01', '2025' → '2025-01-01'."""
    if not key:
        return ""
    if "-Q" in key:
        y, q = key.split("-Q")
        return f"{y}-{3 * (int(q) - 1) + 1:02d}-01"
    if len(key) == 7:
        return key + "-01"
    if len(key) == 4:
        return key + "-01-01"
    return key


def truncate_period(key: str, gran: str) -> str:
    """Ключ периода → ключ более крупного периода: '2025-05-14' → '2025-Q2' (gran='quarter')."""
    if not key or gran == period_granularity(key):
        return key
    if gran == "quarter":
        if "-Q" in key:
            return key
        if len(key) >= 7 and key[5:7].isdigit():
            return f"{key[:4]}-Q{(int(key[5:7]) - 1) // 3 + 1}"
        return key
    return key[: {"month": 7, "year": 4, "day": 10}.get(gran, len(key))]


# ---------------------------------------------------------------------------
# Разметка листа
# ---------------------------------------------------------------------------


@dataclass
class Region:
    """Область данных на листе, найденная модулем разметки.

    header_rows — строки шапки (сверху вниз), их уровни склеиваются;
    title_rows  — служебные строки над шапкой (название, единицы);
    label_cols  — столбцы-подписи (измерения: названия, даты, годы);
    value_cols  — столбцы-показатели (числа);
    data_rows   — строки с данными;
    block_of_row — для строк данных: заголовок блока, к которому строка относится;
    note_rows   — примечания и сноски под данными;
    col_headers — для каждого столбца: список уровней шапки (тексты);
    period      — период всей области (из названия листа или заголовка).
    """

    file: str
    sheet: str
    header_rows: list[int] = field(default_factory=list)
    title_rows: list[int] = field(default_factory=list)
    label_cols: list[int] = field(default_factory=list)
    value_cols: list[int] = field(default_factory=list)
    data_rows: list[int] = field(default_factory=list)
    block_rows: dict[int, str] = field(default_factory=dict)
    block_of_row: dict[int, str] = field(default_factory=dict)
    note_rows: list[int] = field(default_factory=list)
    col_headers: dict[int, list[str]] = field(default_factory=dict)
    period: Period = field(default_factory=Period)
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {
            "sheet": self.sheet,
            "period": self.period.key(),
            "header_rows": self.header_rows,
            "label_cols": self.label_cols,
            "value_cols": len(self.value_cols),
            "data_rows": len(self.data_rows),
            "blocks": list(dict.fromkeys(self.block_rows.values())),
            "note_rows": len(self.note_rows),
            "warnings": self.warnings,
        }


@dataclass
class ParsedSheet:
    """Результат чтения листа: сетка, найденные области и аккуратные таблицы."""

    grid: SheetGrid
    regions: list[Region]
    tables: list[pd.DataFrame]
    notes: list[str] = field(default_factory=list)


@dataclass
class ParsedFile:
    path: str
    sheets: list[ParsedSheet]
    warnings: list[str] = field(default_factory=list)

    def sheet(self, name: str) -> ParsedSheet:
        for s in self.sheets:
            if s.grid.sheet == name:
                return s
        raise KeyError(name)


# ---------------------------------------------------------------------------
# Метки качества
# ---------------------------------------------------------------------------

# Виды меток качества.
Q_INCOMPLETE_PERIOD = "incomplete_period"  # период покрыт данными не полностью
Q_TOLERANCE = "within_tolerance"  # совпало только с допуском
Q_MANUAL = "manual_value"  # значение без источника (ручная правка)
Q_NOT_OBSERVED = "not_observed"  # в источнике «-» / нет наблюдения
Q_NEEDS_CONFIRMATION = "needs_confirmation"  # решение принято по слабому сигналу


@dataclass
class QualityFlag:
    kind: str
    message: str
    where: str = ""  # адрес: «лист!ячейка», столбец или период


# ---------------------------------------------------------------------------
# Гипотезы, шаги и сценарии (заполняются на следующих этапах)
# ---------------------------------------------------------------------------


@dataclass
class Hypothesis:
    """Предположение о происхождении столбца или значения эталона."""

    target: str  # что объясняем: столбец эталона
    source: str  # откуда: описание источника
    method: str  # как найдено: formula / exact / transform / aggregate / calc / name
    confidence: float  # 0..1
    explanation: str  # человеческое объяснение
    params: dict[str, Any] = field(default_factory=dict)
    needs_confirmation: bool = False
    matched: int = 0  # сколько значений столбца объяснено
    total: int = 0  # сколько значений в столбце всего
    flow: dict | None = None  # для показа: {"src": [...], "ops": [...], "dst": {...}} — см. matcher/flow.py

    @property
    def coverage(self) -> float:
        return self.matched / self.total if self.total else 0.0


@dataclass
class Step:
    """Один шаг сценария: операция из библиотеки и её параметры.

    inputs — имена входных таблиц (для чтения файлов — пусто);
    output — имя таблицы-результата шага (имя переменной в скрипте);
    params — параметры операции; {"$param": "ИМЯ"} — ссылка на параметр сценария.
    """

    op: str
    output: str
    inputs: list[str] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)
    comment: str = ""  # почему шаг выбран (на русском)


@dataclass
class Scenario:
    """Сценарий: параметры и цепочка шагов.

    params — {ИМЯ: {"value": ..., "kind": "path" | "value", "comment": "..."}}.
             Пути (kind="path") задаются относительно папки проекта.
             Параметр OUTPUT — куда сохранить результат.
    result — имя таблицы, которая является итогом (по умолчанию — выход последнего шага).
    """

    name: str
    title: str = ""
    version: int = 1
    params: dict[str, Any] = field(default_factory=dict)
    steps: list[Step] = field(default_factory=list)
    result: str = ""
    created: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    @property
    def result_name(self) -> str:
        return self.result or (self.steps[-1].output if self.steps else "")

    def param_entries(self) -> dict[str, dict[str, Any]]:
        """Параметры в полной форме {"value", "kind", "comment"}."""
        out = {}
        for k, v in self.params.items():
            if isinstance(v, dict) and "value" in v:
                out[k] = {"value": v["value"], "kind": v.get("kind", "value"), "comment": v.get("comment", "")}
            else:
                out[k] = {"value": v, "kind": "value", "comment": ""}
        return out

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    @staticmethod
    def from_json(text: str) -> Scenario:
        d = json.loads(text)
        d["steps"] = [Step(**s) for s in d.get("steps", [])]
        return Scenario(**d)

    @staticmethod
    def load(path: str | Path) -> Scenario:
        return Scenario.from_json(Path(path).read_text(encoding="utf-8"))

    def save(self, path: str | Path) -> None:
        Path(path).write_text(self.to_json(), encoding="utf-8")


# ---------------------------------------------------------------------------
# Задача: пары «сырые файлы → эталон»
# ---------------------------------------------------------------------------


@dataclass
class ExamplePair:
    file: str  # путь к эталону относительно корня проекта
    sources: list[str]  # пути к сырым файлам
    sheet: str | None = None  # лист эталона (None — первый)


@dataclass
class Task:
    """Описание задачи из tasks/<name>.json.

    update_mode:
      "rebuild" — каждый запуск строит таблицу заново из всех источников;
      "update"  — старые строки берутся из прошлого результата, пересчитываются
                  только периоды, которые покрывает актуальный источник.
    """

    name: str
    title: str = ""
    examples: list[ExamplePair] = field(default_factory=list)
    update_mode: str = "rebuild"
    latest_source: str | None = None
    exclude: dict[str, list[str]] = field(default_factory=lambda: {"files": [], "sheets": [], "columns": []})
    decisions: list[dict[str, Any]] = field(default_factory=list)
    notes: str = ""

    @staticmethod
    def load(path: str | Path) -> Task:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        d["examples"] = [ExamplePair(**e) for e in d.get("examples", [])]
        return Task(**d)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
