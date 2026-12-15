"""Страницы «Из кода»: задачи из кода, который пишет ИИ.

/code — два окна: слева готовый промпт для ИИ, справа поле для ответа ИИ. Программа сама разбирает ответ
(шапка «# name / # title / # input ключ: файл» и код process(files)), сохраняет задачу и открывает её.
/code/<имя> — задача: входные файлы (выбор и загрузка), запуск, результат; кнопки «Править код» и «Удалить».
/code/<имя>/edit — правка: слева промпт для исправления (текущий код и последняя ошибка), справа код.
Логика — в madexcels/usercode.py.
"""

from __future__ import annotations

import pandas as pd
from flask import Response, abort, flash, redirect, render_template, request, url_for

from .. import usercode as uc
from .guides import GUIDES
from .i18n import gettext as _
from .state import WebState, frame_rows

PREVIEW_ROWS = 10


def register(app, st: WebState) -> None:
    paths = st.paths

    def data_files() -> list[str]:
        """Файлы, которые можно подать на вход: raw/ и examples/."""
        return [f"raw/{f}" for f in st.files_in(paths.raw)] + [f"examples/{f}" for f in st.files_in(paths.examples)]

    def load(name: str) -> tuple[uc.CodeScenario, object]:
        if not uc.NAME_RX.match(name):
            abort(404)
        p = uc.scenario_path(paths, name)
        if not p.exists():
            abort(404)
        return uc.CodeScenario.load(p), p

    def save(sc: uc.CodeScenario, p) -> None:
        sc.save(p)
        p.with_suffix(".py").write_text(uc.standalone_script(sc), encoding="utf-8")

    def taken(name: str) -> bool:
        return uc.scenario_path(paths, name).exists() or (paths.scenarios / f"{name}.json").exists()

    def free_name(base: str) -> str:
        name, n = base, 2
        while taken(name):
            name, n = f"{base[:36]}_{n}", n + 1
        return name

    def missing(sc: uc.CodeScenario) -> list[uc.InputFile]:
        return [i for i in sc.inputs if not i.file or not (paths.root / i.file).is_file()]

    def render_task(sc: uc.CodeScenario, run: uc.CodeRun | None = None):
        tables = []
        if run and run.ok:
            for sheet, df in run.sheets.items():
                cols, body = frame_rows(df if isinstance(df.index, pd.RangeIndex) else df.reset_index(), 30)
                tables.append({"sheet": sheet, "cols": cols, "rows": body, "n": len(df), "m": df.shape[1]})
        return render_template("code.html", sc=sc, files=data_files(), missing=missing(sc), run=run, tables=tables)

    def run_and_show(sc: uc.CodeScenario):
        run = uc.run_code(sc, paths.root)
        uc.save_run(run, sc, paths)
        return render_task(sc, run)

    # ---- новая задача: промпт слева, ответ ИИ справа ----

    @app.route("/code", methods=["GET", "POST"])
    def code_home():
        answer, problems = "", []
        if request.method == "POST":
            answer = request.form.get("answer", "")
            if not answer.strip():
                problems = [_("Вставьте ответ ИИ в правое окно.")]
            else:
                parsed = uc.parse_answer(answer, data_files())
                problems = parsed.problems
                if not problems:
                    name = free_name(parsed.name)
                    sc = uc.CodeScenario(
                        name=name, title=parsed.title, goal=parsed.title, code=parsed.code, inputs=parsed.inputs
                    )
                    save(sc, uc.scenario_path(paths, name))
                    flash(_("Задача «{name}» сохранена.", name=sc.title or name), "ok")
                    # переход на страницу задачи: обновление страницы не создаст её второй раз
                    return redirect(url_for("code_page", name=name, run=1))
        page = render_template(
            "code_home.html",
            prompt=uc.ai_prompt(uc.CodeScenario(name="new", code=""), paths.root, PREVIEW_ROWS),
            answer=answer,
            problems=problems,
            tutorial=GUIDES["code"],
        )
        return page, (400 if problems else 200)

    # ---- готовая задача ----

    @app.get("/code/<name>")
    def code_page(name):
        sc, _p = load(name)
        if request.args.get("run") == "1":  # сразу после сохранения ответа ИИ
            if not missing(sc):
                return run_and_show(sc)
            flash(_("Выберите или загрузите файл для каждого входа и нажмите «Запустить»."), "ok")
        return render_task(sc)

    @app.post("/code/<name>/save")
    def code_save(name):
        sc, p = load(name)
        f = request.form
        files = set(data_files())
        if "key" in f:
            inputs, bad = [], []
            for key, file in zip(f.getlist("key"), f.getlist("file")):
                key = key.strip()
                if not key and not file:
                    continue
                known = not file or file in files or file in sc.files().values()
                if not uc.KEY_RX.match(key) or key in {i.key for i in inputs} or not known:
                    bad.append(key or "—")
                    continue
                inputs.append(uc.InputFile(key, file))
            for b in bad:
                flash(_("Вход «{key}» пропущен: ключ — латиница, цифры и «_», без повторов.", key=b), "error")
            sc.inputs = inputs
        if "code" in f:
            parsed = uc.parse_answer(f["code"], data_files())
            if parsed.code != sc.code:
                sc.version += 1
                sc.code = parsed.code
            if parsed.title:
                sc.title = parsed.title
            have = {i.key for i in sc.inputs}
            sc.inputs += [i for i in parsed.inputs if i.key not in have]  # новые входы из шапки или кода
        save(sc, p)
        if f.get("then") == "run":
            return run_and_show(sc)
        flash(_("Сохранено (версия {v}).", v=sc.version), "ok")
        return redirect(url_for("code_page", name=name))

    @app.post("/code/<name>/run")
    def code_run(name):
        sc, _p = load(name)
        return run_and_show(sc)

    @app.get("/code/<name>/edit")
    def code_edit(name):
        sc, _p = load(name)
        prompt = uc.ai_prompt(sc, paths.root, PREVIEW_ROWS)
        err = uc.last_error(sc, paths)
        if err:
            prompt += "\n" + _("Код упал с ошибкой — исправь её:") + "\n" + err + "\n"
        return render_template("code_edit.html", sc=sc, prompt=prompt, error=err, problems=uc.check_code(sc.code))

    @app.get("/code/<name>/download/<kind>")
    def code_download(name, kind):
        sc, p = load(name)
        if kind == "py":
            body, mime, fname = uc.standalone_script(sc), "text/x-python", f"{name}.py"
        elif kind == "json":
            body, mime, fname = p.read_text(encoding="utf-8"), "application/json", f"{name}.json"
        else:
            abort(404)
        return Response(body, mimetype=mime, headers={"Content-Disposition": f"attachment; filename={fname}"})

    @app.post("/code/<name>/delete")
    def code_delete(name):
        _sc, p = load(name)
        p.unlink()
        p.with_suffix(".py").unlink(missing_ok=True)
        flash(_("Задача «{name}» удалена. Результаты в output/ и журналы в logs/ остались.", name=name), "ok")
        return redirect(url_for("index"))
