"""Карта связей на странице «Источники» (matcher/linkmap.py, web/templates/_linkmap.html)."""

import pytest
from helpers import bulletin, etalon, make_dirs, write_rows

from madexcels.matcher import match_task
from madexcels.matcher.linkmap import NODE_H, link_map
from madexcels.model import ExamplePair, Task


def _task(src="raw/src.xlsx"):
    return Task("t", examples=[ExamplePair("examples/e.xlsx", [src])])


def _no_overlap(nodes):
    ys = sorted(n.y for n in nodes)
    return all(b - a >= NODE_H for a, b in zip(ys, ys[1:]))


@pytest.fixture
def bulletin_map(tmp_path):
    make_dirs(tmp_path, "raw", "examples")
    prices = {m: {"А-1": 50.0 + m * 1.37, "ПТ": 60.0 + m * 0.91} for m in (1, 2, 3, 4)}
    bulletin(tmp_path / "raw" / "src.xlsx", prices)
    etalon(tmp_path / "examples" / "e.xlsx", prices)
    return link_map(match_task(_task(), tmp_path))


def test_bulletin_columns_come_from_their_blocks(bulletin_map):
    lm = bulletin_map
    assert [t.name for t in lm.targets] == ["А-1", "ПТ"]
    assert all(t.status == "ok" for t in lm.targets)
    details = {ln.target: lm.source(ln.source).detail for ln in lm.links}
    assert "Товар марки А-1" in details["А-1"] and "строка «Республика»" in details["А-1"]
    assert "Прочие товары" in details["ПТ"]
    assert all(ln.confirmed and ln.op == "точное совпадение" for ln in lm.links)
    assert _no_overlap(lm.sources) and _no_overlap(lm.targets)
    assert lm.height >= max(t.y for t in lm.targets) + NODE_H
    assert lm.path(lm.links[0]).startswith("M")


def test_table_scale_calc_and_missing(tmp_path):
    """Обычная таблица: столбец из сырья с масштабом, вычисление из других столбцов, столбец без источника."""
    make_dirs(tmp_path, "raw", "examples")
    rows = [("Север", 1234567.0, 512.3), ("Юг", 2345678.0, 377.9), ("Запад", 345678.0, 911.4)]
    write_rows(tmp_path / "raw" / "src.xlsx", [list(r) for r in rows], header=["регион", "население", "площадь"])
    write_rows(
        tmp_path / "examples" / "e.xlsx",
        [[r, p / 1000, a, round(p / a, 1), 99.123 + i] for i, (r, p, a) in enumerate(rows)],
        header=["регион", "население, тыс.", "площадь", "плотность", "zzz"],
    )
    lm = link_map(match_task(_task(), tmp_path))
    by_target = {ln.target: ln for ln in lm.links}
    pop = by_target["население, тыс."]
    assert pop.op == "÷1000" and lm.source(pop.source).detail == "столбец «население»"
    assert lm.source(by_target["площадь"].source).kind == "raw"
    status = {t.name: t.status for t in lm.targets}
    assert status["zzz"] == "none" and "zzz" not in by_target
    assert _no_overlap(lm.sources)


def test_synonyms_listed(tmp_path):
    make_dirs(tmp_path, "raw", "examples")
    raw = [("Нарын облусу", 18843.9, 377.2), ("Ош облусу", 40211.3, 980.5)]
    write_rows(tmp_path / "raw" / "src.xlsx", [list(r) for r in raw], header=["регион", "выручка", "прибыль"])
    write_rows(
        tmp_path / "examples" / "e.xlsx",
        [["Нарынская обл.", 18843.9, 377.2], ["Ошская обл.", 40211.3, 980.5]],
        header=["регион", "выручка", "прибыль"],
    )
    lm = link_map(match_task(_task(), tmp_path))
    assert ("Нарын облусу", "Нарынская обл.") in lm.synonyms


flask = pytest.importorskip("flask")


def test_page_shows_map(tmp_path):
    from madexcels.web import create_app

    for d in ("raw", "examples", "tasks", "scenarios", "output", "logs"):
        (tmp_path / d).mkdir(exist_ok=True)
    prices = {m: {"А-1": 50.0 + m * 1.37, "ПТ": 60.0 + m * 0.91} for m in (1, 2, 3, 4)}
    bulletin(tmp_path / "raw" / "b.xlsx", prices)
    etalon(tmp_path / "examples" / "e.xlsx", prices)
    app = create_app(tmp_path)
    app.testing = True
    c = app.test_client()
    c.post(
        "/tasks/new",
        data={"name": "demo", "title": "Демо", "etalon": "e.xlsx", "sources": ["b.xlsx"], "update_mode": "rebuild"},
    )
    html = c.get("/task/demo").get_data(as_text=True)
    assert "Карта связей" in html and "<svg" in html
    assert 'href="#col-0"' in html and 'id="col-0"' in html
    html_en = c.get("/task/demo?lang=en").get_data(as_text=True)
    assert html_en.count("<svg") >= 1
