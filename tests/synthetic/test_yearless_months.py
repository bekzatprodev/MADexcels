"""Месяцы без года («январь», «февраль») в эталоне и источниках: сопоставление не падает.

Раньше период «?-01» (январь без года) попадал на шкалу времени и ломал поиск агрегатов,
а период из шапки столбца («январь | февраль | март») приписывался строке эталона.
"""

import numpy as np
import pandas as pd
from helpers import write_frame
from openpyxl import Workbook

from madexcels.matcher import match_task
from madexcels.model import ExamplePair, Task
from madexcels.synth.draft import build_draft

REG = ["Бишкек", "Ош", "Чуй", "Нарын"]
MON = ["январь", "февраль", "март"]


def _dirs(root):
    for d in ("raw", "examples"):
        (root / d).mkdir(exist_ok=True)


def test_months_in_columns_and_sheets(tmp_path):
    _dirs(tmp_path)
    g = np.random.default_rng(1)
    sheets = {m: pd.DataFrame({"Регион": REG, "Сумма": np.round(g.uniform(10, 99, 4), 1)}) for m in MON}
    wb = Workbook()
    wb.remove(wb.active)
    for name, df in sheets.items():
        ws = wb.create_sheet(name)
        ws.append(list(df.columns))
        for row in df.itertuples(index=False):
            ws.append(list(row))
    wb.save(tmp_path / "raw/m.xlsx")
    et = pd.DataFrame({"Регион": REG, **{m: sheets[m]["Сумма"].values for m in MON}})
    write_frame(tmp_path / "examples/e.xlsx", et)
    task = Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/m.xlsx"])])

    rep = match_task(task, tmp_path)  # раньше: DateParseError «?-01»
    assert all(p == "" for p in rep.target.periods)  # месяцы — в столбцах, не в строках
    build_draft(rep, tmp_path, search_time=5)


def test_months_in_rows_without_year(tmp_path):
    _dirs(tmp_path)
    g = np.random.default_rng(2)
    src = pd.DataFrame({"Месяц": MON * 2, "Сумма": np.round(g.uniform(10, 99, 6), 1)})
    write_frame(tmp_path / "raw/s.xlsx", src)
    et = src.groupby("Месяц", sort=False, as_index=False)["Сумма"].sum()
    write_frame(tmp_path / "examples/e.xlsx", et)
    task = Task("t", examples=[ExamplePair("examples/e.xlsx", ["raw/s.xlsx"])])
    rep = match_task(task, tmp_path)  # раньше: DateParseError «?-01»
    build_draft(rep, tmp_path, search_time=5)
