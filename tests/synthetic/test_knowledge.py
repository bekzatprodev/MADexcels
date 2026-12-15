"""Знания о данных (dictionary/Знания.xlsx): месяцы, «нет данных», масштабы, синонимы."""

import pandas as pd
import pytest
from helpers import write_rows as _write

from madexcels import knowledge as kn
from madexcels.codegen import generate_script
from madexcels.matcher import match_task
from madexcels.model import ExamplePair, Scenario, Step, Task
from madexcels.ops import runtime as rt
from madexcels.synth.draft import build_draft


@pytest.fixture
def knowledge():
    """Подставить свои знания на время теста и вернуть прежние после."""
    before = kn.CURRENT

    def use(rows):
        k = kn.parse_rows(rows)
        kn.apply(k)
        return k

    yield use
    kn.apply(before)


def test_errors_are_reported_with_address():
    k = kn.parse_rows(
        {
            "Месяцы": [["Бирдин айы", 2], ["Март", 5], ["Пятый", "13"], ["Бирдин айы", 3]],
            "Нет данных": [["12"]],
            "Масштабы": [["abc"], [1]],
            "Синонимы": [["А", None]],
        }
    )
    text = "\n".join(k.errors)
    assert k.months == {"бирдин айы": 2}
    assert "строка 3" in text and "месяц 3" in text  # «Март» уже знаком программе как 3
    assert "строка 4" in text and "от 1 до 12" in text
    assert "строка 5" in text and "уже записан выше" in text
    assert "«Нет данных», строка 2" in text and "«Масштабы», строка 2" in text and "«Синонимы», строка 2" in text


def test_months_not_observed_and_script(knowledge):
    knowledge({"Месяцы": [["Бирдин айы", 2], ["Бештин айы", 12]], "Нет данных": [["н.д."]]})
    assert rt.periods_from_labels(["Бештин айы 2024", "Бирдин айы"]).dt.strftime("%Y-%m").tolist() == [
        "2024-12",
        "2025-02",
    ]
    assert rt.as_number("н.д.") is None
    sc = Scenario(name="x", steps=[Step("load_sheets", "t", [], {"file": "a.xlsx", "columns": {"a": "a"}})], result="t")
    text = generate_script(sc)
    assert "MONTH_WORDS.update({'бештин айы': 12, 'бирдин айы': 2})" in text and "'н.д.'" in text


def test_kyrgyz_months_found_by_search(tmp_path, knowledge):
    knowledge({"Месяцы": [["Үчтүн айы", 1], ["Бирдин айы", 2], ["Жалган куран", 3], ["Чын куран", 4]]})
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    ky = ["Үчтүн айы", "Бирдин айы", "Жалган куран", "Чын куран"]
    rows = [["Мезгил", "Көрсөткүч"]] + [[ky[i % 4] + (" 2025 ж." if i == 0 else ""), 10.0 + i * 1.5] for i in range(8)]
    _write(tmp_path / "raw/k.xlsx", [["Таблица"], [], ["Мезгил", "Көлөм"], ["", "млн"]] + rows[1:])
    et = [["Дата", "Объём"]] + [
        [pd.Timestamp(2025 + i // 4, i % 4 + 1, 1).to_pydatetime(), 10.0 + i * 1.5] for i in range(8) if i % 4 < 4
    ]
    _write(tmp_path / "examples/e.xlsx", et)
    rep = match_task(Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/k.xlsx"])]), tmp_path)
    assert rep.columns["Объём"].hypotheses[0].method == "exact"


def test_synonyms_and_scale_in_search(tmp_path, knowledge):
    knowledge(
        {"Синонимы": [["Альфа ш.", "г. Альфа"], ["Бета ш.", "г. Бета"]], "Масштабы": [[0.000000001, "÷1 000 000 000"]]}
    )
    (tmp_path / "raw").mkdir()
    (tmp_path / "examples").mkdir()
    _write(tmp_path / "raw/s.xlsx", [["Регион", "Сумма"], ["Альфа ш.", 5.0e9], ["Бета ш.", 2.5e9], ["Гамма", 1.25e9]])
    _write(tmp_path / "examples/e.xlsx", [["Регион", "Млрд"], ["г. Альфа", 5.0], ["г. Бета", 2.5], ["Гамма", 1.25]])
    d = build_draft(
        match_task(Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/s.xlsx"])]), tmp_path),
        tmp_path,
        search_time=30,
    )
    assert d.ok, (d.reason, d.attempts)
    ops = {s.op: s for s in d.scenario.steps}
    assert ops["replace_values"].params["mapping"] == {"Альфа ш.": "г. Альфа", "Бета ш.": "г. Бета"}
    assert ops["scale_values"].params["factor"] == 1e-9


def test_web_page_saves_knowledge(tmp_path, monkeypatch):
    from madexcels.web import create_app

    monkeypatch.setenv("MADEXCELS_DICTIONARY", str(tmp_path))
    before = kn.CURRENT
    try:
        c = create_app(tmp_path).test_client()
        assert c.get("/dictionary").status_code == 200
        add = lambda **f: c.post("/dictionary/add", data=f, follow_redirects=True).data.decode()  # noqa: E731
        add(kind="month", written="Бирдин айы", value_month="2")
        add(kind="quarter", written="первый квартал", value_quarter="1")
        add(kind="missing", written="н.д.")
        assert "от 1 до 12" in add(kind="month", written="Плохой", value_month="15")  # ошибка показана, не сохранено
        html = c.get("/dictionary").data.decode()
        assert "Бирдин айы" in html and "2 — февраль" in html and "Плохой" not in html
        k = kn.read_file(tmp_path / kn.FILE_NAME)
        assert k.months == {"бирдин айы": 2} and k.not_observed == ["н.д."] and k.quarters == {"первый квартал": 1}
        c.post("/dictionary/delete", data={"kind": "missing", "idx": "0"})
        assert kn.read_file(tmp_path / kn.FILE_NAME).not_observed == []
        assert c.get("/dictionary/knowledge.xlsx").status_code == 200
    finally:
        kn.apply(before)
