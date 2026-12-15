"""Синонимы подписей строк, узнанные по совпадающим числам (matcher/synonyms.py)."""

import pytest
from helpers import make_dirs, write_rows

from madexcels import knowledge as kn
from madexcels.matcher import match_task
from madexcels.model import ExamplePair, Task
from madexcels.synth.draft import build_draft

RAW = [
    ("Чуй облусу", 51372.4, 1204.7),
    ("Нарын облусу", 18843.9, 377.2),
    ("Ош облусу", 40211.3, 980.5),
    ("Бишкек шаары", 99120.8, 2210.9),
]
TARGET = ["Чуйская обл.", "Нарынская обл.", "Ошская обл.", "г. Бишкек"]


def _match(tmp_path, raw=RAW, target=TARGET):
    make_dirs(tmp_path, "raw", "examples")
    write_rows(tmp_path / "raw" / "src.xlsx", [list(r) for r in raw], header=["регион", "выручка", "прибыль"])
    write_rows(
        tmp_path / "examples" / "e.xlsx",
        [[t, r[1], r[2]] for t, r in zip(target, raw)],
        header=["регион", "выручка", "прибыль"],
    )
    return match_task(Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/src.xlsx"])]), tmp_path)


def test_renamed_regions_found_by_numbers(tmp_path):
    rep = _match(tmp_path)
    assert rep.synonyms == {
        "чуй облусу": "чуйская обл.",
        "нарын облусу": "нарынская обл.",
        "ош облусу": "ошская обл.",
        "бишкек шаары": "г. бишкек",
    }
    assert any("«Нарынская обл.»" in n and "«Нарын облусу»" in n for n in rep.info)
    for col in ("выручка", "прибыль"):
        best = rep.columns[col].best
        assert best.method == "exact" and best.coverage == 1.0
    d = build_draft(rep, search_time=30)
    assert d.ok, (d.reason, d.attempts)
    ops = {s.op: s for s in d.scenario.steps}
    assert ops["replace_values"].params["mapping"]["Нарын облусу"] == "Нарынская обл."
    assert "узнаны по совпадающим числам" in ops["replace_values"].comment
    assert kn.canon("Нарын облусу") == "нарын облусу"  # узнанное не остаётся в программе после перебора


def test_renamed_regions_with_scaled_values(tmp_path):
    """В эталоне выручка в тысячах: числа совпадают только после пересчёта масштаба — синоним всё равно узнаётся."""
    make_dirs(tmp_path, "raw", "examples")
    write_rows(tmp_path / "raw" / "src.xlsx", [list(r) for r in RAW], header=["регион", "выручка", "прибыль"])
    write_rows(
        tmp_path / "examples" / "e.xlsx",
        [[t, r[1] / 1000, r[2]] for t, r in zip(TARGET, RAW)],
        header=["регион", "выручка, тыс.", "прибыль"],
    )
    rep = match_task(Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/src.xlsx"])]), tmp_path)
    assert rep.synonyms.get("нарын облусу") == "нарынская обл."
    best = rep.columns["выручка, тыс."].best
    assert best.method == "scale" and best.coverage == 1.0


def test_same_names_need_no_synonyms(tmp_path):
    rep = _match(tmp_path, target=[r[0] for r in RAW])
    assert rep.synonyms == {}


def test_ambiguous_rows_are_not_guessed(tmp_path):
    """Две строки сырья с теми же числами — какая из них «Нарынская обл.», по числам не понять."""
    raw = RAW + [("Нарын шаары", 18843.9, 377.2)]
    rep = _match(tmp_path, raw=raw, target=TARGET + ["Каракол"])
    assert "нарын облусу" not in rep.synonyms and "нарын шаары" not in rep.synonyms
    assert rep.synonyms.get("чуй облусу") == "чуйская обл."


def test_short_numbers_are_not_enough(tmp_path):
    """Совпали только короткие числа (5 и 7) — довод слабый, синоним не придумывается."""
    raw = [("Север", 5.0, 7.0), ("Юг", 3.0, 9.0)]
    rep = _match(tmp_path, raw=raw, target=["Нордик", "Зюйд"])
    assert rep.synonyms == {}


@pytest.fixture
def knowledge():
    before = kn.CURRENT
    yield lambda rows: kn.apply(kn.parse_rows(rows))
    kn.apply(before)


def test_dictionary_synonyms_help_value_matching(tmp_path, knowledge):
    """Синоним из «Знаний» теперь помогает и сверке значений по подписи строки, а не только перебору."""
    knowledge({"Синонимы": [[r[0], t] for r, t in zip(RAW, TARGET)]})
    rep = _match(tmp_path)
    assert rep.synonyms == {}  # уже известны — заново не ищутся
    assert rep.columns["выручка"].best.method == "exact" and rep.columns["выручка"].best.coverage == 1.0
