"""Страницы «Сценарий» и «Запуск»: шаги, сверка, исключения, запуск, скачивание."""

from __future__ import annotations

from pathlib import Path

from flask import abort, flash, jsonify, redirect, render_template, request, send_from_directory, url_for

from ..codegen import save_scenario
from ..matcher.target import load_target
from ..model import Scenario
from ..names import FLAG_INCOMPLETE, FLAG_MANUAL, FLAG_NOT_OBSERVED, is_service
from ..ops.engine import ScenarioError, describe_step, run_scenario, step_code
from ..quality import KIND_TEXT, summarize
from ..runner import run_with_checks, save_baseline
from ..runner.checks import LEVEL_TEXT
from ..verify import _period_from, add_exceptions, bind_example, propose_exceptions, verify_scenario
from ..verify.report import save_report
from .i18n import gettext as _
from .state import WebState, fmt, frame_rows, mtime

MARKS = (
    ("incomplete_period", FLAG_INCOMPLETE),
    ("not_observed", FLAG_NOT_OBSERVED),
    ("manual_value", FLAG_MANUAL),
)


def _comparison_table(check) -> dict:
    """Результат примера с раскраской ячеек по сверке и пометками строк."""
    res = check.result.reset_index(drop=True)
    cols = [c for c in res.columns if not is_service(c)]
    flags = [c for c in res.columns if is_service(c) and res[c].dtype == bool]
    cmp = check.comparison
    expected = {(m["result_row"], m["col_no"]): m["expected"] for m in cmp.mismatches + cmp.tolerance}
    rows = []
    for i in range(len(res)):
        cells = [
            {
                "v": fmt(res[c].iloc[i]),
                "st": cmp.cell_status.get((i, j), ""),
                "exp": fmt(expected[(i, j)]) if (i, j) in expected else "",
            }
            for j, c in enumerate(cols)
        ]
        marks = [KIND_TEXT.get(k, k) for k, c in MARKS if c in flags and bool(res[c].iloc[i])]
        rows.append({"cells": cells, "marks": marks})
    return {"cols": [str(c) for c in cols], "rows": rows}


def register(app, st: WebState) -> None:
    paths = st.paths

    @app.get("/scenario/<name>")
    def scenario_page(name):
        sc, task, rep = st.verify_cached(name)
        steps = [(i, s, describe_step(s)) for i, s in enumerate(sc.steps, 1)]
        check = rep.checks[0] if rep and rep.checks else None
        table = proposal = None
        if check and check.result is not None and check.comparison is not None:
            table = _comparison_table(check)
            proposal = propose_exceptions(check)
        return render_template(
            "scenario.html",
            sc=sc,
            task=task,
            rep=rep,
            steps=steps,
            params=sc.param_entries(),
            table=table,
            proposal=proposal,
            summarize=summarize,
        )

    @app.get("/api/scenario/<name>/step/<int:no>")
    def api_step(name, no):
        sc, task, _rep = st.verify_cached(name)
        if not 1 <= no <= len(sc.steps):
            abort(404)
        try:
            run_sc = sc
            if task is not None:
                ex = task.examples[0]
                run_sc = bind_example(sc, task, 0, _period_from(load_target(paths.root / ex.file, ex.sheet)))
            sig = (mtime(st.scenario_path(name)),)
            rr = st.cache.get(f"steps:{name}", sig, lambda: run_scenario(run_sc, paths.root))
            res = rr.steps[no - 1]
        except ScenarioError as e:
            return jsonify({"error": str(e)})
        cols, rows = frame_rows(res.table, 15)
        return jsonify(
            {
                "shape": list(res.table.shape),
                "cols": cols,
                "rows": rows,
                "code": step_code(res.step),
                "issues": res.issues[:20],
                "seconds": round(res.seconds, 3),
            }
        )

    @app.post("/scenario/<name>/exceptions")
    def scenario_exceptions(name):
        sc, task, rep = st.verify_cached(name)
        if rep is None or rep.ok:
            return redirect(url_for("scenario_page", name=name))
        new = sc
        for c in rep.checks:
            stp = propose_exceptions(c)
            if stp is not None:
                new = add_exceptions(new, stp)
        rep2 = verify_scenario(new, task, paths.root)
        if not rep2.ok:
            flash(_("После исключений сценарий всё равно не совпадает — не сохранено."), "error")
            return redirect(url_for("scenario_page", name=name))
        save_scenario(new, paths.scenarios)
        save_baseline(new, paths.root)
        save_report(rep2, paths.logs)
        st.cache.drop(f"verify:{name}")
        st.cache.drop(f"steps:{name}")
        flash(_("Исключения сохранены: версия {v}.", v=new.version), "ok")
        return redirect(url_for("scenario_page", name=name))

    @app.post("/scenario/<name>/run")
    def scenario_run(name):
        sc = Scenario.load(st.scenario_path(name))
        task = st.task_for_scenario(sc)
        mode = request.form.get("mode") or None
        rep = run_with_checks(
            sc,
            paths.root,
            task,
            mode=mode if mode in ("rebuild", "update") else None,
            force=request.form.get("force") == "1",
        )
        cols, rows = [], []
        if rep.result is not None:
            cols, rows = frame_rows(rep.result.drop(columns=[c for c in rep.result.columns if is_service(c)]), 500)
        return render_template(
            "run.html",
            sc=sc,
            task=task,
            rep=rep,
            cols=cols,
            rows=rows,
            out=rep.output.name if rep.output else None,
            LEVEL_TEXT=LEVEL_TEXT,
            log=rep.log.name if rep.log else None,
            mode=rep.mode,
        )

    @app.post("/scenario/<name>/baseline")
    def scenario_baseline(name):
        sc = Scenario.load(st.scenario_path(name))
        try:
            save_baseline(sc, paths.root)
            flash(_("Текущая структура файлов принята как эталонная. Запустите сценарий ещё раз."), "ok")
        except ScenarioError as e:
            flash(_("Файлы не читаются по сценарию — принять нельзя: {e}", e=e), "error")
        return redirect(url_for("scenario_page", name=name))

    @app.get("/scenario/<name>/download/<kind>")
    def scenario_download(name, kind):
        st.scenario_path(name)
        if kind not in ("py", "json"):
            abort(404)
        return send_from_directory(paths.scenarios, f"{name}.{kind}", as_attachment=True)

    @app.get("/output/<path:fname>")
    def output_file(fname):
        if Path(fname).name != fname:
            abort(404)
        return send_from_directory(paths.output, fname, as_attachment=True)
