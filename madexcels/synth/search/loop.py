"""Сам поиск A*: очередь состояний, отсечение повторов, проверка решений на всех примерах."""

from __future__ import annotations

import heapq
import itertools
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from ...config import DEFAULTS as TH
from ...dictionary import PLUGINS
from ...i18n import _
from ...model import Scenario, Step, period_start
from ...ops import registry
from ...ops.engine import ScenarioError, describe_step, run_scenario
from ...verify import verify_scenario
from ..finalize import finalize
from ..sources import param_name, plan_labeled, plan_sources
from ..types import Draft
from .actions import actions
from .evaluate import State, evaluate
from .finish import finish_steps
from .spec import Spec, make_spec


def is_load(step: Step) -> bool:
    """Шаг чтения файлов (load_sheets, extract_labeled, …) — в число операций цепочки не входит."""
    return registry.get(step.op).kind == registry.LOAD


COST = {
    "spread_to_days": 1.2,
    "filter_rows": 1.0,
    "concat_tables": 1.0,
    "group_aggregate": 1.2,
    "resample_period": 1.2,
    "pivot_wide": 1.3,
    "unpivot": 1.3,
    "calc_column": 1.1,
    "share_of_total": 1.1,
    "time_shift": 1.2,
    "cumulative_sum": 1.2,
    "rolling_mean": 1.3,
    "join_tables": 1.5,
}


def _cost(op: str) -> float:
    if op in COST:
        return COST[op]

    return PLUGINS[op].cost if op in PLUGINS else 1.5


@dataclass
class SearchResult:
    solutions: list = field(default_factory=list)  # Draft, проверенные на всех примерах
    best_partial: State | None = None
    expanded: int = 0
    generated: int = 0
    seconds: float = 0.0
    stop_reason: str = ""
    rejected: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def partial_text(self, spec: Spec) -> str:
        st = self.best_partial
        if st is None:
            return _("ничего похожего не найдено")
        found = [f"«{m}» ← «{mm.col}» ({mm.coverage:.0%})" for m, mm in st.ev.measures.items()]
        steps = "; ".join(describe_step(s) for s in st.steps if not is_load(s))
        return (
            _("лучшее частичное совпадение: строки эталона найдены на {cover:.0%}", cover=st.ev.al.cover)
            + ("" if st.ev.al.unique else _(" (есть повторы)"))
            + _("; показатели: ")
            + (", ".join(found) or "нет")
            + (_("; шаги: {steps}", steps=steps) if steps else "")
        )


def _hash(df: pd.DataFrame) -> int:
    try:
        return hash((tuple(map(str, df.columns)), int(pd.util.hash_pandas_object(df, index=False).sum())))
    except Exception:
        return id(df)


def _run_step(step: Step, tables: dict[str, pd.DataFrame], root: Path) -> pd.DataFrame:
    sc = Scenario(name="probe", steps=[step])
    return run_scenario(sc, root, tables={k: v for k, v in tables.items() if k in step.inputs}).result


