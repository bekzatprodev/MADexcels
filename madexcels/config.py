"""Пути проекта и настраиваемые пороги.

Все числа, от которых зависят решения программы, собраны здесь, чтобы их
можно было поменять без правки логики.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Paths:
    root: Path

    @property
    def raw(self) -> Path:
        return self.root / "raw"

    @property
    def examples(self) -> Path:
        return self.root / "examples"

    @property
    def scenarios(self) -> Path:
        return self.root / "scenarios"

    @property
    def output(self) -> Path:
        return self.root / "output"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def tasks(self) -> Path:
        return self.root / "tasks"


@dataclass
class Thresholds:
    """Все пороги, от которых зависят решения программы. Менять — здесь.

    Исключение: ops/runtime.py копируется в сгенерированные скрипты и не может
    импортировать программу, поэтому его значения по умолчанию заданы в нём самом
    (размер «большого» файла — 30 МБ, допуск неполного месяца — 4 дня).
    """

    # --- Чтение файлов ---
    header_text_share: float = 0.5  # доля текстовых ячеек, чтобы строка считалась шапкой
    value_col_numeric_share: float = 0.5  # доля чисел в теле, чтобы столбец считался показателем
    large_xlsx_mb: float = 30.0  # .xlsx больше этого читается потоково

    # --- Сопоставление со столбцами эталона ---
    value_min_coverage: float = 0.5  # гипотеза «по значениям», если совпало не меньше этой доли строк
    aggregate_min_coverage: float = 0.9  # то же для агрегатов ряда
    calc_min_coverage: float = 0.9  # то же для вычислений из других столбцов
    fuzzy_alternative: float = 70.0  # похожее название (0–100, rapidfuzz) — от этого значения
    # Общий балл гипотезы «по значениям» (matcher/evidence.py), в битах:
    # редкое число (51 372,4) — много бит, частое (0, 100) — почти ноль
    evidence_bits: float = 20.0  # столько бит — совпадение точно не случайно (≈ 1 к миллиону)
    evidence_weak: float = 0.5  # ниже этой доли от evidence_bits — «требует подтверждения»
    evidence_floor: float = 0.5  # во сколько раз падает уверенность при нулевых битах
    name_agree_bits: float = 10.0  # бонус, если название столбца совпадает с подписью источника (× сходство)

    # --- Проверка сценария ---
    exceptions_max_share: float = 0.05  # предлагать исключения, если расхождений не больше этой доли ячеек
    exceptions_max_cells: int = 20  # ... и не больше этого числа

    # --- Запуск на новых данных ---
    outlier_k: float = 8.0  # выброс: скачок больше обычного примерно во столько раз
    missing_growth_warn: float = 0.2  # предупреждение, если доля пропусков выросла на столько
    dates_unparsed_error: float = 0.01  # остановка, если нераспознанных дат стало больше на столько
    rename_min_score: float = 75.0  # подсказка «похоже, переименовано» — от этого сходства (0–100)
    max_categories: int = 60  # столбец с не большим числом разных значений считается категорией

    # --- Перебор цепочек (A*) ---
    max_chain_length: int = 4  # операций в цепочке, не считая чтения
    search_time_limit_s: float = 60.0
    search_max_states: int = 4000
    search_max_solutions: int = 3  # сколько равноценных решений показывать
    calc_max_rows_per_target: int = 20  # вычисления предлагаются, если строк не больше N × строк эталона


DEFAULTS = Thresholds()  # значения по умолчанию для всей программы


@dataclass
class Settings:
    paths: Paths
    thresholds: Thresholds = field(default_factory=Thresholds)


def default_settings(root: str | Path | None = None) -> Settings:
    """Настройки для проекта в папке `root` (по умолчанию — корень репозитория)."""
    if root is None:
        root = Path(__file__).resolve().parent.parent
    return Settings(paths=Paths(Path(root)))


def dictionary_folder() -> Path:
    """Папка словаря: переменная окружения MADEXCELS_DICTIONARY или dictionary/ в корне проекта."""
    env = os.environ.get("MADEXCELS_DICTIONARY")
    return Path(env) if env else Path(__file__).resolve().parent.parent / "dictionary"
