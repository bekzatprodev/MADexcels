"""Пользовательский словарь операций: папка dictionary/ в корне проекта.

Каждый файл dictionary/*.py — один паттерн: обычная функция и над ней
описание `@operation(...)`. Больше ничего править не нужно: при запуске
программа сама
- регистрирует операцию (её видно в `python -m madexcels ops -v`,
  её можно ставить в сценарии);
- копирует функцию в сгенерированные скрипты;
- предлагает её в переборе (A*), если у описания есть `propose`;
- проверяет пример «было → стало» (`python -m madexcels dictionary`).

Пример файла dictionary/sum_columns.py:

    from madexcels.dictionary import operation

    @operation(
        title="Сумма столбцов строки",
        params={"columns": "какие столбцы сложить", "out": "имя нового столбца"},
        describe="Сложить {columns} в каждой строке → «{out}»",
        column_params=["columns"],
        example=dict(table={"a": [1, 2], "b": [10, None]},
                     params={"columns": ["a", "b"], "out": "s"},
                     expect={"s": [11, 2]}),
    )
    def sum_columns(df, columns, out):
        res = df.copy()
        res[out] = res[list(columns)].sum(axis=1, min_count=1)
        return res

Правило для функции: она самостоятельна. Внутри доступны pd, np, re, datetime,
date, Path и функции runtime.py, перечисленные в `uses`; всё остальное
импортируйте внутри самой функции — она целиком копируется в скрипт.
"""

from __future__ import annotations

import importlib.util
import inspect
import re
import sys
import textwrap
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from . import knowledge
from .config import dictionary_folder
from .i18n import _
from .model import Scenario, Step
from .ops import runtime as rt

GROUP = "Словарь"


@dataclass
class Plugin:
    name: str
    func: Callable
    file: str
    title: str
    params: dict[str, tuple[str, bool]]
    describe: str | Callable | None
    group: str
    cost: float
    inputs: int | str
    uses: list[str]
    column_params: list[str]
    example: dict | None
    proposer: Callable | None = None
    source: str = ""

    # декоратор для правила перебора: @my_op.propose
    def propose(self, fn: Callable) -> Callable:
        self.proposer = fn
        return fn


PLUGINS: dict[str, Plugin] = {}
LOAD_ERRORS: list[str] = []
_loaded_from: set[str] = set()


def _function_source(fn: Callable) -> str:
    """Текст функции без декораторов над ней."""
    src = textwrap.dedent(inspect.getsource(fn))
    lines = src.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("def "):
            return "\n".join(lines[i:]).rstrip()
    return src.rstrip()


def operation(
    title: str,
    params: dict[str, str] | None = None,
    describe: str | Callable | None = None,
    group: str = GROUP,
    cost: float = 1.2,
    inputs: int | str = 1,
    uses: list[str] | None = None,
    column_params: list[str] | None = None,
    example: dict | None = None,
):
    """Описание операции для словаря. Возвращает объект Plugin (у него есть .propose)."""

    def wrap(fn: Callable) -> Plugin:
        sig = inspect.signature(fn)
        names = list(sig.parameters)
        n_in = inputs if isinstance(inputs, int) else 1
        own = names[n_in:]
        desc = params or {}
        unknown = set(desc) - set(own)
        if unknown:
            raise ValueError(_("в params есть {x}, а у функции таких аргументов нет", x=", ".join(sorted(unknown))))
        p = {n: (desc.get(n, n), sig.parameters[n].default is inspect.Parameter.empty) for n in own}
        pl = Plugin(
            fn.__name__,
            fn,
            inspect.getsourcefile(fn) or "",
            title,
            p,
            describe,
            group,
            max(1.0, float(cost)),
            inputs,
            list(uses or []),
            list(column_params or []),
            example,
        )
        pl.source = _function_source(fn)
        _pending.append(pl)
        return pl

    return wrap


_pending: list[Plugin] = []


# ---------------------------------------------------------------------------
# Подключение к программе
# ---------------------------------------------------------------------------


def _q(v: Any) -> str:
    if isinstance(v, (list, tuple)):
        return ", ".join(f"«{x}»" for x in v)
    if isinstance(v, dict) and set(v) == {"$param"}:
        return v["$param"]
    return str(v)


def _describer(pl: Plugin) -> Callable[[dict], str]:
    def d(p: dict) -> str:
        if callable(pl.describe):
            return pl.describe(p)
        if isinstance(pl.describe, str):
            vals = {k: _q(p.get(k, "")) for k in pl.params}
            return pl.describe.format(**vals)
        return pl.title

    return d