def search(
    report,
    root: str | Path,
    time_limit: float = TH.search_time_limit_s,
    max_depth: int = TH.max_chain_length,
    max_states: int = TH.search_max_states,
    max_solutions: int = TH.search_max_solutions,
) -> SearchResult:

    root = Path(root)
    res = SearchResult()
    t0 = time.perf_counter()
    spec = make_spec(report.target)
    if not spec.measures:
        res.stop_reason = _("в эталоне нет числовых столбцов")
        return res

    plans, notes = plan_sources(report.parsed, report.sources, hints=spec.measures)
    labeled = plan_labeled(report)
    if labeled is None:
        res.notes += notes
    if not plans and labeled is None:
        res.stop_reason = _("нет источников в виде обычных таблиц")
        return res
    params = {
        param_name(f): {"value": rel, "kind": "path", "comment": _("сырой файл {f}", f=f)}
        for f, rel in report.sources.items()
    }
    if spec.has_period:
        first = next((p for p in report.target.periods if p), "")
        params["PERIOD_FROM"] = {
            "value": period_start(first),
            "kind": "value",
            "comment": _("с какого периода строить таблицу"),
        }
    params["OUTPUT"] = {
        "value": f"output/{report.task.name}.xlsx",
        "kind": "path",
        "comment": _("куда сохранить результат"),
    }

    base: dict[str, pd.DataFrame] = {}
    load_step: dict[str, Step] = {}
    for p in plans:
        try:
            base[p.step.output] = run_scenario(Scenario(name="load", params=params, steps=[p.step]), root).result
            load_step[p.step.output] = [p.step]
        except ScenarioError as e:
            res.notes.append(_("{file}: не читается ({e})", file=p.file, e=e))

    if labeled is not None:  # бюллетень: значения по подписям (правило из сопоставления)
        steps, out = labeled
        try:
            base[out] = run_scenario(Scenario(name="load", params=params, steps=steps, result=out), root).result
            load_step[out] = steps
        except ScenarioError as e:
            res.notes.append(_("значения по подписям не читаются ({e})", e=e))

    counter = itertools.count()
    heap: list = []
    seen: dict = {}  # хеш таблицы → самая дешёвая известная стоимость пути
    for name, df in base.items():
        st = State(name, df, list(load_step[name]), 0.0, evaluate(df, spec), 0, {name})
        heapq.heappush(heap, (st.f, -st.ev.score, next(counter), st))
        seen[_hash(df)] = 0.0
        res.best_partial = (
            st if res.best_partial is None or st.ev.score > res.best_partial.ev.score else res.best_partial
        )

    best_cost = None
    solution_sigs: set = set()
    names = itertools.count(1)
    while heap:
        if time.perf_counter() - t0 > time_limit:
            res.stop_reason = _("превышено время ({time_limit:.0f} с)", time_limit=time_limit)
            break
        if res.expanded >= max_states:
            res.stop_reason = _("просмотрено {max_states} состояний", max_states=max_states)
            break
        f, _h, _n, st = heapq.heappop(heap)
        if best_cost is not None and f > best_cost + 1e-9:
            break
        if st.ev.goal:
            fin = finish_steps(st, spec)
            steps = _prune_loads(_prune_aggs(list(st.steps) + fin))[: len(st.steps)]
            sc = Scenario(
                name=report.task.name,
                title=report.task.title or report.task.name,
                params=dict(params),
                steps=steps + fin,
                result="result",
            )

            sc = finalize(sc, report)
            rep = verify_scenario(sc, report.task, root, targets={report.example_no: report.etalon})
            label = "; ".join(describe_step(s) for s in steps if not is_load(s)) or _("без преобразований")
            sig = tuple(
                sorted(
                    (s.op, json.dumps(s.params, sort_keys=True, ensure_ascii=False, default=str))
                    for s in steps
                    if not is_load(s)
                )
            )
            if sig in solution_sigs:
                continue
            if rep.ok:
                solution_sigs.add(sig)
                d = Draft(sc, _("перебор (A*): {x} операц.", x=sum(not is_load(s) for s in steps)))
                d.verify = rep
                d.comparison = rep.checks[report.example_no].comparison
                res.solutions.append(d)
                best_cost = st.g if best_cost is None else best_cost
                if len(res.solutions) >= max_solutions:
                    res.stop_reason = _("найдено достаточно решений")
                    break
            else:
                bad = "; ".join(
                    _("пример {x}: {x2}", x=c.example_no + 1, x2=c.error or c.comparison.summary())
                    for c in rep.checks
                    if not c.ok
                )
                res.rejected.append(_("цепочка «{label}» отвергнута — {bad}", label=label, bad=bad))
            continue
        if st.depth >= max_depth:
            continue
        res.expanded += 1
        for step, why in actions(st, spec, base, {}):
            out = f"s{next(names)}"
            step.output = out
            step.comment = why
            tables = {st.name: st.df, **{k: v for k, v in base.items() if k in step.inputs}}
            try:
                df = _run_step(step, tables, root)
            except (ScenarioError, Exception):
                continue
            if df is None or len(df) == 0 or len(df) > 2_000_000:
                continue
            h = _hash(df)
            g_new = st.g + _cost(step.op)
            if h in seen and seen[h] <= g_new + 1e-12:
                continue
            seen[h] = g_new
            used = set(st.sources_used) | {i for i in step.inputs if i in base}
            new_steps = (
                list(st.steps)
                + [x for i in step.inputs if i in base and i not in st.sources_used for x in load_step[i]]
                + [step]
            )
            ns = State(out, df, new_steps, g_new, evaluate(df, spec), st.depth + 1, used)
            res.generated += 1
            if ns.ev.score > (res.best_partial.ev.score if res.best_partial else -1):
                res.best_partial = ns
            heapq.heappush(heap, (ns.f, -ns.ev.score, next(counter), ns))
    else:
        if not res.stop_reason:
            res.stop_reason = _("все варианты просмотрены")
    res.seconds = time.perf_counter() - t0
    if not res.stop_reason:
        res.stop_reason = _("найдено решение") if res.solutions else _("все варианты просмотрены")
    return res


def _prune_loads(steps: list[Step]) -> list[Step]:
    """В шагах чтения оставить только столбцы, которые нужны дальше (и даты).

    Лишние столбцы источника делают сценарий хрупким: если такой столбец
    исчезнет из файла, запуск остановится, хотя на результат это не влияет."""
    import copy

    steps = copy.deepcopy(steps)
    for i, s in enumerate(steps):
        if s.op != "load_sheets":
            continue
        later = json.dumps([x.params for x in steps[i + 1 :]], ensure_ascii=False)
        dates = set(s.params.get("dates", []))
        keep = {
            src: dst
            for src, dst in s.params["columns"].items()
            if dst in dates or json.dumps(dst, ensure_ascii=False) in later
        }
        if keep:
            s.params["columns"] = keep
    return steps


def _prune_aggs(steps: list[Step]) -> list[Step]:
    """В группировке и смене периодичности оставить только нужные дальше итоги.

    Нужность определяется по тексту параметров последующих шагов — простая и
    надёжная проверка без выполнения."""
    import copy
    import json

    steps = copy.deepcopy(steps)
    for i, s in enumerate(steps):
        if s.op in ("group_aggregate", "resample_period"):
            later = json.dumps([x.params for x in steps[i + 1 :]], ensure_ascii=False)
            keep = {k: v for k, v in s.params["aggs"].items() if json.dumps(k, ensure_ascii=False) in later}
            if keep:
                s.params["aggs"] = keep
    return steps
