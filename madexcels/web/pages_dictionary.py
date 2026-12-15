"""Страница «Словарь» (вкладка «По примерам»): знания о данных одним списком правил.

Правило читается как фраза: «в файлах встречается [текст] — это [вид] [значение]».
Виды — листы Знания.xlsx (месяц, квартал, «нет данных», другое написание, множитель);
хранение не меняется: файл можно по-прежнему открыть и править в Excel.
"""

from __future__ import annotations

from flask import flash, redirect, render_template, request, send_file, url_for

from .. import knowledge as kn
from .guides import GUIDES
from .i18n import gettext as _
from .state import WebState

KINDS = kn.RULE_KINDS
SHEET_KIND = {sheet: kind for kind, (sheet, *_rest) in KINDS.items()}
MONTHS = kn.MONTH_NAMES


def _filled(r) -> bool:
    return any(v is not None and str(v).strip() != "" for v in r)


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


def _current_rows() -> dict[str, list[list]]:
    k = kn.load()  # файл могли поправить вручную — перечитываем
    return {sheet: [list(r) for r in k.rows.get(sheet, []) if _filled(r)] for sheet in kn.SHEETS}


def register(app, st: WebState) -> None:
    def write(rows: dict[str, list[list]]) -> None:
        kn.write_file(kn.knowledge_path(), rows)
        kn.load()
        st.cache.drop("match:")
        st.cache.drop("verify:")

    @app.get("/dictionary")
    def dictionary_page():
        rows = _current_rows()
        rules = []
        for sheet, items in rows.items():
            kind = SHEET_KIND[sheet]
            for i, r in enumerate(items):
                written, value = (r + [None, None])[:2]
                shown = _cell(value)
                if kind == "month" and shown.isdigit() and 1 <= int(shown) <= 12:
                    shown = f"{shown} — {_(MONTHS[int(shown) - 1])}"
                rules.append({"kind": kind, "idx": i, "written": _cell(written), "value": shown})
        return render_template(
            "dictionary.html",
            rules=rules,
            kinds=KINDS,
            months=MONTHS,
            tutorial=GUIDES["dictionary"],
            errors=kn.CURRENT.errors,
            path=kn.knowledge_path(),
            form=request.args,
        )

    @app.post("/dictionary/add")
    def dictionary_add():
        f = request.form
        kind = f.get("kind", "")
        written = f.get("written", "").strip()
        if kind not in KINDS or not written:
            flash(_("Впишите, как это написано в файлах, и выберите, что это."), "error")
            return redirect(url_for("dictionary_page"))
        sheet = KINDS[kind][0]
        value = f.get(f"value_{kind}", "").strip() or None
        row = [written] if kind == "missing" else [written, value]
        check = kn.parse_rows({sheet: [row]})
        if check.errors:
            for e in check.errors:
                flash(e, "error")
            return redirect(url_for("dictionary_page", kind=kind, written=written))
        rows = _current_rows()
        rows[sheet].append(row)
        write(rows)
        flash(_("Правило добавлено и применено: «{w}».", w=written), "ok")
        return redirect(url_for("dictionary_page", kind=kind))

    @app.post("/dictionary/delete")
    def dictionary_delete():
        kind = request.form.get("kind", "")
        idx = request.form.get("idx", type=int)
        rows = _current_rows()
        sheet = KINDS.get(kind, ("",))[0]
        if sheet in rows and idx is not None and 0 <= idx < len(rows[sheet]):
            gone = rows[sheet].pop(idx)
            write(rows)
            flash(_("Правило удалено: «{w}».", w=_cell(gone[0])), "ok")
        return redirect(url_for("dictionary_page"))

    @app.get("/dictionary/knowledge.xlsx")
    def dictionary_download():
        p = kn.knowledge_path()
        if not p.exists():
            kn.write_file(p, {})
        return send_file(p, as_attachment=True, download_name=kn.FILE_NAME)
