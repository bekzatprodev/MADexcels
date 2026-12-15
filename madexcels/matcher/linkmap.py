"""Карта связей: вся картина «откуда → что сделано → куда» на одной схеме.

Слева — места в сырых файлах (файл, блок и строка бюллетеня или столбец таблицы,
ряд для агрегатов, столбцы эталона для вычислений), справа — столбцы эталона.
Каждый столбец эталона соединён со своим лучшим источником (с учётом выбора
пользователя); у линии — что сделано и уверенность. Сплошная линия — надёжно,
пунктир — требует подтверждения, столбец без источника — без линии.

Здесь же — раскладка схемы (координаты для SVG), чтобы шаблон только рисовал.
Узлы слева упорядочены по среднему номеру связанных с ними столбцов эталона
(метод барицентров) — так линии меньше пересекаются.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..i18n import _, translate
from .report import METHOD_TEXT, MatchReport

VALUE_METHODS = ("exact", "round", "scale", "spread")

# Раскладка, в единицах viewBox SVG
WIDTH = 960
NODE_W = 300
TARGET_W = 230
OP_W = 230  # подпись связи — прямо перед столбцом эталона: у каждого столбца одна входящая линия
NODE_H = 44
PITCH = 54
PAD = 8


@dataclass
class Source:
    key: str
    kind: str  # raw / series / etalon / name
    title: str  # файл или «эталон»
    detail: str  # место: блок и строка, столбец, ряд
    y: float = 0.0


@dataclass
class Link:
    target: str
    source: str  # Source.key
    method: str
    op: str  # что сделано, коротко
    confidence: float
    confirmed: bool


@dataclass
class Target:
    name: str
    anchor: str  # id карточки столбца на странице
    status: str  # ok / warn / none
    y: float = 0.0


@dataclass
class LinkMap:
    sources: list[Source] = field(default_factory=list)
    targets: list[Target] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    synonyms: list[tuple[str, str]] = field(default_factory=list)  # (в сырье, в эталоне)
    height: float = 0.0

    width = WIDTH
    node_w = NODE_W
    target_w = TARGET_W
    op_w = OP_W
    node_h = NODE_H

    @property
    def target_x(self) -> float:
        return WIDTH - TARGET_W

    @property
    def op_x(self) -> float:
        return WIDTH - TARGET_W - OP_W - PAD

    def source(self, key: str) -> Source:
        return next(s for s in self.sources if s.key == key)

    def target(self, name: str) -> Target:
        return next(t for t in self.targets if t.name == name)

    def path(self, link: Link) -> str:
        """Кривая Безье от правого края источника к левому краю подписи связи."""
        s, t = self.source(link.source), self.target(link.target)
        x1, y1 = NODE_W, s.y + NODE_H / 2
        x2, y2 = self.op_x, t.y + NODE_H / 2
        mx = (x1 + x2) / 2
        return f"M{x1:.0f},{y1:.0f} C{mx:.0f},{y1:.0f} {mx:.0f},{y2:.0f} {x2:.0f},{y2:.0f}"


def short(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def anchor(i: int) -> str:
    return f"col-{i}"


def _value_source(cr, h) -> Source | None:
    vm = next(
        (
            v
            for v in cr.values
            if v.method == h.method and all(str(v.params.get(k)) == str(h.params.get(k)) for k in ("factor", "digits"))
        ),
        None,
    )
    if vm is None or vm.hits.empty:
        return None
    hits = vm.hits.drop_duplicates("trow")

    def top(c):
        vc = hits[c].fillna("").value_counts()
        return str(vc.index[0]) if len(vc) else ""

    file, block = top("file"), top("block")
    if hits.col_label.nunique() == 1:  # таблица: один столбец, строки — разные
        place = _("столбец «{x}»", x=top("col_label"))
    else:  # бюллетень: строка одна, столбец — свой на каждом листе
        place = _("строка «{x}»", x=top("row_label"))
    if block:
        place = _("блок «{x}»", x=block) + " · " + place
    return Source(f"raw|{file}|{place}", "raw", file, place)


def _agg(cr, h):
    p = h.params
    return next(
        (a for a in cr.aggregates if (a.series.key, a.func, a.fill) == (p.get("series"), p.get("func"), p.get("fill"))),
        None,
    )


def _op(cr, h) -> str:
    m = translate(METHOD_TEXT.get(h.method, h.method))
    p = h.params
    if h.method == "round":
        return _("округление до {digits} знаков", digits=p.get("digits"))
    if h.method == "scale":
        return translate(str(p.get("label", m)))
    if h.method == "aggregate":
        am = _agg(cr, h)
        return am.describe() if am is not None else m
    if h.method == "calc":
        return h.source
    if h.method == "formula" and cr.formula is not None and cr.formula.sample:
        return cr.formula.sample.split(": ", 1)[-1]
    return m


def _source(cr, h) -> Source | None:
    if h.method in VALUE_METHODS:
        return _value_source(cr, h)
    if h.method == "aggregate":
        am = _agg(cr, h)
        if am is None:
            return None
        return Source(f"series|{am.series.key}", "series", ", ".join(am.series.files) or _("ряд"), am.series.label)
    if h.method in ("calc", "formula"):
        deps = [h.params[k] for k in ("left", "right", "column") if k in h.params] or list(h.params.get("deps") or [])
        detail = ", ".join(f"«{d}»" for d in deps) if deps else _("формула Excel")
        return Source(f"etalon|{detail}", "etalon", _("эталон"), detail)
    if h.method == "name":
        where = translate(str(h.params.get("where", "")))
        return Source(f"name|{h.source}", "name", _("похожее название"), f"{where} «{h.params.get('text', '')}»")
    return None


def link_map(report: MatchReport) -> LinkMap:
    lm = LinkMap()
    order = [c for c in report.etalon.measures if c in report.columns] + [
        c for c in report.columns if c not in report.etalon.measures
    ]
    for i, col in enumerate(order):
        cr = report.columns[col]
        h = cr.best
        src = _source(cr, h) if h is not None else None
        if h is None or src is None:
            lm.targets.append(Target(col, anchor(i), "none"))
            continue
        if all(s.key != src.key for s in lm.sources):
            lm.sources.append(src)
        lm.targets.append(Target(col, anchor(i), "warn" if h.needs_confirmation else "ok"))
        lm.links.append(Link(col, src.key, h.method, _op(cr, h), h.confidence, not h.needs_confirmation))
    lm.synonyms = list(getattr(report, "synonym_pairs", []))
    layout(lm)
    return lm


def layout(lm: LinkMap) -> None:
    """Координаты: столбцы эталона — по порядку; источники — по среднему номеру своих столбцов."""
    for i, t in enumerate(lm.targets):
        t.y = PAD + i * PITCH
    idx = {t.name: i for i, t in enumerate(lm.targets)}
    bary = {}
    for s in lm.sources:
        rows = [idx[ln.target] for ln in lm.links if ln.source == s.key]
        bary[s.key] = sum(rows) / len(rows) if rows else 0
    lm.sources.sort(key=lambda s: bary[s.key])
    # источники — в порядке барицентров, но не выше своего места в столбике и без наложений
    y = PAD
    span = max(len(lm.targets), len(lm.sources))
    for s in lm.sources:
        want = PAD + bary[s.key] * PITCH
        s.y = max(y, want)
        y = s.y + PITCH
    lm.height = max(PAD * 2 + span * PITCH, y + PAD, PAD * 2 + len(lm.targets) * PITCH)
