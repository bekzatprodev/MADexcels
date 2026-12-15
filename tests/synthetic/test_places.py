"""Согласованный выбор мест-источников для всех столбцов эталона (matcher/places.py)."""

from helpers import bulletin, etalon, make_dirs, write_rows

from madexcels.matcher import match_task
from madexcels.matcher.places import Candidate, Place, assign
from madexcels.model import ExamplePair, Task
from madexcels.synth.draft import build_draft


def _task():
    return Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/src.xlsx"])])


def test_bulletin_collision_with_neighbour_block(tmp_path):
    """Цена «ПТ» за март случайно равна цене лишнего блока «А-3» — правило всё равно находится."""
    make_dirs(tmp_path, "raw", "examples")
    prices = {m: {"А-1": 50.0 + m * 1.37, "ПТ": 60.0 + m * 0.91} for m in (1, 2, 3, 4)}
    prices[3]["ПТ"] = 33.0  # в бюллетене «А-3» за март — 30 + 3
    bulletin(tmp_path / "raw" / "src.xlsx", prices)
    etalon(tmp_path / "examples" / "e.xlsx", prices)
    rep = match_task(_task(), tmp_path)
    assert rep.labeled is not None, rep.labeled_reason
    assert rep.labeled.block_texts["ПТ"] == "Прочие товары"
    assert any("«ПТ»" in n and "согласованно" in n for n in rep.info)
    d = build_draft(rep)
    assert d.ok, d.reason


def _twin_columns(tmp_path, target_cols):
    """Сырьё: два столбца с одинаковыми числами; эталон — те же числа под именами target_cols."""
    make_dirs(tmp_path, "raw", "examples")
    rows = [("Север", 51372.4), ("Юг", 18843.9), ("Запад", 7712.6)]
    write_rows(tmp_path / "raw" / "src.xlsx", [[r, v, v] for r, v in rows], header=["регион", "план", "факт"])
    write_rows(
        tmp_path / "examples" / "e.xlsx",
        [[r] + [v] * len(target_cols) for r, v in rows],
        header=["регион", *target_cols],
    )
    return match_task(_task(), tmp_path)


def _source_cols(rep, col):
    return set(rep.columns[col].values[0].hits.col_label)


def test_twin_columns_resolved_by_name(tmp_path):
    rep = _twin_columns(tmp_path, ["факт"])
    assert _source_cols(rep, "факт") == {"факт"}


def test_twin_columns_go_to_different_places(tmp_path):
    rep = _twin_columns(tmp_path, ["первый", "второй"])
    a, b = _source_cols(rep, "первый"), _source_cols(rep, "второй")
    assert len(a) == len(b) == 1 and a != b


def test_assign_prefers_shared_context_and_distinct_places():
    row = lambda block: Place("row", block, "Республика")  # noqa: E731
    cands = {
        "x": [Candidate(row("A"), 3, 1.0)],
        # для «y» чужое место чуть лучше по доле, но своё — в той же строке и не занято
        "y": [Candidate(row("A"), 3, 1.0), Candidate(row("B"), 3, 0.95), Candidate(Place("col", "", "z"), 3, 1.0)],
    }
    got = assign(cands)
    assert got["x"].place == row("A") and got["y"].place == row("B")
