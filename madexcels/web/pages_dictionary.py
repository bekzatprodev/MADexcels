"""Страница «Словарь»: знания о данных (Знания.xlsx) и свои операции из dictionary/."""

from __future__ import annotations

from pathlib import Path

from flask import flash, redirect, render_template, request, send_file, url_for

from .. import knowledge as kn
from ..dictionary import LOAD_ERRORS, PLUGINS, check_example, default_folder
from .i18n import gettext as _
from .state import WebState


def register(app, st: WebState) -> None:
    @app.get("/dictionary")
    def dictionary_page():
        k = kn.load()  # файл могли поправить вручную — перечитываем
        tables = {}
        for sheet, cols in kn.SHEETS.items():
            rows = [
                list(r) + [None] * (len(cols) - len(r))
                for r in k.rows.get(sheet, [])
                if any(v is not None and str(v).strip() != "" for v in r)
            ]
            tables[sheet] = {
                "cols": cols,
                "rows": rows + [[None] * len(cols) for _ in range(5)],
                "help": kn.HELP[sheet],
            }
        plugins = []
        for name, pl in PLUGINS.items():
            ok, msg = check_example(pl)
            plugins.append(
                {
                    "name": name,
                    "title": pl.title,
                    "file": Path(pl.file).name,
                    "ok": ok,
                    "msg": msg,
                    "propose": pl.proposer is not None,
                    "params": {n: d for n, (d, _) in pl.params.items()},
                }
            )
        return render_template(
            "dictionary.html",
            tables=tables,
            errors=k.errors,
            plugins=plugins,
            plugin_errors=LOAD_ERRORS,
            path=kn.knowledge_path(),
            folder=default_folder(),
            fmt_cell=lambda v: "" if v is None else (f"{v:g}" if isinstance(v, float) else str(v)),
        )

    @app.post("/dictionary")
    def dictionary_save():
        f = request.form
        rows: dict[str, list[list]] = {}
        for si, (sheet, cols) in enumerate(kn.SHEETS.items()):
            n = int(f.get(f"n_{si}", "0") or 0)
            rows[sheet] = [
                [f.get(f"c_{si}_{r}_{c}", "").strip() or None for c in range(len(cols))]
                for r in range(n)
                if not f.get(f"del_{si}_{r}")
            ]
        k = kn.parse_rows(rows)
        if k.errors:
            for e in k.errors:
                flash(e, "error")
            flash(_("Знания сохранены, но строки с ошибками не применяются — исправьте их."), "error")
        kn.write_file(kn.knowledge_path(), rows)
        kn.load()
        st.cache.drop("match:")
        st.cache.drop("verify:")
        if not k.errors:
            flash(_("Знания сохранены и применены. Задачи будут сопоставлены заново с их учётом."), "ok")
        return redirect(url_for("dictionary_page"))

    @app.get("/dictionary/knowledge.xlsx")
    def dictionary_download():
        p = kn.knowledge_path()
        if not p.exists():
            kn.write_file(p, {})
        return send_file(p, as_attachment=True, download_name=kn.FILE_NAME)
