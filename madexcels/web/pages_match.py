"""Страница «Источники»: откуда взят каждый столбец эталона, выбор пользователя, сохранение сценария."""

from __future__ import annotations

from datetime import datetime

from flask import flash, redirect, render_template, request, url_for

from ..codegen import save_scenario
from ..matcher import hypothesis_key
from ..matcher.linkmap import link_map, short
from ..model import Scenario, Task
from ..ops.engine import describe_step
from ..runner import save_baseline
from ..verify.report import save_report
from .i18n import gettext as _
from .state import WebState


def register(app, st: WebState) -> None:
    paths = st.paths

    @app.errorhandler(409)
    def _missing(_e):
        name = request.view_args.get("name", "") if request.view_args else ""
        tp = paths.tasks / f"{name}.json"
        task = Task.load(tp) if name and tp.exists() else None
        miss = st.missing_files(task) if task else []
        return render_template("missing.html", task=task, missing=miss), 409

    @app.get("/task/<name>")
    def task_page(name):
        task, (rep, draft) = st.match_and_draft(name)
        ex = task.examples[0]
        sheets = {fname: [s.grid.sheet for s in pf.sheets] for fname, pf in rep.parsed.items()}
        excluded = [s for s in (task.exclude or {}).get("sheets", []) if not any(s in v for v in sheets.values())]
        if sheets and excluded:  # исключённые листы показываем, чтобы их можно было вернуть
            first = next(iter(sheets))
            sheets[first] = excluded + sheets[first]
        draft_steps = []
        if draft.scenario:
            draft_steps = [(i, describe_step(s), s.comment) for i, s in enumerate(draft.scenario.steps, 1)]
        lm = link_map(rep)
        return render_template(
            "task.html",
            task=task,
            rep=rep,
            lm=lm,
            short=short,
            anchors={t.name: t.anchor for t in lm.targets},
            draft=draft,
            draft_steps=draft_steps,
            sources=ex.sources,
            sheets=sheets,
            saved=(paths.scenarios / f"{name}.json").exists(),
        )

    @app.post("/task/<name>/decide")
    def task_decide(name):
        tp = st.task_path(name)
        task, (rep, _draft) = st.match_and_draft(name)
        f = request.form
        decisions = [d for d in task.decisions if d.get("kind", "hypothesis") != "hypothesis"]
        for col, cr in rep.columns.items():
            v = f.get(f"choice::{col}")
            if v is None or not v.isdigit() or int(v) >= len(cr.hypotheses):
                continue
            h = cr.hypotheses[int(v)]
            if int(v) == 0 and not h.needs_confirmation and not any(d.get("column") == col for d in task.decisions):
                continue  # оставлен вариант по умолчанию — запоминать нечего
            decisions.append(
                {
                    "kind": "hypothesis",
                    "column": col,
                    "choice": hypothesis_key(h),
                    "text": h.explanation[:200],
                    # выбор «по названию», когда по значениям источник не нашёлся (текст — на любом языке)
                    "no_value_source": not any(x.method != "name" for x in cr.hypotheses),
                    "at": datetime.now().isoformat(timespec="seconds"),
                }
            )
        task.decisions = decisions
        task.exclude = {
            "files": list(f.getlist("exclude_file")),
            "sheets": list(f.getlist("exclude_sheet")),
            "columns": list(f.getlist("exclude_column")),
        }
        task.save(tp)
        st.cache.drop(f"match:{name}")
        flash(_("Выбор сохранён в задаче. Сопоставление пересчитано."), "ok")
        return redirect(url_for("task_page", name=name))

    @app.post("/task/<name>/save")
    def task_save(name):
        _task, (_rep, draft) = st.match_and_draft(name)
        if not draft.scenario or not draft.ok:
            flash(_("Черновик не совпадает с эталоном — сохранять нечего."), "error")
            return redirect(url_for("task_page", name=name))
        old = paths.scenarios / f"{name}.json"
        if old.exists():
            draft.scenario.version = Scenario.load(old).version + 1
        save_scenario(draft.scenario, paths.scenarios)
        save_baseline(draft.scenario, paths.root)
        if draft.verify is not None:
            draft.verify.scenario = draft.scenario
            save_report(draft.verify, paths.logs)
        st.cache.drop(f"verify:{name}")
        flash(
            _(
                "Сценарий «{name}» сохранён (версия {v}): scenarios/{name}.json и .py",
                name=name,
                v=draft.scenario.version,
            ),
            "ok",
        )
        return redirect(url_for("scenario_page", name=name))
