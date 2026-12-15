"""Поиск по агрегации: значение эталона = итог по более подробным данным.

Ряд — это ячейки сырых данных с одинаковыми подписями, кроме периода
(например, один и тот же столбец на всех листах-годах обоих файлов, по дням). Для каждого
ряда, подходящего по диапазону значений, считаются итоги за период эталона
теми же функциями, что и в сценарии (runtime.resample_period), и
сравниваются с эталоном — точно или после округления.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ..config import DEFAULTS as TH
from ..i18n import Labels, _
from ..ops import runtime as rt
from .target import TargetTable

FUNCS = ["mean", "last", "first", "sum", "min", "max", "median", "geomean", "count"]
FUNC_TEXT = Labels(
    {
        "mean": "среднее",
        "last": "последнее значение",
        "first": "первое значение",
        "sum": "сумма",
        "min": "минимум",
        "max": "максимум",
        "median": "медиана",
        "geomean": "среднее геометрическое",
        "count": "количество",
    }
)
FREQ_OF = {"month": "M", "quarter": "Q", "year": "Y"}


@dataclass
class Series:
    key: str
    label: str  # подпись ряда для человека
    cells: pd.DataFrame  # ячейки индекса
    data: pd.DataFrame  # дата, значение (по возрастанию даты, повторы — из более позднего файла)
    files: list[str] = field(default_factory=list)


@dataclass
class AggMatch:
    series: Series
    func: str
    fill: str | None  # None или "ffill_calendar"
    rounding: dict | None  # {"digits": 4, "mode": "half_even"} или None
    matched: int
    total: int

    @property
    def coverage(self) -> float:
        return self.matched / self.total if self.total else 0.0

    def describe(self) -> str:
        how = FUNC_TEXT.get(self.func, self.func)
        if self.fill == "ffill_calendar":
            how += _(" по всем календарным дням (значение действует до следующего)")
        else:
            how += _(" по наблюдениям")
        r = ""
        if self.rounding:
            r = (
                _(", округление до {digits} знаков (", digits=self.rounding["digits"])
                + {
                    "half_even": _("половина — к чётной"),
                    "half_up": _("половина — вверх"),
                    "binary": _("как round() в Python"),
                }[self.rounding["mode"]]
                + ")"
            )
        return _("{how} ряда «{label}» за период{r}", how=how, label=self.series.label, r=r)


def build_series(index_frame: pd.DataFrame, file_order: list[str], grans: tuple = ("day",)) -> list[Series]:
    """Ряды из индекса ячеек: по дням (и по месяцам, если эталон по кварталам или годам)."""
    f = index_frame[(index_frame.role == "value") & (index_frame.granularity.isin(grans))]
    if f.empty:
        return []
    keep_row = f.period_source != "подпись строки"
    keep_col = f.period_source != "шапка столбца"
    key = (
        f.block
        + " § "
        + f.row_label.where(keep_row, "")
        + " § "
        + f.col_label.where(keep_col, "")
        + f.granularity.map(lambda g: " § по месяцам" if g == "month" else "")
    )
    f = f.assign(_key=key, _order=f.file.map({n: i for i, n in enumerate(file_order)}).fillna(len(file_order)))
    out = []
    for k, g in f.groupby("_key", sort=False):
        g = g.sort_values(["_order", "sheet", "r"], kind="stable")
        known = g.period.where(~g.period.astype(str).str.startswith("?"))  # без года — не на шкалу времени
        dates = pd.to_datetime(known, errors="coerce", format="mixed")
        d = pd.DataFrame({"дата": dates.to_numpy(), "v": g.value.to_numpy()}).dropna(subset=["дата"])
        d = d.drop_duplicates("дата", keep="last").sort_values("дата").reset_index(drop=True)
        if len(d) < 2:
            continue
        label = " / ".join(p for p in k.split(" § ") if p)
        out.append(Series(k, label, g, d, list(dict.fromkeys(g.file))))
    return out


def _compare(calc: np.ndarray, target: np.ndarray, digits: int) -> tuple[int, dict | None]:
    ok = np.isclose(calc, target, rtol=1e-12, atol=1e-12)
    best, rounding = int(ok.sum()), None
    if digits < 10 and best < len(target):
        for mode in ("half_even", "half_up", "binary"):
            r = rt.round_values(pd.DataFrame({"v": calc}), ["v"], digits, mode)["v"].to_numpy()
            n = int(np.isclose(r, target, rtol=0, atol=1e-12).sum())
            if n > best:
                best, rounding = n, {"digits": digits, "mode": mode}
    return best, rounding


def match_aggregate(
    t: TargetTable, col: str, series: list[Series], min_coverage: float = TH.aggregate_min_coverage
) -> list[AggMatch]:
    if t.granularity not in FREQ_OF:
        return []
    freq = FREQ_OF[t.granularity]
    tv = t.values(col)
    # период без года («?-01» — «январь» без года) нельзя поставить на шкалу времени
    mask = ~np.isnan(tv) & np.array([bool(p) and not p.startswith("?") for p in t.periods])
    if not mask.any():
        return []
    tper = pd.PeriodIndex([p for p, m in zip(t.periods, mask) if m], freq=freq)
    tvals = tv[mask]
    lo, hi = np.nanmin(tvals), np.nanmax(tvals)
    digits = t.decimals(col)
    out: list[AggMatch] = []
    for s in series:
        v = s.data.v
        # отсечение: средние, крайние и т. п. лежат внутри диапазона ряда (с запасом на округление);
        # иначе имеет смысл проверить только сумму и количество
        tol = 10 ** -min(digits, 9)
        inside = v.min() <= lo + tol and v.max() >= hi - tol
        for fill in (None, "ffill_calendar"):
            if inside:
                funcs = FUNCS if fill is None else ["mean", "last", "geomean"]
            elif fill is None:
                funcs = ["sum", "count"]
            else:
                continue
            aggs = {fn: ["v", fn] for fn in funcs}
            res = rt.resample_period(s.data, date="дата", aggs=aggs, freq=freq, fill=fill)
            res.index = pd.PeriodIndex(res["дата"], freq=freq)
            res = res.reindex(tper)
            for fn in funcs:
                n, rounding = _compare(res[fn].to_numpy(dtype=float), tvals, digits)
                if n / len(tvals) >= min_coverage:
                    out.append(AggMatch(s, fn, fill, rounding, n, len(tvals)))
    # лучшие: больше совпадений, без округления, без растягивания, проще функция
    out.sort(key=lambda a: (-a.matched, a.rounding is not None, a.fill is not None, FUNCS.index(a.func)))
    return out
