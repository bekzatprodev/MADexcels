"""Страницы «Задачи»: список задач, новая задача, загрузка файлов."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from flask import abort, flash, jsonify, redirect, render_template, request, url_for

from .. import usercode
from ..model import ExamplePair, Scenario, Task
from ..reader.io import read_grids
from .guides import GUIDES
from .i18n import gettext as _
from .state import DATA_EXT, NAME_RX, WebState


def _when(t: datetime | None) -> str:
    return t.strftime("%d.%m.%Y %H:%M") if t else ""


def _file_dates(*files: Path) -> tuple[str, str]:
    """Создание — по первому файлу (время рождения файла, где оно есть), правка — самая поздняя из файлов."""
    files = tuple(f for f in files if f.exists())
    if not files:
        return "", ""
    st0 = files[0].stat()
    born = getattr(st0, "st_birthtime", None) or min(st0.st_ctime, st0.st_mtime)
    edited = max(f.stat().st_mtime for f in files)
    return _when(datetime.fromtimestamp(born)), _when(datetime.fromtimestamp(edited))


def _iso(text: str) -> str:
    try:
        return _when(datetime.fromisoformat(text))
    except ValueError:
        return ""


def register(app, st: WebState) -> None:
    paths = st.paths

    @app.get("/")
    def index():
        items = []
        for f in sorted(paths.tasks.glob("*.json")) if paths.tasks.exists() else []:
            try:
                t = Task.load(f)
            except Exception as e:  # повреждённый файл задачи не должен ломать список
                items.append({"name": f.stem, "title": "", "error": True, "error_text": str(e)})
                continue
            sc = paths.scenarios / f"{t.name}.json"
            created, edited = _file_dates(f, sc)
            items.append(
                {
                    "name": t.name,
                    "title": t.title,
                    "examples": t.examples,
                    "mode": t.update_mode,
                    "has_scenario": sc.exists(),
                    "version": Scenario.load(sc).version if sc.exists() else None,
                    "log": st.last_log(t.name),
                    "created": created,
                    "edited": edited,
                }
            )
        others = []
        if paths.scenarios.exists():
            names = {i["name"] for i in items}
            others = [p.stem for p in sorted(paths.scenarios.glob("*.json")) if p.stem not in names]
        return render_template(
            "index.html",
            items=items,
            others=others,
            code_items=[
                {"sc": c, "created": _iso(c.created), "edited": _iso(c.updated)} for c in usercode.list_scenarios(paths)
            ],
            guides=[GUIDES["code"], GUIDES["examples"]],
        )

    @app.route("/tasks/new", methods=["GET", "POST"])
    def task_new():
        raw, examples = st.files_in(paths.raw), st.files_in(paths.examples)
        if request.method == "POST":
            f = request.form
            name = f.get("name", "").strip()
            errors = []
            if not NAME_RX.match(name):
                errors.append(_("Имя задачи: латинские буквы, цифры и «_», начинается с буквы."))
            elif (paths.tasks / f"{name}.json").exists():
                errors.append(_("Задача «{name}» уже есть.", name=name))
            etalon = f.get("etalon", "")
            sources = f.getlist("sources")
            if etalon not in examples:
                errors.append(_("Выберите эталон."))
            if not sources or any(s not in raw for s in sources):
                errors.append(_("Выберите хотя бы один сырой файл."))
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_template(
                    "task_new.html",
                    raw=raw,
                    examples=examples,
                    form=f,
                    chosen=f.getlist("sources"),
                    tutorial=GUIDES["examples"],
                ), 400
            mode = f.get("update_mode", "rebuild")
            task = Task(
                name=name,
                title=f.get("title", "").strip(),
                examples=[ExamplePair(f"examples/{etalon}", [f"raw/{s}" for s in sources], f.get("sheet") or None)],
                update_mode=mode if mode in ("rebuild", "update") else "rebuild",
                latest_source=f"raw/{f.get('latest')}" if f.get("latest") in sources else None,
            )
            paths.tasks.mkdir(parents=True, exist_ok=True)
            task.save(paths.tasks / f"{name}.json")
            flash(_("Задача «{name}» создана. Ищу источники…", name=name), "ok")
            return redirect(url_for("task_page", name=name))
        return render_template(
            "task_new.html", raw=raw, examples=examples, form={}, chosen=[], tutorial=GUIDES["examples"]
        )

    @app.post("/upload")
    def upload():
        kind = request.form.get("kind")
        folder = {"raw": paths.raw, "examples": paths.examples}.get(kind)
        if folder is None:
            abort(400)
        saved = []
        for fs in request.files.getlist("files"):
            fname = Path(fs.filename or "").name
            if not fname or fname.startswith(".") or Path(fname).suffix.lower() not in DATA_EXT:
                flash(_("Пропущен файл «{fname}»: нужен .xls, .xlsx, .xlsm или .csv", fname=fname), "error")
                continue
            dest = folder / fname
            if dest.exists():
                flash(
                    _(
                        "Файл «{fname}» уже есть в {kind}/ — не перезаписан. Переименуйте новый файл.",
                        fname=fname,
                        kind=kind,
                    ),
                    "error",
                )
                continue
            folder.mkdir(parents=True, exist_ok=True)
            fs.save(dest)
            saved.append(fname)
        if saved:
            flash(_("Загружено в {kind}/: {files}", kind=kind, files=", ".join(saved)), "ok")
        nxt = request.form.get("next", "")
        safe = nxt.startswith("/") and not nxt.startswith("//")  # только адреса этого же сайта
        return redirect(nxt if safe else url_for("index"))

    @app.get("/api/sheets")
    def api_sheets():
        name = Path(request.args.get("file", "")).name
        p = paths.examples / name
        if not p.exists():
            return jsonify([])
        try:
            return jsonify([g.sheet for g in read_grids(p)])
        except Exception:
            return jsonify([])
