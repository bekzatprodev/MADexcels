"""Согласованный выбор мест-источников для всех столбцов эталона сразу.

Число эталона может найтись в нескольких местах сырья: настоящее место и
случайное совпадение (цена в соседнем блоке, одинаковые числа в двух столбцах).
Если решать по каждому столбцу отдельно, одно такое совпадение ломает общее
правило («значения из разных блоков»). Человек же смотрит на всю таблицу: «первые
столбцы взяты из строки "Республика", значит, и этот оттуда же».

Место — то, что у совпавших ячеек столбца не меняется:
- «строка»: блок + подпись строки (бюллетень: лист на месяц, строка одна и та же);
- «столбец»: блок + подпись столбца (обычная таблица: столбец один, строки — периоды).

Для каждого столбца берутся места, где лежит хотя бы половина его значений, и
выбирается по одному месту на столбец так, чтобы в сумме было лучше всего:
  доля значений столбца в месте
  + небольшой бонус за похожее название места (то же сходство, что у названий)
  + бонус за общий контекст с другими столбцами (одна строка в бюллетене, один блок в таблице)
  − штраф, если два столбца взяты из одного и того же места.
Перебор — лучом (beam search): столбцов немного, мест у столбца — единицы.

Затем у столбца остаются только совпадения из выбранного места — если там
лежат все его найденные значения. Иначе ничего не меняется.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from ..i18n import _
from .names import similarity
from .values import ValueMatch

MIN_SHARE = 0.5  # место-кандидат: в нём не меньше этой доли значений столбца
TOP = 4  # мест-кандидатов на столбец
BEAM = 64
NAME_BONUS = 0.1  # × сходство названия (0–1)
CONTEXT_BONUS = 0.2  # за каждый столбец, разделяющий контекст с другим
DUPLICATE_PENALTY = 1.0  # два столбца из одного места


@dataclass(frozen=True)
class Place:
    kind: str  # "row" — блок + строка; "col" — блок + столбец
    block: str
    label: str

    @property
    def context(self) -> tuple[str, str]:
        """Что место разделяет с местами соседних столбцов: строку бюллетеня или блок таблицы."""
        return (self.kind, self.label if self.kind == "row" else self.block)

    def mask(self, hits: pd.DataFrame) -> pd.Series:
        lab = hits.row_label if self.kind == "row" else hits.col_label
        return (hits.block.fillna("") == self.block) & (lab.fillna("") == self.label)

    def describe(self) -> str:
        what = _("строка") if self.kind == "row" else _("столбец")
        return f"{what} «{self.label}»" + (f", {_('блок')} «{self.block}»" if self.block else "")


@dataclass
class Candidate:
    place: Place
    covered: int  # строк эталона, чьё значение есть в этом месте
    score: float  # доля + бонус за название


def candidates(col: str, vm: ValueMatch) -> list[Candidate]:
    """Места, где лежит не меньше MIN_SHARE найденных значений столбца, — лучшие первыми."""
    h = vm.hits
    if h.empty or not vm.matched:
        return []
    h = h.assign(block=h.block.fillna(""), row_label=h.row_label.fillna(""), col_label=h.col_label.fillna(""))
    out = []
    for kind, lab in (("row", "row_label"), ("col", "col_label")):
        cov = h.groupby(["block", lab]).trow.nunique()
        for (block, label), n in cov.items():
            share = n / vm.matched
            if share >= MIN_SHARE and label:
                name = similarity(col, [label, block]) / 100
                out.append(Candidate(Place(kind, block, label), int(n), share + NAME_BONUS * name))
    out.sort(key=lambda c: (-c.score, c.place.kind, c.place.block, c.place.label))
    return out[:TOP]


def _total(chosen: list[Candidate | None]) -> float:
    picked = [c for c in chosen if c is not None]
    s = sum(c.score for c in picked)
    ctx: dict[tuple[str, str], int] = {}
    places: dict[Place, int] = {}
    for c in picked:
        ctx[c.place.context] = ctx.get(c.place.context, 0) + 1
        places[c.place] = places.get(c.place, 0) + 1
    s += CONTEXT_BONUS * sum(n - 1 for n in ctx.values())
    s -= DUPLICATE_PENALTY * sum(n - 1 for n in places.values())
    return s


def assign(cands: dict[str, list[Candidate]]) -> dict[str, Candidate]:
    """По одному месту на столбец — лучшая сумма (лучом). Столбец без кандидатов пропускается."""
    cols = [c for c in cands if cands[c]]
    beam: list[list[Candidate | None]] = [[]]
    for col in cols:
        nxt = [state + [c] for state in beam for c in cands[col]]
        nxt.sort(key=_total, reverse=True)
        beam = nxt[:BEAM]
    best = beam[0] if beam else []
    return {col: c for col, c in zip(cols, best) if c is not None}


def resolve_places(matches: dict[str, ValueMatch]) -> list[str]:
    """Согласовать места для столбцов (по их лучшему совпадению значений); вернуть заметки для человека."""
    cands = {col: candidates(col, vm) for col, vm in matches.items()}
    notes = []
    for col, cand in assign(cands).items():
        vm = matches[col]
        if cand.covered < vm.matched:
            continue  # в одном месте лежат не все значения — согласовывать нечего
        keep = cand.place.mask(vm.hits)
        if keep.all():
            continue
        dropped = vm.hits.loc[~keep]
        vm.hits = vm.hits.loc[keep].reset_index(drop=True)
        if dropped.trow.nunique():
            notes.append(
                _(
                    "«{col}»: часть значений встречается и в других местах — взято место {place}, согласованно с остальными столбцами",
                    col=col,
                    place=cand.place.describe(),
                )
            )
    return notes
