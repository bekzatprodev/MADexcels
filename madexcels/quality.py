"""Метки качества: что в результате неполно, неточно или требует внимания.

Источники меток:
- служебные столбцы-пометки результата (имя начинается с «_», тип bool):
  «_неполный_период», «_нет_наблюдения», «_ручное_значение»;
- замечания шагов чтения (например, противоречивые строки шапки в источнике);
- сверка с эталоном: значения, совпавшие только в пределах допуска;
- решения, принятые по слабому сигналу (нечёткое совпадение названий).
"""

from __future__ import annotations

import pandas as pd

from .i18n import N_, Labels, _, translate
from .model import (
    Q_INCOMPLETE_PERIOD,
    Q_MANUAL,
    Q_NEEDS_CONFIRMATION,
    Q_NOT_OBSERVED,
    Q_TOLERANCE,
    QualityFlag,
)
from .names import FLAG_INCOMPLETE, FLAG_MANUAL, FLAG_NOT_OBSERVED, is_service

FLAG_COLUMNS = {
    FLAG_INCOMPLETE: (Q_INCOMPLETE_PERIOD, N_("период покрыт данными не полностью")),
    FLAG_NOT_OBSERVED: (Q_NOT_OBSERVED, N_("в источнике «-»: нет наблюдения (это не ноль)")),
    FLAG_MANUAL: (Q_MANUAL, N_("значение подставлено вручную: из источников не воспроизводится")),
}
Q_SOURCE_WARNING = "source_warning"

KIND_TEXT = Labels(
    {
        Q_INCOMPLETE_PERIOD: "неполный период",
        Q_NOT_OBSERVED: "нет наблюдения",
        Q_MANUAL: "ручное значение",
        Q_TOLERANCE: "совпало в пределах допуска",
        Q_NEEDS_CONFIRMATION: "требует подтверждения",
        Q_SOURCE_WARNING: "замечание к источнику",
        "source_warning_outside": "замечания вне периода результата",
    }
)


def row_label(df: pd.DataFrame, i: int) -> str:
    """Подпись строки результата: значения первых не служебных столбцов-подписей."""
    parts = []
    for c in df.columns:
        if is_service(c):
            continue
        if df[c].dtype.kind == "f":  # дошли до показателей
            break
        v = df[c].iloc[i]
        parts.append(v.strftime("%Y-%m-%d").removesuffix("-01") if isinstance(v, pd.Timestamp) else str(v))
    return " | ".join(parts) or _("строка {x}", x=i + 1)


def flags_from_result(df: pd.DataFrame) -> list[QualityFlag]:
    out = []
    for col, (kind, text) in FLAG_COLUMNS.items():
        if col in df.columns:
            for i in [int(x) for x in df.index[df[col].fillna(False).astype(bool)]]:
                pos = df.index.get_loc(i)
                out.append(QualityFlag(kind, translate(text), row_label(df, pos)))
    # прочие пометки (bool, имя с «_») — общей формулировкой
    for col in df.columns:
        if is_service(col) and col not in FLAG_COLUMNS and df[col].dtype == bool:
            for pos in [df.index.get_loc(i) for i in df.index[df[col]]]:
                out.append(QualityFlag(col.strip("_"), _("пометка «{col}»", col=col), row_label(df, pos)))
    return out


def flags_from_issues(issues: list[str]) -> list[QualityFlag]:
    return [QualityFlag(Q_SOURCE_WARNING, i) for i in issues]


def summarize(flags: list[QualityFlag]) -> list[str]:
    """Короткая сводка: вид → сколько и где (первые несколько)."""
    by: dict[str, list[QualityFlag]] = {}
    for f in flags:
        by.setdefault(f.kind, []).append(f)
    lines = []
    for kind, fs in by.items():
        where = [f.where for f in fs if f.where]
        sample = ", ".join(dict.fromkeys(where[:5]))
        more = _(" и ещё {x}", x=len(where) - 5) if len(where) > 5 else ""
        if not where:
            msgs = "; ".join(dict.fromkeys(f.message for f in fs[:3]))
            lines.append(
                f"{KIND_TEXT.get(kind, kind)}: {msgs}" + (_(" и ещё {x}", x=len(fs) - 3) if len(fs) > 3 else "")
            )
            continue
        lines.append(f"{KIND_TEXT.get(kind, kind)}: {len(fs)}" + (f" ({sample}{more})" if sample else ""))
    return lines
