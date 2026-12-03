"""Запуск сценария на новых данных (спецификация, раздел 12).

1. Проверки до запуска: файлы на месте; читаются те же листы, столбцы и типы;
   даты распознаются; не пропали категории и периоды (сравнение с профилем
   scenarios/<имя>.baseline.json). При ошибках запуск останавливается и
   программа объясняет, что изменилось, — вместо тихого неверного результата.
2. Выполнение:
   - «rebuild» — таблица строится заново из всех файлов;
   - «update» — старые строки берутся из прошлого результата, пересчитываются
     только периоды, которые покрывает актуальный (последний) файл. Остальные
     файлы для этого не нужны.
3. Проверки после запуска: число строк, пропуски, выбросы в новых строках,
   изменения ранее полученных значений.
4. Результат: output/<имя>_v<версия>_<дата-время>.xlsx; журнал: logs/запуск_<имя>_<дата-время>.json.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

from ..config import DEFAULTS as TH
from ..i18n import _
from ..model import Scenario, Task
from ..names import is_service, key_columns, row_keys
from ..ops import registry
from ..ops.engine import ScenarioError, run_scenario
from ..ops.runtime import save_excel
from ..quality import flags_from_result, summarize
from .checks import ERROR, INFO, WARNING, Check, compare_profiles, post_checks
from .profile import build_profile, load_baseline, save_baseline

__all__ = ["run_with_checks", "RunReport", "save_baseline", "latest_output"]


@dataclass
class RunReport:
    scenario: Scenario
    mode: str
    files: dict[str, str]
    pre: list[Check] = field(default_factory=list)
    post: list[Check] = field(default_factory=list)
    result: pd.DataFrame | None = None
    output: Path | None = None
    log: Path | None = None
    stopped: bool = False
    forced: bool = False
    flags: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    started: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    finished: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def errors(self) -> list[Check]:
        return [c for c in self.pre + self.post if c.level == ERROR]

    @property
    def ok(self) -> bool:
        return not self.stopped and self.result is not None

    def text(self) -> str:
        sc = self.scenario
        lines = [
            _("Запуск сценария «{name}» (версия {version}), режим: ", name=sc.name, version=sc.version)
            + (_("обновление по последнему файлу") if self.mode == "update" else _("построение заново"))
        ]
        for k, v in self.files.items():
            lines.append(f"   {k} = {v}")
        for n in self.notes:
            lines.append(f"   · {n}")
        lines.append(_("Проверки до запуска:") if self.pre else _("Проверки до запуска: замечаний нет"))
        lines += [f"   {c.text()}" for c in self.pre]
        if self.stopped:
            if any(c.code == "file_missing" for c in self.pre):
                lines.append(
                    _(
                        "\nЗапуск ОСТАНОВЛЕН: не найдены нужные файлы. Положите их в папку raw/ "
                        "(с теми же именами) или укажите другие через --source."
                    )
                )
            else:
                lines.append(
                    _(
                        "\nЗапуск ОСТАНОВЛЕН: структура данных изменилась. Исправьте файлы, или примите новую "
                        "структуру (baseline), или запустите принудительно (--force), если уверены."
                    )
                )
            return "\n".join(lines)
        if self.forced and any(c.level == ERROR for c in self.pre):
            lines.append(_("   (запущено принудительно, несмотря на ошибки)"))
        lines.append(_("Проверки после запуска:") if self.post else _("Проверки после запуска: замечаний нет"))
        lines += [f"   {c.text()}" for c in self.post]
        for f in self.flags:
            lines.append(_("   пометка: {f}", f=f))
        if self.output:
            lines.append(_("\nРезультат: {output} — строк: {n}", output=self.output, n=len(self.result)))
        return "\n".join(lines)


def _file_info(p: Path) -> dict:
    if not p.exists():
        return {"path": str(p), "exists": False}
    h = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    st = p.stat()
    return {
        "path": str(p),
        "exists": True,
        "size": st.st_size,
        "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
        "sha256": h,
    }


def latest_output(output_dir: Path, name: str) -> Path | None:
    """Последний сохранённый результат сценария (по времени в имени файла)."""
    if not output_dir.exists():
        return None
    files = sorted(output_dir.glob(f"{name}_v*_*.xlsx"))
    return files[-1] if files else None


def read_result(path: Path) -> pd.DataFrame:
    """Прошлый результат; пометки качества восстанавливаются с листа «Пометки»."""

    sheets = pd.read_excel(path, sheet_name=None)
    df = next(iter(sheets.values()))
    marks = sheets.get("Пометки")
    if marks is not None and len(marks):
        keys = key_columns(df)
        flags = [c for c in marks.columns if is_service(c) and marks[c].dropna().isin([True, False]).all()]
        if keys and flags and all(k in marks.columns for k in keys):
            mk = row_keys(marks, keys)
            dk = row_keys(df, keys)
            for f in flags:
                on = set(mk[marks[f].fillna(False).astype(bool)])
                df[f] = dk.isin(on).to_numpy()
    return df


def _file_params(sc: Scenario) -> list[str]:
    return [k for k, e in sc.param_entries().items() if e["kind"] == "path" and k != "OUTPUT"]


def _set_param(sc: Scenario, key: str, value) -> None:
    e = sc.params.get(key)
    if isinstance(e, dict) and "value" in e:
        e["value"] = value
    else:
        sc.params[key] = {"value": value, "kind": "path"}


def incremental_scenario(sc: Scenario, keep_param: str) -> Scenario | None:
    """Сценарий только по актуальному файлу: шаги чтения других файлов убираются.

    Возможно, если прочитанные из них таблицы дальше только склеиваются
    (concat_tables). Иначе — None.
    """
    new = copy.deepcopy(sc)
    removed: set[str] = set()
    steps = []
    for s in new.steps:
        spec = registry.get(s.op)
        if spec.kind == registry.LOAD:
            fp = s.params.get("file")
            if isinstance(fp, dict) and fp.get("$param") != keep_param:
                removed.add(s.output)
                continue
            steps.append(s)
            continue
        lost = [i for i in s.inputs if i in removed]
        if lost:
            if s.op != "concat_tables":
                return None
            s.inputs = [i for i in s.inputs if i not in removed]
            if not s.inputs:
                return None
        steps.append(s)
    new.steps = steps
    for k in _file_params(sc):
        if k != keep_param:
            new.params.pop(k, None)
    return new


def _merge_update(prev: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """Строки прошлого результата, которых нет в новом, + все строки нового."""

    keys = key_columns(new)
    pk = key_columns(prev)
    prev = prev.copy()
    if len(pk) == len(keys):
        prev = prev.rename(columns=dict(zip(pk, keys)))
    main = [c for c in new.columns if not is_service(c)]
    pmain = [c for c in prev.columns if not is_service(c)]
    prev = prev.rename(columns=dict(zip(pmain, main)))
    nk = set(row_keys(new, keys))
    rest = prev[~row_keys(prev, keys).isin(nk)]
    out = pd.concat([rest, new], ignore_index=True)
    for c in new.columns:
        if is_service(c) and new[c].dtype == bool:
            out[c] = out[c].fillna(False).astype(bool)
    if keys and pd.api.types.is_datetime64_any_dtype(out[keys[0]]):
        out = out.sort_values(keys[0], kind="stable").reset_index(drop=True)
    return out[[c for c in new.columns]]


def run_with_checks(
    scenario: Scenario,
    root: str | Path,
    task: Task | None = None,
    sources: dict[str, str] | None = None,
    mode: str | None = None,
    force: bool = False,
    previous: str | Path | None = None,
    save: bool = True,
    outlier_k: float = TH.outlier_k,
) -> RunReport:
    root = Path(root)
    sc = copy.deepcopy(scenario)
    for k, v in (sources or {}).items():
        if k not in _file_params(sc):
            raise ValueError(_("в сценарии нет параметра-файла {k}; есть: {x}", k=k, x=", ".join(_file_params(sc))))
        _set_param(sc, k, v)
    mode = mode or (task.update_mode if task else "rebuild")
    files = {k: str(sc.param_entries()[k]["value"]) for k in _file_params(sc)}
    rep = RunReport(scenario, mode, files, forced=force)

    # --- какие файлы есть -----------------------------------------------------
    missing = [k for k, v in files.items() if not (root / v).exists()]
    latest = None
    if mode == "update":
        want = task.latest_source if task else None
        latest = next((k for k, v in files.items() if want and Path(v) == Path(want)), None) or _file_params(sc)[-1]
        rep.notes.append(_("актуальный файл: {x}", x=files[latest]))
    prev_path = Path(previous) if previous else latest_output(root / "output", sc.name)
    prev_df = read_result(prev_path) if prev_path and prev_path.exists() else None
    if prev_path and prev_df is not None:
        rep.notes.append(_("прошлый результат: {name}", name=prev_path.name))

    run_sc = sc
    if mode == "update":
        if prev_df is None:
            rep.notes.append(_("прошлого результата нет — таблица строится заново из всех файлов"))
        else:
            inc = incremental_scenario(sc, latest)
            if inc is None:
                rep.pre.append(
                    Check(
                        WARNING,
                        "no_incremental",
                        _(
                            "сценарий нельзя выполнить только по актуальному файлу — пересчитываются все файлы, "
                            "старые строки берутся из прошлого результата"
                        ),
                    )
                )
            else:
                run_sc = inc
                rep.notes.append(
                    _("пересчитываются только периоды актуального файла; остальные строки — из прошлого результата")
                )
    needed = [k for k in _file_params(run_sc)]
    for k in missing:
        if k in needed:
            rep.pre.append(Check(ERROR, "file_missing", _("файл не найден: {x} ({k})", x=files[k], k=k)))
        else:
            rep.notes.append(_("файл {x} не нужен для обновления и отсутствует — это нормально", x=files[k]))

    # --- проверки структуры -----------------------------------------------------
    base = load_baseline(root / "scenarios", scenario.name)
    if not any(c.level == ERROR for c in rep.pre):
        try:
            prof = build_profile(run_sc, root)
            if base is None:
                rep.pre.append(
                    Check(INFO, "no_baseline", _("профиля структуры ещё нет — он будет сохранён после этого запуска"))
                )
            else:
                base_sub = {**base, "loads": {k: v for k, v in base["loads"].items() if k in prof["loads"]}}
                rep.pre += compare_profiles(base_sub, prof)
        except ScenarioError as e:
            rep.pre.append(Check(ERROR, "load_failed", _("файлы не читаются по сценарию: {e}", e=e)))
    if any(c.level == ERROR for c in rep.pre) and not force:
        rep.stopped = True
        rep.finished = datetime.now().isoformat(timespec="seconds")
        if save:
            rep.log = _write_log(rep, root, run_sc)
        return rep

    # --- выполнение ----------------------------------------------------------------
    try:
        rr = run_scenario(run_sc, root)
    except ScenarioError as e:
        rep.pre.append(Check(ERROR, "run_failed", _("сценарий не выполнился: {e}", e=e)))
        rep.stopped = True
        rep.finished = datetime.now().isoformat(timespec="seconds")
        if save:
            rep.log = _write_log(rep, root, run_sc)
        return rep
    result = rr.result
    if mode == "update" and prev_df is not None:
        result = _merge_update(prev_df, result)
    rep.result = result
    rep.issues = rr.issues
    rep.post = post_checks(result, prev_df, outlier_k)
    rep.flags = summarize(flags_from_result(result))

    if save:
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        rep.output = save_excel(result, root / "output" / f"{sc.name}_v{sc.version}_{stamp}.xlsx")
        if base is None and run_sc is sc:
            try:
                save_baseline(sc, root)
                rep.notes.append(_("профиль структуры сохранён: scenarios/{name}.baseline.json", name=sc.name))
            except ScenarioError:
                pass
    rep.finished = datetime.now().isoformat(timespec="seconds")
    if save:
        rep.log = _write_log(rep, root, run_sc)
    return rep


def _write_log(rep: RunReport, root: Path, run_sc: Scenario) -> Path:
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    p = logs / f"запуск_{rep.scenario.name}_{datetime.now():%Y-%m-%d_%H%M%S}.json"
    data = {
        "scenario": rep.scenario.name,
        "version": rep.scenario.version,
        "mode": rep.mode,
        "started": rep.started,
        "finished": rep.finished,
        "stopped": rep.stopped,
        "forced": rep.forced,
        "files": {k: _file_info(root / v) for k, v in rep.files.items()},
        "steps_run": [s.op for s in run_sc.steps],
        "notes": rep.notes,
        "pre_checks": [c.__dict__ for c in rep.pre],
        "post_checks": [c.__dict__ for c in rep.post],
        "flags": rep.flags,
        "source_issues": rep.issues[:200],
        "output": str(rep.output) if rep.output else None,
        "rows": int(len(rep.result)) if rep.result is not None else None,
    }
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return p
