"""Общее для всех страниц: пути проекта, кэш и помощники.

Сопоставление и проверка — долгие операции, поэтому их результат кэшируется
и пересчитывается, только если изменились файлы задачи, эталона, источников,
сценария или «Знаний».
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import numpy as np
import pandas as pd
from flask import abort

from ..config import Settings
from ..i18n import get_language
from ..knowledge import knowledge_path
from ..matcher import match_task
from ..model import Scenario, Task
from ..synth.draft import build_draft
from ..verify import verify_scenario

NAME_RX = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,40}$")  # имя задачи / сценария
DATA_EXT = {".xls", ".xlsx", ".xlsm", ".csv"}


class Cache:
    """Кэш «ключ → (подпись файлов, значение)»; значение пересчитывается, если подпись изменилась."""

    def __init__(self):
        self._d: dict = {}
        self._lock = threading.Lock()

    def get(self, key, signature, build):
        signature = (signature, get_language())  # тексты отчётов — на языке интерфейса
        with self._lock:
            hit = self._d.get(key)
            if hit and hit[0] == signature:
                return hit[1]
        value = build()
        with self._lock:
            self._d[key] = (signature, value)
        return value

    def drop(self, prefix: str):
        with self._lock:
            for k in [k for k in self._d if str(k).startswith(prefix)]:
                del self._d[k]


def mtime(p: Path) -> float:
    return p.stat().st_mtime if p.exists() else 0.0


def fmt(v) -> str:
    """Значение ячейки для показа."""
    if v is None:
        return ""
    if isinstance(v, (bool, np.bool_)):
        return "да" if v else ""
    if isinstance(v, pd.Timestamp):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, (float, np.floating)):
        if np.isnan(v):
            return "—"
        return f"{float(v):.10g}"
    return str(v)


def frame_rows(df: pd.DataFrame, limit: int = 30) -> tuple[list[str], list[list[str]]]:
    cols = [str(c) for c in df.columns]
    rows = [[fmt(v) for v in r] for r in df.head(limit).itertuples(index=False)]
    return cols, rows


class WebState:
    """Настройки проекта, кэш и действия, которые нужны нескольким страницам."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.paths = settings.paths
        self.cache = Cache()

    # -- файлы задач и сценариев (404 для неверного имени — защита от путей вида ../) --

    def task_path(self, name: str) -> Path:
        if not NAME_RX.match(name):
            abort(404)
        p = self.paths.tasks / f"{name}.json"
        if not p.exists():
            abort(404)
        return p

    def scenario_path(self, name: str) -> Path:
        if not NAME_RX.match(name):
            abort(404)
        p = self.paths.scenarios / f"{name}.json"
        if not p.exists():
            abort(404)
        return p

    def files_in(self, folder: Path) -> list[str]:
        if not folder.exists():
            return []
        return sorted(p.name for p in folder.iterdir() if p.suffix.lower() in DATA_EXT and not p.name.startswith("~$"))

    def missing_files(self, task: Task) -> list[str]:
        files = [e.file for e in task.examples] + [s for e in task.examples for s in e.sources]
        return [f for f in dict.fromkeys(files) if not (self.paths.root / f).exists()]

    def task_for_scenario(self, sc: Scenario) -> Task | None:
        for n in (sc.name, sc.name.removesuffix("_manual")):
            f = self.paths.tasks / f"{n}.json"
            if f.exists():
                return Task.load(f)
        return None

    def last_log(self, name: str) -> dict | None:
        logs = sorted(self.paths.logs.glob(f"проверка_{name}_v*.json")) if self.paths.logs.exists() else []
        if not logs:
            return None
        try:
            return json.loads(logs[-1].read_text(encoding="utf-8"))
        except Exception:
            return None

    # -- долгие операции с кэшем --

    def task_signature(self, task: Task, tp: Path) -> tuple:
        root = self.paths.root
        files = (
            [tp]
            + [root / e.file for e in task.examples]
            + [root / s for e in task.examples for s in e.sources]
            + [knowledge_path()]
        )
        return tuple(mtime(f) for f in files)

    def match_and_draft(self, name: str):
        """Сопоставление и черновик сценария для задачи (409 — не хватает файлов)."""
        tp = self.task_path(name)
        task = Task.load(tp)
        if self.missing_files(task):
            abort(409)

        def build():
            rep = match_task(task, self.paths.root, thresholds=self.settings.thresholds)
            return rep, build_draft(rep, self.paths.root)

        return task, self.cache.get(f"match:{name}", self.task_signature(task, tp), build)

    def verify_cached(self, name: str):
        """Сценарий, его задача и отчёт проверки (задачи может не быть — тогда отчёт None)."""
        sp = self.scenario_path(name)
        sc = Scenario.load(sp)
        task = self.task_for_scenario(sc)
        if task is None:
            return sc, None, None
        sig = (mtime(sp),) + self.task_signature(task, self.paths.tasks / f"{task.name}.json")
        rep = self.cache.get(f"verify:{name}", sig, lambda: verify_scenario(sc, task, self.paths.root))
        return sc, task, rep
