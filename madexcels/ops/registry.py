"""Реестр операций.

Каждая операция — функция в ops/runtime.py и одна запись register(OpSpec(...)) здесь:
- название и описание на русском, группа;
- параметры с пояснениями (обязательные и необязательные) — имена совпадают с аргументами функции;
- func — имя функции в runtime.py (по умолчанию — как у операции);
- requires — какие столбцы должны быть во входной таблице;
- describe — человеческое описание шага с конкретными параметрами.

Код шага один для всех операций: `результат = функция(входы, параметр=значение, ...)`.
Его выполняет программа (engine.py) и тот же код попадает в сгенерированный скрипт
вместе с копией функции — поэтому их результаты совпадают.

Операции пользователя из dictionary/*.py регистрируются так же (см. dictionary.py).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..i18n import Labels, _, translate

LOAD = "load"  # читает файлы, входных таблиц нет
TRANSFORM = "transform"  # преобразует таблицы


@dataclass
class OpSpec:
    name: str
    title: str
    kind: str
    params: dict[str, tuple[str, bool]]  # имя → (пояснение, обязательный?)
    describe: Callable[[dict[str, Any]], str]
    func: str = ""  # функция в runtime.py; по умолчанию — имя операции
    n_inputs: int | str = 1  # 0, 1, 2 или "many"
    requires: Callable[[dict[str, Any]], dict[int, list[str]]] = lambda p: {}
    group: str = ""
    aliases: dict[str, str] = field(default_factory=dict)  # имя параметра → имя аргумента функции
    helpers: list[str] = field(default_factory=list)  # функции runtime.py для скрипта; по умолчанию — [func]

    def __post_init__(self):
        self.func = self.func or self.name
        self.helpers = self.helpers or [self.func]


REGISTRY: dict[str, OpSpec] = {}


def register(spec: OpSpec) -> OpSpec:
    if spec.name in REGISTRY:
        raise ValueError(_("Операция {name} уже есть", name=spec.name))
    REGISTRY[spec.name] = spec
    return spec


def get(name: str) -> OpSpec:
    try:
        return REGISTRY[name]
    except KeyError:
        raise KeyError(
            _("Неизвестная операция «{name}». Доступны: {x}", name=name, x=", ".join(sorted(REGISTRY)))
        ) from None


# ---------------------------------------------------------------------------
# Код шага
# ---------------------------------------------------------------------------


def lit(v: Any) -> str:
    """Значение параметра → текст на Python. {"$param": "ИМЯ"} → ИМЯ (ссылка на параметр сценария)."""
    if isinstance(v, dict) and set(v) == {"$param"}:
        return str(v["$param"])
    if isinstance(v, dict):
        return "{" + ", ".join(f"{lit(k)}: {lit(x)}" for k, x in v.items()) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(lit(x) for x in v) + "]"
    if isinstance(v, tuple):
        return "(" + ", ".join(lit(x) for x in v) + ("," if len(v) == 1 else "") + ")"
    return repr(v)


def render(spec: OpSpec, params: dict[str, Any], inputs: list[str], output: str) -> str:
    """Код шага: `результат = функция(входы, параметр=значение, ...)`."""
    args = ["[" + ", ".join(inputs) + "]"] if spec.n_inputs == "many" else list(inputs)
    args += [f"{spec.aliases.get(k, k)}={lit(v)}" for k, v in params.items()]
    return f"{output} = {spec.func}({', '.join(args)})"


def check_params(spec: OpSpec, params: dict[str, Any]) -> list[str]:
    errs = []
    for name, (_doc, required) in spec.params.items():
        if required and name not in params:
            errs.append(
                _("не задан обязательный параметр «{name}» ({x})", name=name, x=translate(spec.params[name][0]))
            )
    unknown = set(params) - set(spec.params)
    if unknown:
        errs.append(_("неизвестные параметры: {x}", x=", ".join(sorted(unknown))))
    return errs


def _l(v: Any) -> list:
    if v is None:
        return []
    return [v] if isinstance(v, str) else list(v)


def _q(v: Any) -> str:
    """Список столбцов для описания: «А», «Б»."""
    return ", ".join(f"«{x}»" for x in _l(v))


# ---------------------------------------------------------------------------
# Чтение
# ---------------------------------------------------------------------------

register(
    OpSpec(
        name="load_sheets",
        title="Чтение таблиц с листов",
        kind=LOAD,
        n_inputs=0,
        group="Чтение",
        params={
            "file": ("файл", True),
            "columns": ("{заголовок в файле: новое имя}", True),
            "sheet_pattern": ("шаблон названия листов (регулярное выражение)", False),
            "header_row": ("номер строки шапки, с единицы (или список номеров для многоуровневой шапки)", False),
            "dates": ("столбцы-даты", False),
            "periods": ("столбцы с подписями периодов («Январь'2002», «Февраль»): год протягивается вниз", False),
            "dropna": ("отбросить строки без значения в этих столбцах", False),
            "optional": ("столбцы, которых может не быть на части листов", False),
        },
        aliases={"file": "path"},
        describe=lambda p: (
            _("Прочитать столбцы {x} со всех листов", x=_q(list(p["columns"])))
            + (_(" под шаблон «{sheet_pattern}»", sheet_pattern=p["sheet_pattern"]) if p.get("sheet_pattern") else "")
            + _(" и сложить их друг под другом")
        ),
    )
)

register(
    OpSpec(
        name="extract_labeled",
        title="Значения из бюллетеня по подписям",
        kind=LOAD,
        n_inputs=0,
        group="Чтение",
        params={
            "file": ("файл", True),
            "blocks": ("{имя в результате: подстрока заголовка блока}", True),
            "row_contains": ("подстрока подписи нужной строки", True),
            "sheet_pattern": ("шаблон названия листов", False),
            "header_contains": ("подстрока шапки нужного столбца", False),
            "header_period": ("'sheet' — период в шапке совпадает с периодом листа", False),
            "header_granularity": ("'month' / 'day' / 'year' — подробность периода в шапке", False),
            "block_col": ("имя столбца с блоком", False),
            "value_col": ("имя столбца со значением", False),
            "min_last_day_gap": ("допуск в днях для пометки неполного месяца", False),
        },
        aliases={"file": "path"},
        describe=lambda p: (
            _(
                "На каждом листе взять строку «{row_contains}» в блоках {x} из столбца, где в шапке период листа",
                row_contains=p["row_contains"],
                x=_q(list(p["blocks"])),
            )
            + (
                _(" и текст «{header_contains}»", header_contains=p["header_contains"])
                if p.get("header_contains")
                else ""
            )
        ),
    )
)

# ---------------------------------------------------------------------------
# Столбцы и строки
# ---------------------------------------------------------------------------

register(
    OpSpec(
        name="select_columns",
        title="Выбор и переименование столбцов",
        kind=TRANSFORM,
        group="Столбцы",
        params={"columns": ("список столбцов или {старое имя: новое}", True)},
        requires=lambda p: {0: list(p["columns"])},
        describe=lambda p: (
            _("Оставить столбцы {x}", x=_q(list(p["columns"])))
            + (
                _(" и переименовать: ") + ", ".join(f"«{a}» → «{b}»" for a, b in p["columns"].items() if a != b)
                if isinstance(p["columns"], dict) and any(a != b for a, b in p["columns"].items())
                else ""
            )
        ),
    )
)

register(
    OpSpec(
        name="rename_columns",
        title="Переименование столбцов",
        kind=TRANSFORM,
        group="Столбцы",
        params={"mapping": ("{старое имя: новое}", True)},
        requires=lambda p: {0: list(p["mapping"])},
        describe=lambda p: _("Переименовать: ") + ", ".join(f"«{a}» → «{b}»" for a, b in p["mapping"].items()),
    )
)

_COND_TEXT = Labels(
    {
        "eq": "равно",
        "ne": "не равно",
        "gt": "больше",
        "ge": "не меньше",
        "lt": "меньше",
        "le": "не больше",
        "in": "входит в",
        "not_in": "не входит в",
        "between": "между",
        "contains": "содержит",
        "notna": "заполнено",
        "isna": "пусто",
    }
)

register(
    OpSpec(
        name="filter_rows",
        title="Фильтр строк",
        kind=TRANSFORM,
        group="Строки",
        params={
            "column": ("столбец", True),
            "cond": ("eq, ne, gt, ge, lt, le, in, not_in, between, contains, notna, isna", True),
            "value": ("значение (для between — [от, до])", False),
        },
        requires=lambda p: {0: [p["column"]]},
        describe=lambda p: (
            _("Оставить строки, где «{column}» {x}", column=p["column"], x=_COND_TEXT.get(p["cond"], p["cond"]))
            + (f" {lit(p['value'])}" if "value" in p else "")
        ),
    )
)

register(
    OpSpec(
        name="sort_rows",
        title="Сортировка",
        kind=TRANSFORM,
        group="Строки",
        params={"by": ("столбцы", True), "ascending": ("по возрастанию (True/False или список)", False)},
        requires=lambda p: {0: _l(p["by"])},
        describe=lambda p: (
            _("Упорядочить по {x}", x=_q(p["by"])) + (_(" по убыванию") if p.get("ascending") is False else "")
        ),
    )
)

register(
    OpSpec(
        name="drop_duplicates",
        title="Удаление дубликатов",
        kind=TRANSFORM,
        group="Строки",
        params={"subset": ("столбцы-ключ (по умолчанию все)", False), "keep": ("first / last", False)},
        requires=lambda p: {0: _l(p.get("subset"))},
        describe=lambda p: (
            _("Удалить повторы")
            + (_(" по {x}", x=_q(p["subset"])) if p.get("subset") else "")
            + (_(", оставить последний") if p.get("keep") == "last" else "")
        ),
    )
)

register(
    OpSpec(
        name="fill_missing",
        title="Заполнение пропусков",
        kind=TRANSFORM,
        group="Строки",
        params={"columns": ("столбцы", True), "value": ("чем заполнить", False), "method": ("ffill / bfill", False)},
        requires=lambda p: {0: _l(p["columns"])},
        describe=lambda p: (
            _("Заполнить пропуски в {x} ", x=_q(p["columns"]))
            + (
                _("значением сверху")
                if p.get("method") == "ffill"
                else _("значением снизу")
                if p.get("method") == "bfill"
                else _("значением {x}", x=lit(p.get("value")))
            )
        ),
    )
)

# ---------------------------------------------------------------------------
# Несколько таблиц
# ---------------------------------------------------------------------------

register(
    OpSpec(
        name="concat_tables",
        title="Склейка таблиц друг под другом",
        kind=TRANSFORM,
        n_inputs="many",
        group="Таблицы",
        params={
            "dedupe_on": ("при повторе этих столбцов оставить строку из более поздней таблицы", False),
            "sort_by": ("упорядочить по столбцам", False),
        },
        requires=lambda p: {0: _l(p.get("dedupe_on")) + _l(p.get("sort_by"))},
        describe=lambda p: (
            _("Сложить таблицы друг под другом")
            + (_("; при повторе {x} верить более поздней", x=_q(p["dedupe_on"])) if p.get("dedupe_on") else "")
        ),
    )
)

register(
    OpSpec(
        name="join_tables",
        title="Соединение таблиц",
        kind=TRANSFORM,
        n_inputs=2,
        group="Таблицы",
        params={"on": ("столбцы-ключи", True), "how": ("left / inner / outer", False)},
        requires=lambda p: {0: _l(p["on"]), 1: _l(p["on"])},
        describe=lambda p: _(
            "Соединить таблицы по {x} ({x2})",
            x=_q(p["on"]),
            x2={"left": _("все строки первой"), "inner": _("только общие"), "outer": _("все строки обеих")}.get(
                p.get("how", "left"), p.get("how")
            ),
        ),
    )
)

register(
    OpSpec(
        name="lookup_values",
        title="Подстановка по справочнику",
        kind=TRANSFORM,
        group="Таблицы",
        params={
            "column": ("столбец с кодами", True),
            "mapping": ("{код: значение}", True),
            "out": ("новый столбец (по умолчанию — тот же)", False),
        },
        requires=lambda p: {0: [p["column"]]},
        describe=lambda p: _(
            "Заменить значения «{column}» по справочнику ({n} соответствий)", column=p["column"], n=len(p["mapping"])
        ),
    )
)

# ---------------------------------------------------------------------------
# Группировка и форма таблицы
# ---------------------------------------------------------------------------

_AGG_TEXT = Labels(
    {
        "sum": "сумма",
        "mean": "среднее",
        "min": "минимум",
        "max": "максимум",
        "count": "количество",
        "first": "первое",
        "last": "последнее",
        "median": "медиана",
        "geomean": "среднее геометрическое",
    }
)


def _aggs_text(aggs: dict[str, list[str]]) -> str:
    return ", ".join(f"«{new}» = {_AGG_TEXT.get(fn, fn)} «{col}»" for new, (col, fn) in aggs.items())


register(
    OpSpec(
        name="group_aggregate",
        title="Группировка с агрегацией",
        kind=TRANSFORM,
        group="Форма",
        params={"by": ("столбцы группировки", True), "aggs": ("{новый столбец: [столбец, функция]}", True)},
        requires=lambda p: {0: _l(p["by"]) + [c for c, _ in p["aggs"].values()]},
        describe=lambda p: _("Сгруппировать по {x}: {x2}", x=_q(p["by"]), x2=_aggs_text(p["aggs"])),
    )
)

register(
    OpSpec(
        name="pivot_wide",
        title="Сводная таблица",
        kind=TRANSFORM,
        group="Форма",
        params={
            "index": ("столбцы-строки", True),
            "columns": ("столбец, значения которого станут столбцами", True),
            "values": ("столбец со значениями", True),
            "aggfunc": ("функция при повторах (first по умолчанию)", False),
        },
        requires=lambda p: {0: _l(p["index"]) + [p["columns"], p["values"]]},
        describe=lambda p: _(
            "Развернуть в сводную: строки — {x}, столбцы — значения «{columns}», в ячейках — «{values}»",
            x=_q(p["index"]),
            columns=p["columns"],
            values=p["values"],
        ),
    )
)

register(
    OpSpec(
        name="unpivot",
        title="Обратная сводная (столбцы → строки)",
        kind=TRANSFORM,
        group="Форма",
        params={
            "id_vars": ("столбцы, которые остаются", True),
            "value_vars": ("столбцы, которые станут строками", False),
            "var_name": ("имя столбца с бывшими заголовками", False),
            "value_name": ("имя столбца значений", False),
        },
        requires=lambda p: {0: _l(p["id_vars"]) + _l(p.get("value_vars"))},
        describe=lambda p: _("Превратить столбцы в строки, оставив {x}", x=_q(p["id_vars"])),
    )
)

# ---------------------------------------------------------------------------
# Вычисления
# ---------------------------------------------------------------------------

_OPS = {"add": "+", "sub": "-", "mul": "*", "div": "/"}
_OPS_TEXT = Labels({"add": "сумма", "sub": "разность", "mul": "произведение", "div": "отношение"})

register(
    OpSpec(
        name="calc_column",
        title="Вычисляемый столбец",
        kind=TRANSFORM,
        group="Вычисления",
        params={
            "out": ("новый столбец", True),
            "op": ("add, sub, mul, div", True),
            "left": ("столбец слева", True),
            "right": ("столбец справа", False),
            "right_value": ("число справа (вместо столбца)", False),
        },
        requires=lambda p: {0: [p["left"]] + ([p["right"]] if "right" in p else [])},
        describe=lambda p: (
            _("«{out}» = {x} «{left}» и ", out=p["out"], x=_OPS_TEXT[p["op"]], left=p["left"])
            + (f"«{p['right']}»" if "right" in p else f"{p.get('right_value')}")
        ),
    )
)

register(
    OpSpec(
        name="share_of_total",
        title="Доля от итога",
        kind=TRANSFORM,
        group="Вычисления",
        params={
            "column": ("столбец", True),
            "out": ("новый столбец", True),
            "by": ("итог внутри групп", False),
            "percent": ("в процентах (×100)", False),
        },
        requires=lambda p: {0: [p["column"]] + _l(p.get("by"))},
        describe=lambda p: (
            _("«{out}» = доля «{column}» в итоге", out=p["out"], column=p["column"])
            + (_(" по {x}", x=_q(p["by"])) if p.get("by") else "")
            + (", %" if p.get("percent") else "")
        ),
    )
)

_PER_GEN = Labels({"M": "месяца", "Q": "квартала", "Y": "года", "A": "года"})
_FREQ_TEXT = Labels({"M": "месяцам", "Q": "кварталам", "Y": "годам", "A": "годам"})
_SHIFT_TEXT = Labels(
    {"lag": "прошлое значение", "diff": "разность с", "pct": "темп прироста к", "ratio": "темп роста к"}
)


def _step_text(step: dict | None) -> str:
    step = step or {"rows": 1}
    if "years" in step:
        return _("тому же периоду прошлого года")
    if "months" in step:
        return _("прошлому месяцу") if step["months"] == 1 else _("периоду {months} мес. назад", months=step["months"])
    return _("предыдущей строке") if step.get("rows", 1) == 1 else _("строке {rows} назад", rows=step["rows"])


register(
    OpSpec(
        name="time_shift",
        title="Сравнение с прошлым периодом",
        kind=TRANSFORM,
        group="Время",
        params={
            "value": ("столбец", True),
            "date": ("столбец даты", True),
            "out": ("новый столбец", True),
            "kind": ("lag / diff / pct / ratio", False),
            "step": ("{'months': 1} / {'years': 1} / {'rows': n}", False),
            "by": ("группы", False),
        },
        requires=lambda p: {0: [p["value"], p["date"]] + _l(p.get("by"))},
        describe=lambda p: _(
            "«{out}» = {x} {x2} по «{value}»",
            out=p["out"],
            x=_SHIFT_TEXT.get(p.get("kind", "pct")),
            x2=_step_text(p.get("step")),
            value=p["value"],
        ),
    )
)

register(
    OpSpec(
        name="cumulative_sum",
        title="Накопленный итог",
        kind=TRANSFORM,
        group="Время",
        params={
            "column": ("столбец", True),
            "out": ("новый столбец", True),
            "order_by": ("порядок", True),
            "by": ("группы (например, год)", False),
        },
        requires=lambda p: {0: [p["column"]] + _l(p["order_by"]) + _l(p.get("by"))},
        describe=lambda p: (
            _("«{out}» = накопленный итог «{column}»", out=p["out"], column=p["column"])
            + (_(" внутри {x}", x=_q(p["by"])) if p.get("by") else "")
        ),
    )
)

register(
    OpSpec(
        name="rolling_mean",
        title="Скользящее среднее",
        kind=TRANSFORM,
        group="Время",
        params={
            "column": ("столбец", True),
            "out": ("новый столбец", True),
            "window": ("окно (число строк)", True),
            "order_by": ("порядок", True),
            "by": ("группы", False),
        },
        requires=lambda p: {0: [p["column"]] + _l(p["order_by"]) + _l(p.get("by"))},
        describe=lambda p: _(
            "«{out}» = скользящее среднее «{column}» за {window} периода(ов)",
            out=p["out"],
            column=p["column"],
            window=p["window"],
        ),
    )
)

register(
    OpSpec(
        name="resample_period",
        title="Смена периодичности",
        kind=TRANSFORM,
        group="Время",
        params={
            "date": ("столбец даты", True),
            "aggs": ("{новый столбец: [столбец, функция]}", True),
            "freq": ("M / Q / Y", False),
            "fill": ("ffill_calendar — растянуть на каждый день", False),
            "by": ("группы", False),
            "out_date": ("имя столбца периода", False),
        },
        requires=lambda p: {0: [p["date"]] + [c for c, _ in p["aggs"].values()] + _l(p.get("by"))},
        describe=lambda p: (
            _("Перейти к {x}", x=_FREQ_TEXT[p.get("freq", "M")])
            + (_(" отдельно по {x}", x=_q(p["by"])) if p.get("by") else "")
            + (
                _(" (сначала растянуть ряд на каждый календарный день, перенося последнее значение)")
                if p.get("fill") == "ffill_calendar"
                else ""
            )
            + f": {_aggs_text(p['aggs'])}"
        ),
    )
)

register(
    OpSpec(
        name="spread_to_days",
        title="Растянуть период на дни",
        kind=TRANSFORM,
        group="Время",
        params={"date": ("столбец даты начала периода", True), "freq": ("M / Q / Y — длина периода", False)},
        requires=lambda p: {0: [p["date"]]},
        describe=lambda p: _(
            "Растянуть значения каждого {x} на все его дни (дата — «{date}»)",
            x=_PER_GEN[p.get("freq", "M")],
            date=p["date"],
        ),
    )
)

register(
    OpSpec(
        name="add_period_columns",
        title="Год и месяц из даты",
        kind=TRANSFORM,
        group="Время",
        params={
            "period": ("столбец даты/периода", True),
            "year": ("имя столбца года", False),
            "month": ("имя столбца месяца", False),
            "month_style": ("name — название, number — номер", False),
            "quarter": ("имя столбца квартала (номер 1–4)", False),
        },
        requires=lambda p: {0: [p["period"]]},
        describe=lambda p: (
            _("Добавить ")
            + ", ".join(
                x
                for x in (
                    _("год") if p.get("year", "год") else "",
                    (_("месяц") + (_(" (названием)") if p.get("month_style", "name") == "name" else ""))
                    if p.get("month", "месяц")
                    else "",
                    _("квартал") if p.get("quarter") else "",
                )
                if x
            )
            + _(" из «{period}»", period=p["period"])
        ),
    )
)

register(
    OpSpec(
        name="parse_periods",
        title="Подписи периодов → дата",
        kind=TRANSFORM,
        group="Время",
        params={"column": ("столбец с подписями периодов", True), "out": ("имя столбца даты", True)},
        requires=lambda p: {0: [p["column"]]},
        describe=lambda p: _(
            "Прочитать подписи периодов в «{column}» как даты → «{out}»", column=p["column"], out=p["out"]
        ),
    )
)

register(
    OpSpec(
        name="format_period",
        title="Подпись периода по образцу",
        kind=TRANSFORM,
        group="Время",
        params={
            "period": ("столбец даты периода", True),
            "out": ("имя столбца подписи", True),
            "fmt": (
                "образец: {y} год, {q} квартал, {qr} квартал римской цифрой, {m}/{mm} месяц, {mon}/{Mon} название",
                True,
            ),
        },
        requires=lambda p: {0: [p["period"]]},
        describe=lambda p: _(
            "Подписать период «{period}» по образцу «{fmt}» → «{out}»", period=p["period"], fmt=p["fmt"], out=p["out"]
        ),
    )
)

# ---------------------------------------------------------------------------
# Масштаб, валюта, округление
# ---------------------------------------------------------------------------

register(
    OpSpec(
        name="scale_values",
        title="Пересчёт масштаба",
        kind=TRANSFORM,
        group="Масштаб",
        params={"columns": ("столбцы", True), "factor": ("множитель", True)},
        requires=lambda p: {0: _l(p["columns"])},
        describe=lambda p: _("Умножить {x} на {factor}", x=_q(p["columns"]), factor=p["factor"]),
    )
)

register(
    OpSpec(
        name="split_multiplier_columns",
        title="Множители в шапке («10 BEF»)",
        kind=TRANSFORM,
        group="Масштаб",
        params={"columns": ("столбцы (по умолчанию все вида «10 XXX»)", False)},
        describe=lambda p: _("Привести курсы к одной единице валюты: «10 BEF» → «BEF», значения ÷ 10"),
    )
)

register(
    OpSpec(
        name="convert_currency",
        title="Пересчёт по курсу",
        kind=TRANSFORM,
        n_inputs=2,
        group="Масштаб",
        params={
            "on": ("столбцы соединения с таблицей курсов", True),
            "columns": ("что пересчитать", True),
            "rate_col": ("столбец курса во второй таблице", True),
            "how": ("divide / multiply", False),
        },
        func="convert_by_rate",
        requires=lambda p: {0: _l(p["on"]) + _l(p["columns"]), 1: _l(p["on"]) + [p["rate_col"]]},
        describe=lambda p: (
            _("Разделить {columns} на курс «{rate_col}»", columns=_q(p["columns"]), rate_col=p["rate_col"])
            if p.get("how", "divide") == "divide"
            else _("Умножить {columns} на курс «{rate_col}»", columns=_q(p["columns"]), rate_col=p["rate_col"])
        ),
    )
)

register(
    OpSpec(
        name="replace_values",
        title="Замена написаний",
        kind=TRANSFORM,
        group="Строки",
        params={"column": ("столбец", True), "mapping": ("{как в источнике: как в результате}", True)},
        requires=lambda p: {0: [p["column"]]},
        describe=lambda p: (
            _("В «{column}» заменить написания: ", column=p["column"])
            + ", ".join(f"«{a}» → «{b}»" for a, b in list(p["mapping"].items())[:5])
            + (" …" if len(p["mapping"]) > 5 else "")
        ),
    )
)

register(
    OpSpec(
        name="blank_zero_rows",
        title="Нули вместо данных → пусто",
        kind=TRANSFORM,
        group="Строки",
        params={"columns": ("столбцы-показатели", True)},
        requires=lambda p: {0: _l(p["columns"])},
        describe=lambda p: _("Строки, где во всех {x} стоит 0, считать «нет данных» (пусто)", x=_q(p["columns"])),
    )
)

register(
    OpSpec(
        name="round_values",
        title="Округление",
        kind=TRANSFORM,
        group="Масштаб",
        params={
            "columns": ("столбцы", True),
            "digits": ("знаков после запятой", True),
            "mode": ("half_even (по умолчанию), half_up (как в Excel) или binary (как round() в Python)", False),
        },
        requires=lambda p: {0: _l(p["columns"])},
        describe=lambda p: (
            _("Округлить {x} до {digits} знаков", x=_q(p["columns"]), digits=p["digits"])
            + (_(" (половину — вверх, как в Excel)") if p.get("mode") == "half_up" else "")
        ),
    )
)

# ---------------------------------------------------------------------------
# Исключения
# ---------------------------------------------------------------------------

register(
    OpSpec(
        name="set_values",
        title="Ручные значения (исключения)",
        kind=TRANSFORM,
        group="Исключения",
        params={
            "keys": ("столбцы, по которым находится строка", True),
            "values": ("[{'key': [...], 'column': ..., 'value': ..., 'note': ...}]", True),
        },
        requires=lambda p: {0: _l(p["keys"]) + list(dict.fromkeys(v["column"] for v in p["values"]))},
        describe=lambda p: _(
            "Подставить ручные значения ({n}), которые не воспроизводятся из источников; строки помечаются «_ручное_значение»",
            n=len(p["values"]),
        ),
    )
)

# ---------------------------------------------------------------------------
# Формулы и итоги
# ---------------------------------------------------------------------------


def _expr_text(expr: str) -> str:
    import re as _re

    return _re.sub(r"\{([^{}]+)\}", lambda m: f"«{m.group(1)}»", expr)


register(
    OpSpec(
        name="formula_column",
        title="Столбец по формуле",
        kind=TRANSFORM,
        group="Вычисления",
        params={
            "out": ("новый столбец", True),
            "expr": ("формула: {столбец}, + - * /, ROUND, ABS, SUM, AVERAGE, MIN, MAX", True),
        },
        func="eval_formula",
        requires=lambda p: {0: __import__("re").findall(r"\{([^{}]+)\}", p["expr"])},
        describe=lambda p: f"«{p['out']}» = {_expr_text(p['expr'])}",
    )
)

register(
    OpSpec(
        name="add_totals",
        title="Итоговые строки",
        kind=TRANSFORM,
        group="Форма",
        params={
            "label_col": ("столбец для подписи итога", True),
            "label": ("подпись (например, «Итого»)", True),
            "funcs": ("{столбец: sum/mean/min/max/median}", True),
            "by": ("подытог по группам этого столбца", False),
            "position": ("bottom — после строк, top — перед ними", False),
        },
        requires=lambda p: {0: [p["label_col"]] + list(p["funcs"]) + ([p["by"]] if p.get("by") else [])},
        describe=lambda p: (
            _("Добавить ")
            + (
                _("подытог «{label}» по каждому значению «{by}»", label=p["label"], by=p["by"])
                if p.get("by")
                else _("итоговую строку «{label}»", label=p["label"])
            )
            + ": "
            + ", ".join(f"«{c}» — {_AGG_TEXT.get(f, f)}" for c, f in p["funcs"].items())
        ),
    )
)


# ---------------------------------------------------------------------------
# Пользовательский словарь: dictionary/*.py (см. madexcels/dictionary.py)
# ---------------------------------------------------------------------------


def _load_user_dictionary() -> None:
    """Подключить операции пользователя из dictionary/*.py.

    Точка расширения: реестр подгружает словарь, а словарь регистрирует операции
    в реестре — поэтому импорт здесь внутри функции (иначе импорт по кругу).
    """
    from ..dictionary import load_dictionary  # точка расширения: см. ARCHITECTURE.md, «Слои»

    load_dictionary()


_load_user_dictionary()
