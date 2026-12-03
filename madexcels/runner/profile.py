"""Профиль структуры источников — «как выглядели данные, когда сценарий проверили».

Строится по результатам шагов чтения сценария (load_sheets, extract_labeled, ...):
для каждой прочитанной таблицы запоминаются столбцы и их виды, доля пропусков,
категории (блоки, валюты, регионы), листы, диапазон и периодичность периодов,
полнота сетки «период × категория» и замечания чтения.

Профиль хранится рядом со сценарием: scenarios/<имя>.baseline.json.
Перед запуском на новых файлах строится такой же профиль и сравнивается с ним.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pandas as pd

from ..config import DEFAULTS as TH
from ..model import Scenario
from ..names import COL_CELL, COL_SHEET, is_service
from ..ops import registry
from ..ops.engine import run_scenario

SERVICE_TEXT = {COL_SHEET, COL_CELL}
MAX_CATEGORIES = TH.max_categories


def load_steps_only(scenario: Scenario) -> Scenario:
    import copy

    sc = copy.deepcopy(scenario)
    sc.steps = [s for s in sc.steps if registry.get(s.op).kind == registry.LOAD]
    sc.result = sc.steps[-1].output if sc.steps else ""
    return sc


def _kind(s: pd.Series) -> str:
    if pd.api.types.is_bool_dtype(s):
        return "bool"
    if pd.api.types.is_datetime64_any_dtype(s):
        return "date"
    if pd.api.types.is_numeric_dtype(s):
        return "number"
    return "text"


def _freq(d: pd.Series) -> str:
    u = pd.Series(pd.to_datetime(d.dropna().unique())).sort_values()
    if len(u) < 3:
        return ""
    med = u.diff().dropna().dt.days.median()
    if med <= 1.5:
        return "D"
    if med <= 8:
        return "W"
    if med <= 32:
        return "M"
    if med <= 93:
        return "Q"
    return "Y"


def period_column(df: pd.DataFrame) -> str | None:
    for c in ("период", "дата"):
        if c in df.columns and _kind(df[c]) == "date":
            return c
    for c in df.columns:
        if not is_service(c) and _kind(df[c]) == "date":
            return c
    return None


def profile_table(df: pd.DataFrame, issues: list[str] | None = None) -> dict:
    cols = {}
    cats = []
    for c in df.columns:
        s = df[c]
        k = _kind(s)
        info: dict = {"kind": k, "na_share": round(float(s.isna().mean()), 4) if len(s) else 0.0}
        if k == "number" and s.notna().any():
            info.update(min=float(s.min()), max=float(s.max()))
        if k == "text" and c not in SERVICE_TEXT:
            u = s.dropna().astype(str).unique().tolist()
            if 0 < len(u) <= MAX_CATEGORIES:
                info["categories"] = sorted(u)
                cats.append(c)
        cols[str(c)] = info
    prof = {"rows": int(len(df)), "columns": cols, "issues": list(issues or [])}
    if COL_SHEET in df.columns:
        prof["sheets"] = list(dict.fromkeys(df[COL_SHEET].astype(str)))
    pc = period_column(df)
    if pc:
        d = pd.to_datetime(df[pc])
        f = _freq(d)
        prof["periods"] = {
            "column": pc,
            "min": str(d.min().date()) if d.notna().any() else None,
            "max": str(d.max().date()) if d.notna().any() else None,
            "freq": f,
            "na": int(d.isna().sum()),
        }
        if f in ("M", "Q", "Y") and d.notna().any():
            per = d.dropna().dt.to_period(f)
            full = pd.period_range(per.min(), per.max(), freq=f)
            prof["periods"]["gaps"] = [str(p) for p in full.difference(pd.PeriodIndex(per.unique()))]
        if cats:
            c = cats[0]
            per = d.dt.to_period(f if f in ("M", "Q", "Y") else "D")
            grid = pd.crosstab(per, df[c]) > 0
            missing = [(str(p), str(cat)) for p in grid.index for cat in grid.columns if not grid.loc[p, cat]]
            prof["grid"] = {"category": c, "missing": missing[:200], "n_missing": len(missing)}
    return prof


def build_profile(scenario: Scenario, root: str | Path) -> dict:
    """Выполнить только шаги чтения сценария и описать прочитанные таблицы."""
    sc = load_steps_only(scenario)
    rr = run_scenario(sc, root)
    files = {}
    for k, e in scenario.param_entries().items():
        if e["kind"] == "path" and k != "OUTPUT":
            files[k] = str(e["value"])
    loads = {}
    for r in rr.steps:
        fp = r.step.params.get("file")
        loads[r.step.output] = {
            "op": r.step.op,
            "file_param": fp.get("$param") if isinstance(fp, dict) else None,
            **profile_table(r.table, r.issues),
        }
    return {
        "scenario": scenario.name,
        "version": scenario.version,
        "created": datetime.now().isoformat(timespec="seconds"),
        "files": files,
        "loads": loads,
    }


def baseline_path(scenarios_dir: str | Path, name: str) -> Path:
    return Path(scenarios_dir) / f"{name}.baseline.json"


def save_baseline(scenario: Scenario, root: str | Path, scenarios_dir: str | Path | None = None) -> Path:
    prof = build_profile(scenario, root)
    p = baseline_path(scenarios_dir or Path(root) / "scenarios", scenario.name)
    p.write_text(json.dumps(prof, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return p


def load_baseline(scenarios_dir: str | Path, name: str) -> dict | None:
    p = baseline_path(scenarios_dir, name)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))
