"""Справочные страницы: туториалы целиком (печать в PDF) и «О программе»."""

from __future__ import annotations

from flask import abort, render_template, request

from .. import __version__
from .guides import GUIDES
from .state import WebState

REPO_URL = "https://github.com/bekzatprodev/MADexcels"


def register(app, st: WebState) -> None:
    @app.get("/guide", defaults={"topic": None})
    @app.get("/guide/<topic>")
    def guide_page(topic):
        if topic is not None and topic not in GUIDES:
            abort(404)
        shown = [GUIDES[topic]] if topic else list(GUIDES.values())
        return render_template(
            "guide.html",
            topic=topic,
            shown=shown,
            all_guides=list(GUIDES.values()),
            auto_print=request.args.get("print") == "1",
        )

    @app.get("/about")
    def about_page():
        return render_template(
            "about.html",
            version=__version__,
            repo=REPO_URL,
            root=st.paths.root,
        )