def _install(pl: Plugin) -> None:
    from .ops import registry  # точка расширения: см. ARCHITECTURE.md, «Слои»

    if pl.name in registry.REGISTRY or (
        hasattr(rt, pl.name) and not getattr(getattr(rt, pl.name), "_madexcels_plugin", False)
    ):
        raise ValueError(
            _("имя «{name}» уже занято встроенной операцией или функцией — переименуйте функцию", name=pl.name)
        )
    for u in pl.uses:
        if not hasattr(rt, u):
            raise ValueError(_("в uses указано «{u}», такой функции в runtime.py нет", u=u))

    cols = pl.column_params

    def requires(p: dict, cols=cols) -> dict[int, list[str]]:
        out: list[str] = []
        for c in cols:
            v = p.get(c)
            if isinstance(v, str):
                out.append(v)
            elif isinstance(v, (list, tuple)):
                out += [x for x in v if isinstance(x, str)]
        return {0: out} if out else {}

    fn = pl.func
    fn._madexcels_plugin = True
    setattr(rt, pl.name, fn)
    rt.HELPER_DEPS[pl.name] = list(pl.uses)
    registry.register(
        registry.OpSpec(
            name=pl.name,
            title=pl.title,
            kind=registry.TRANSFORM,
            params=pl.params,
            describe=_describer(pl),
            n_inputs=pl.inputs,
            requires=requires,
            group=pl.group,
        )
    )
    PLUGINS[pl.name] = pl


def default_folder() -> Path:
    return dictionary_folder()


def load_dictionary(folder: str | Path | None = None) -> list[str]:
    """Подключить все dictionary/*.py. Ошибки не останавливают программу, а копятся в LOAD_ERRORS."""
    folder = Path(folder) if folder else default_folder()
    key = str(folder.resolve()) if folder.exists() else str(folder)
    if key in _loaded_from or not folder.is_dir():
        return []

    if folder == default_folder() or (folder / knowledge.FILE_NAME).exists():
        knowledge.load(folder)
    _loaded_from.add(key)
    added = []
    for path in sorted(folder.glob("*.py")):
        if path.name.startswith("_"):
            continue
        _pending.clear()
        mod_name = "madexcels_dictionary_" + re.sub(r"\W", "_", path.stem)
        try:
            spec = importlib.util.spec_from_file_location(mod_name, path)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
            if not _pending:
                LOAD_ERRORS.append(_("{name}: нет ни одной функции с @operation(...)", name=path.name))
            for pl in list(_pending):
                _install(pl)
                added.append(pl.name)
        except Exception as e:  # noqa: BLE001
            LOAD_ERRORS.append(f"{path.name}: {type(e).__name__}: {e}")
        finally:
            _pending.clear()
    return added


# ---------------------------------------------------------------------------
# Самопроверка: пример «было → стало»
# ---------------------------------------------------------------------------


def check_example(pl: Plugin) -> tuple[bool, str]:
    """Выполнить пример через тот же путь, что и сценарий (шаг → вызов функции), и сравнить с ожидаемым."""
    if not pl.example:
        return True, _("примера нет — добавьте example=dict(table=..., params=..., expect=...)")
    from .ops.engine import ScenarioError, run_scenario  # точка расширения: см. ARCHITECTURE.md, «Слои»

    ex = pl.example
    tables = ex.get("tables") or {"t": ex["table"]}
    frames = {k: pd.DataFrame(v) for k, v in tables.items()}
    step = Step(pl.name, "res", list(frames), dict(ex.get("params", {})))
    try:
        got = run_scenario(Scenario(name="example", steps=[step]), ".", tables=frames).result
    except ScenarioError as e:
        return False, str(e)
    for col, exp in ex.get("expect", {}).items():
        if col not in got.columns:
            return False, _("в результате нет столбца «{col}»", col=col)
        g, e = got[col].tolist(), list(exp)
        if len(g) != len(e):
            return False, _("«{col}»: строк {n}, ожидалось {n2}", col=col, n=len(g), n2=len(e))
        for i, (a, b) in enumerate(zip(g, e)):
            na, nb = (
                pd.isna(a) if not isinstance(a, (list, dict)) else False,
                b is None or (isinstance(b, float) and b != b),
            )
            if na and nb:
                continue
            if isinstance(b, (int, float)) and not isinstance(b, bool) and isinstance(a, (int, float, np.number)):
                if not np.isclose(float(a), float(b), rtol=1e-9, atol=1e-12):
                    return False, _("«{col}», строка {x}: получилось {a}, ожидалось {b}", col=col, x=i + 1, a=a, b=b)
            elif a != b:
                return False, _("«{col}», строка {x}: получилось {a!r}, ожидалось {b!r}", col=col, x=i + 1, a=a, b=b)
    return True, _("пример выполняется верно")


# ---------------------------------------------------------------------------
# Перебор: что видит правило propose
# ---------------------------------------------------------------------------


@dataclass
class Context:
    """Что знает правило перебора о текущей таблице и эталоне.

    table            — текущая промежуточная таблица (pandas);
    numeric_columns, text_columns, date_columns — её столбцы по типу;
    target_columns   — названия показателей эталона;
    missing          — показатели эталона, которые ещё не найдены;
    granularity      — периодичность строк эталона: 'day' / 'month' / 'year' / '';
    aligned          — строки эталона однозначно находятся в таблице;
    fits(series)     — даёт ли этот ряд (столбец-кандидат) значения одного из ненайденных
                       показателей на строках эталона (точно, после округления или масштаба).
    """

    table: pd.DataFrame
    numeric_columns: list[str]
    text_columns: list[str]
    date_columns: list[str]
    target_columns: list[str]
    missing: list[str]
    granularity: str
    aligned: bool
    _fits: Callable[[pd.Series], bool] = field(repr=False, default=lambda s: False)

    def fits(self, series: pd.Series) -> bool:
        try:
            return bool(self._fits(series))
        except Exception:  # noqa: BLE001
            return False
