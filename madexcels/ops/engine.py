"""Выполнение сценария по шагам.

Каждый шаг превращается в строку-вызов функции runtime.py (registry.render) и выполняется в общем
пространстве имён, где есть pandas, numpy, функции runtime.py и параметры
сценария. Этот же код попадает в сгенерированный скрипт, поэтому
программа и скрипт дают одинаковый результат.

Перед каждым шагом проверяется: заданы ли обязательные параметры, есть ли
входные таблицы и нужные в них столбцы. Ошибки объясняются по-русски.
"""

from __future__ import annotations

import inspect
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from ..i18n import _, translate
from ..model import Scenario, Step
from . import registry
from . import runtime as rt


class ScenarioError(Exception):
    def __init__(self, step_no: int, step: Step | None, message: str):
        self.step_no = step_no
        self.step = step
        prefix = _("Шаг {step_no} ({op} → {output}): ", step_no=step_no, op=step.op, output=step.output) if step else ""
        super().__init__(prefix + message)


@dataclass
class StepResult:
    no: int
    step: Step
    description: str
    code: str
    table: pd.DataFrame
    seconds: float
    issues: list[str] = field(default_factory=list)


@dataclass
class RunResult:
    scenario: Scenario
    steps: list[StepResult]
    tables: dict[str, pd.DataFrame]

    @property
    def result(self) -> pd.DataFrame:
        return self.tables[self.scenario.result_name]

    @property
    def issues(self) -> list[str]:
        return [_("шаг {no}: {i}", no=s.no, i=i) for s in self.steps for i in s.issues]


def runtime_namespace() -> dict:
    """pandas, numpy и все функции/константы runtime.py."""
    ns: dict = {"pd": pd, "np": np, "Path": Path}
    for name, obj in vars(rt).items():
        if name.startswith("__"):
            continue
        if inspect.isfunction(obj) and (obj.__module__ == rt.__name__ or getattr(obj, "_madexcels_plugin", False)):
            ns[name] = obj
        elif name.isupper():
            ns[name] = obj
    return ns


def param_values(scenario: Scenario, base_dir: str | Path) -> dict:
    base = Path(base_dir)
    out = {"BASE": base}
    for name, e in scenario.param_entries().items():
        out[name] = base / e["value"] if e["kind"] == "path" else e["value"]
    return out


def describe_step(step: Step) -> str:
    spec = registry.get(step.op)
    try:
        return spec.describe(step.params)
    except Exception:  # описание не должно ломать выполнение
        return translate(spec.title)


def step_code(step: Step) -> str:
    spec = registry.get(step.op)
    return registry.render(spec, step.params, step.inputs, step.output)


def validate_step(no: int, step: Step, ns: dict) -> None:
    spec = registry.get(step.op)
    if not step.output.isidentifier():
        raise ScenarioError(
            no,
            step,
            _("имя результата «{output}» должно быть именем переменной (латиница, цифры, _)", output=step.output),
        )
    errs = registry.check_params(spec, step.params)
    if errs:
        raise ScenarioError(no, step, "; ".join(errs))
    n = spec.n_inputs
    if n == "many":
        if len(step.inputs) < 1:
            raise ScenarioError(no, step, _("нужна хотя бы одна входная таблица"))
    elif len(step.inputs) != n:
        raise ScenarioError(no, step, _("нужно входных таблиц: {n}, указано: {n2}", n=n, n2=len(step.inputs)))
    for name in step.inputs:
        if not isinstance(ns.get(name), pd.DataFrame):
            raise ScenarioError(
                no, step, _("нет входной таблицы «{name}» (её должен создать один из предыдущих шагов)", name=name)
            )
    for idx, cols in spec.requires(step.params).items():
        if idx >= len(step.inputs):
            continue
        df = ns[step.inputs[idx]]
        missing = [c for c in cols if c not in df.columns]
        if missing:
            raise ScenarioError(
                no,
                step,
                _(
                    "в таблице «{x}» нет столбцов {x2}. Есть: {x3}",
                    x=step.inputs[idx],
                    x2=", ".join(f"«{c}»" for c in missing),
                    x3=", ".join(f"«{c}»" for c in df.columns),
                ),
            )


def run_scenario(
    scenario: Scenario,
    base_dir: str | Path,
    tables: dict[str, pd.DataFrame] | None = None,
    stop_after: int | None = None,
) -> RunResult:
    """Выполнить шаги сценария. `tables` — готовые входные таблицы (для проверок и тестов)."""
    ns = runtime_namespace()
    ns.update(param_values(scenario, base_dir))
    if tables:
        ns.update(tables)
    results: list[StepResult] = []
    produced: dict[str, pd.DataFrame] = dict(tables or {})
    for i, step in enumerate(scenario.steps, start=1):
        if stop_after is not None and i > stop_after:
            break
        validate_step(i, step, ns)
        code = step_code(step)
        t0 = time.perf_counter()
        try:
            exec(compile(code, f"<шаг {i}: {step.op}>", "exec"), ns)
        except ScenarioError:
            raise
        except Exception as e:
            raise ScenarioError(
                i, step, _("{name__}: {e}\nКод шага:\n{code}", name__=type(e).__name__, e=e, code=code)
            ) from e
        out = ns.get(step.output)
        if not isinstance(out, pd.DataFrame):
            raise ScenarioError(i, step, _("шаг не вернул таблицу"))
        produced[step.output] = out
        # замечания чтения (attrs["issues"]) берём только у шагов чтения: pandas
        # переносит attrs в производные таблицы, и иначе они бы повторялись
        issues = list(out.attrs.get("issues", [])) if registry.get(step.op).kind == registry.LOAD else []
        results.append(StepResult(i, step, describe_step(step), code, out, time.perf_counter() - t0, issues))
    return RunResult(scenario, results, produced)
