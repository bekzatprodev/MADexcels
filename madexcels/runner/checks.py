"""Проверки до и после запуска.

Уровни:
- error   — запуск останавливается: результат был бы неверным молча;
- warning — запуск идёт, но на это нужно посмотреть;
- info    — ожидаемые изменения (новые листы, новые периоды).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..config import DEFAULTS as TH
from ..i18n import Labels, _
from ..names import FLAG_INCOMPLETE, FLAG_NOT_OBSERVED, is_service, key_columns, row_keys
from ..text import fold

ERROR, WARNING, INFO = "error", "warning", "info"
LEVEL_TEXT = Labels({ERROR: "ошибка", WARNING: "внимание", INFO: "сведение"})


@dataclass
class Check:
    level: str
    code: str
    message: str

    def text(self) -> str:
        return f"[{LEVEL_TEXT[self.level]}] {self.message}"


def _short(items, n=6) -> str:
    items = list(items)
    s = ", ".join(f"«{x}»" for x in items[:n])
    return s + (_(" и ещё {x}", x=len(items) - n) if len(items) > n else "")


# ---------------------------------------------------------------------------
# До запуска: профиль новых файлов против эталонного профиля
# ---------------------------------------------------------------------------


def compare_profiles(base: dict, new: dict) -> list[Check]:
    out: list[Check] = []
    for name, b in base.get("loads", {}).items():
        n = new.get("loads", {}).get(name)
        where = _("таблица «{name}»", name=name) + (
            f" ({new.get('files', {}).get(b.get('file_param'), '')})" if b.get("file_param") else ""
        )
        if n is None:
            out.append(Check(ERROR, "load_missing", _("{where}: не прочитана", where=where)))
            continue
        new_issues = [i for i in n.get("issues", []) if i not in set(b.get("issues", []))]
        if new_issues:
            lvl = ERROR if any("не распознана" in i for i in new_issues) else WARNING
            out.append(
                Check(
                    lvl,
                    "new_issues",
                    _("{where}: новые замечания чтения: ", where=where)
                    + "; ".join(new_issues[:3])
                    + (_(" и ещё {x}", x=len(new_issues) - 3) if len(new_issues) > 3 else ""),
                )
            )
        if n["rows"] == 0:
            out.append(Check(ERROR, "empty", _("{where}: не прочитано ни одной строки", where=where)))
            continue

        bc, nc = b["columns"], n["columns"]
        miss = [c for c in bc if c not in nc]
        if miss:
            out.append(Check(ERROR, "columns_missing", _("{where}: нет столбцов {x}", where=where, x=_short(miss))))
        extra = [c for c in nc if c not in bc]
        if extra:
            out.append(Check(INFO, "columns_new", _("{where}: новые столбцы {x}", where=where, x=_short(extra))))
        for c in bc:
            if c not in nc:
                continue
            if bc[c]["kind"] != nc[c]["kind"]:
                out.append(
                    Check(
                        ERROR,
                        "kind_changed",
                        _(
                            "{where}, «{c}»: был «{kind}», стал «{kind2}» — формат данных изменился",
                            where=where,
                            c=c,
                            kind=bc[c]["kind"],
                            kind2=nc[c]["kind"],
                        ),
                    )
                )
            grow = nc[c]["na_share"] - bc[c]["na_share"]
            if bc[c]["kind"] == "date" and grow > TH.dates_unparsed_error:
                out.append(
                    Check(
                        ERROR,
                        "dates_unparsed",
                        _(
                            "{where}, «{c}»: не распознано {na_share:.0%} дат (было {na_share2:.0%}) — похоже, изменился формат дат",
                            where=where,
                            c=c,
                            na_share=nc[c]["na_share"],
                            na_share2=bc[c]["na_share"],
                        ),
                    )
                )
            elif grow > TH.missing_growth_warn and not is_service(c):
                out.append(
                    Check(
                        WARNING,
                        "more_missing",
                        _(
                            "{where}, «{c}»: пропусков {na_share:.0%} (было {na_share2:.0%})",
                            where=where,
                            c=c,
                            na_share=nc[c]["na_share"],
                            na_share2=bc[c]["na_share"],
                        ),
                    )
                )
            bcat, ncat = bc[c].get("categories"), nc[c].get("categories")
            if bcat is not None:
                gone = [x for x in bcat if x not in (ncat or [])]
                new_ = [x for x in (ncat or []) if x not in bcat]
                if gone and ncat is not None:
                    out.append(
                        Check(
                            ERROR,
                            "category_missing",
                            _("{where}, «{c}»: пропали значения {x}", where=where, c=c, x=_short(gone)),
                        )
                    )
                    pairs = suggest_renames(gone, new_)
                    if pairs:
                        out.append(
                            Check(
                                WARNING,
                                "renamed",
                                _("{where}, «{c}»: похоже, значения переименованы: ", where=where, c=c)
                                + "; ".join(f"«{a}» → «{b}» ({sc:.0f}/100)" for a, b, sc in pairs)
                                + _(
                                    ". Если это так — добавьте соответствие (операция lookup_values) "
                                    "или примите новую структуру"
                                ),
                            )
                        )
                if new_:
                    out.append(
                        Check(
                            WARNING,
                            "category_new",
                            _(
                                "{where}, «{c}»: новые значения {x} — раньше их не было",
                                where=where,
                                c=c,
                                x=_short(new_),
                            ),
                        )
                    )

        bs, ns = b.get("sheets"), n.get("sheets")
        if bs is not None and ns is not None:
            gone = [s for s in bs if s not in ns]
            new_ = [s for s in ns if s not in bs]
            if gone:
                out.append(Check(ERROR, "sheets_missing", _("{where}: пропали листы {x}", where=where, x=_short(gone))))
            if new_:
                out.append(Check(INFO, "sheets_new", _("{where}: новые листы {x}", where=where, x=_short(new_))))

        bp, np_ = b.get("periods"), n.get("periods")
        if bp and np_:
            if np_.get("max") and bp.get("max") and np_["max"] < bp["max"]:
                out.append(
                    Check(
                        ERROR,
                        "periods_lost",
                        _(
                            "{where}: последние данные за {max}, а раньше были до {max2} — периоды пропали",
                            where=where,
                            max=np_["max"],
                            max2=bp["max"],
                        ),
                    )
                )
            elif np_.get("max") and bp.get("max") and np_["max"] > bp["max"]:
                out.append(
                    Check(
                        INFO,
                        "periods_new",
                        _("{where}: данные продлились с {max} до {max2}", where=where, max=bp["max"], max2=np_["max"]),
                    )
                )
            if np_.get("min") and bp.get("min") and np_["min"] > bp["min"]:
                out.append(
                    Check(
                        WARNING,
                        "periods_start",
                        _(
                            "{where}: данные начинаются с {min}, раньше — с {min2}",
                            where=where,
                            min=np_["min"],
                            min2=bp["min"],
                        ),
                    )
                )
            new_gaps = [g for g in np_.get("gaps", []) if g not in bp.get("gaps", [])]
            if new_gaps:
                out.append(
                    Check(
                        ERROR, "periods_gaps", _("{where}: нет данных за периоды {x}", where=where, x=_short(new_gaps))
                    )
                )
            if bp.get("freq") and np_.get("freq") and bp["freq"] != np_["freq"]:
                out.append(
                    Check(
                        WARNING,
                        "freq_changed",
                        _(
                            "{where}: периодичность была {freq}, стала {freq2}",
                            where=where,
                            freq=bp["freq"],
                            freq2=np_["freq"],
                        ),
                    )
                )

        bg, ng = b.get("grid"), n.get("grid")
        if bg and ng:
            new_missing = [m for m in map(tuple, ng["missing"]) if m not in set(map(tuple, bg["missing"]))]
            if new_missing:
                out.append(
                    Check(
                        ERROR,
                        "grid_missing",
                        _(
                            "{where}: не найдено значений {x}",
                            where=where,
                            x=_short([_("{c} за {p}", c=c, p=p) for p, c in new_missing]),
                        ),
                    )
                )

    return out


def suggest_renames(
    gone: list[str], new: list[str], threshold: float = TH.rename_min_score
) -> list[tuple[str, str, float]]:
    """Пары «пропало → появилось», похожие по написанию (нечёткое сравнение)."""
    if not gone or not new:
        return []
    from rapidfuzz import fuzz

    pairs, used = [], set()
    for a in gone:
        best = max(
            (
                (b, max(fuzz.token_set_ratio(fold(a), fold(b)), fuzz.ratio(fold(a), fold(b))))
                for b in new
                if b not in used
            ),
            key=lambda x: x[1],
            default=None,
        )
        if best and best[1] >= threshold:
            pairs.append((a, best[0], best[1]))
            used.add(best[0])
    return pairs


# ---------------------------------------------------------------------------
# После запуска: новый результат против прошлого
# ---------------------------------------------------------------------------


def post_checks(result: pd.DataFrame, previous: pd.DataFrame | None, outlier_k: float = TH.outlier_k) -> list[Check]:
    out: list[Check] = []
    res = result.reset_index(drop=True)
    main = [c for c in res.columns if not is_service(c)]
    measures = [c for c in main if res[c].dtype.kind == "f"]
    keys = key_columns(res)
    if len(res) == 0:
        return [Check(ERROR, "empty_result", _("результат пустой"))]

    # пропуски, которые не объяснены пометкой «нет наблюдения»
    no_obs = res[FLAG_NOT_OBSERVED] if FLAG_NOT_OBSERVED in res.columns else pd.Series(False, index=res.index)
    for c in measures:
        bad = res[c].isna() & ~no_obs
        if bad.any():
            out.append(
                Check(
                    WARNING, "gaps", _("«{c}»: пустые значения в строках {x}", c=c, x=_short(row_keys(res[bad], keys)))
                )
            )

    if previous is None or len(previous) == 0:
        out.append(Check(INFO, "no_previous", _("прошлого результата нет — сравнивать не с чем")))
        out += _outliers(res, measures, keys, {len(res) - 1}, outlier_k)
        return out

    prev = previous.reset_index(drop=True)
    pk = key_columns(prev)
    if len(pk) != len(keys):
        out.append(Check(WARNING, "shape_changed", _("форма результата изменилась по сравнению с прошлым запуском")))
        return out
    rk, pkk = row_keys(res, keys), row_keys(prev, pk)
    if len(res) < len(prev):
        lost = [k for k in pkk if k not in set(rk)]
        out.append(
            Check(
                ERROR,
                "rows_lost",
                _("строк стало меньше: {n} вместо {n2}; пропали {x}", n=len(res), n2=len(prev), x=_short(lost)),
            )
        )
    elif len(res) > 1.5 * len(prev) + 5:
        out.append(
            Check(WARNING, "rows_jump", _("строк стало намного больше: {n} вместо {n2}", n=len(res), n2=len(prev)))
        )
    added = [k for k in rk if k not in set(pkk)]
    if added:
        out.append(Check(INFO, "rows_new", _("новые строки: {x}", x=_short(added))))

    # пересмотр ранее опубликованных значений
    pmap = {k: i for i, k in enumerate(pkk)}
    pmain = [c for c in prev.columns if not is_service(c)]
    changed, completed = [], []
    prev_incomplete = (
        prev[FLAG_INCOMPLETE].fillna(False).astype(bool)
        if FLAG_INCOMPLETE in prev.columns
        else pd.Series(False, index=prev.index)
    )
    for i, k in enumerate(rk):
        j = pmap.get(k)
        if j is None:
            continue
        bucket = completed if bool(prev_incomplete.iloc[j]) else changed
        for ci, c in enumerate(main):
            if c not in measures or ci >= len(pmain):
                continue
            a, b = res[c].iloc[i], prev[pmain[ci]].iloc[j]
            try:
                a, b = float(a), float(b)
            except (TypeError, ValueError):
                continue
            if np.isnan(a) and np.isnan(b):
                continue
            if np.isnan(a) or np.isnan(b) or not np.isclose(a, b, rtol=1e-9, atol=1e-9):
                bucket.append(_("{k}, «{c}»: было {b:.10g}, стало {a:.10g}", k=k, c=c, b=b, a=a))
    if completed:
        out.append(
            Check(
                INFO,
                "completed",
                _("уточнены ранее неполные периоды ({n}): ", n=len(completed))
                + "; ".join(completed[:4])
                + (" …" if len(completed) > 4 else ""),
            )
        )
    if changed:
        out.append(
            Check(
                WARNING,
                "revised",
                _("изменились ранее полученные значения ({n}): ", n=len(changed))
                + "; ".join(changed[:5])
                + (" …" if len(changed) > 5 else ""),
            )
        )
    fresh = {i for i, k in enumerate(rk) if k not in pmap}
    out += _outliers(res, measures, keys, fresh, outlier_k)
    return out


def _outliers(res: pd.DataFrame, measures: list[str], keys: list[str], rows: set[int], k: float) -> list[Check]:
    """Скачок к предыдущей строке намного больше обычного — только для новых строк."""
    out = []
    if not rows:
        return out
    for c in measures:
        s = res[c].astype(float)
        d = s.diff().abs()
        hist = d.drop(index=[i for i in rows if i in d.index]).dropna()  # «обычное» — по старым строкам
        if len(hist) < 3:
            continue
        med = float(np.median(hist))
        mad = float(np.median(np.abs(hist - med))) or med
        if not mad:
            continue
        limit = med + k * mad * 1.4826
        bad = [i for i in sorted(rows) if i > 0 and not np.isnan(d.iloc[i]) and d.iloc[i] > limit]
        if bad:
            labels = row_keys(res.iloc[bad], keys)
            out.append(
                Check(
                    WARNING,
                    "outlier",
                    _(
                        "«{c}»: необычно большой скачок в новых строках {x} (обычно изменение около {med:.4g})",
                        c=c,
                        x=_short(labels, 4),
                        med=med,
                    ),
                )
            )
    return out
