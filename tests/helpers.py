"""Общие помощники тестов: запись Excel-файлов, формулы, искусственный бюллетень.

Импорт в тестах: `from helpers import write_rows, write_frame, ...` (папка tests/
попадает в путь поиска модулей вместе с conftest.py).
"""

import re
import shutil
import zipfile
from pathlib import Path

import numpy as np
import openpyxl
import pandas as pd

MONTHS = ["январь", "февраль", "март", "апрель"]


def excel_value(v):
    """Значение для записи в ячейку: даты pandas → datetime, числа numpy → обычные числа."""
    if isinstance(v, pd.Timestamp):
        return v.to_pydatetime()
    if hasattr(v, "item"):
        return v.item()
    return v


def write_rows(path, rows, header=None):
    """Записать строки (и шапку, если задана) на первый лист нового файла."""
    wb = openpyxl.Workbook()
    ws = wb.active
    if header is not None:
        ws.append(list(header))
    for r in rows:
        ws.append([excel_value(v) for v in r])
    wb.save(path)


def write_frame(path, df: pd.DataFrame):
    """Записать таблицу pandas: шапка — имена столбцов."""
    write_rows(path, df.itertuples(index=False), header=df.columns)


def make_dirs(root: Path, *names: str) -> Path:
    for d in names or ("raw", "examples"):
        (root / d).mkdir(parents=True, exist_ok=True)
    return root


def add_formulas(path, formulas: dict[str, str]):
    """Вписать формулы в ячейки первого листа, сохранив вычисленные значения (как Excel при сохранении)."""
    path = Path(path)
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                xml = data.decode("utf-8")
                for addr, f in formulas.items():
                    xml, n = re.subn(rf'(<c r="{addr}"[^>]*>)(<v>)', rf"\1<f>{f}</f>\2", xml)
                    assert n == 1, addr
                data = xml.encode("utf-8")
            zout.writestr(item, data)
    shutil.move(tmp, path)


def bulletin(path, prices):
    """Бюллетень: лист на месяц, блоки «А-1», «А-3» (лишний) и «ПТ».

    prices: {месяц (1..4): {"А-1": v, "ПТ": v}}.
    """
    wb = openpyxl.Workbook()
    del wb["Sheet"]
    rng = np.random.default_rng(1)
    for m, vals in prices.items():
        name = MONTHS[m - 1]
        ws = wb.create_sheet(f"{name}_2025")
        prev = MONTHS[m - 2] if m > 1 else "декабрь"
        ws.append([f"Цены в {name} 2025 года"])
        ws.append([None, f"Средняя цена за {prev} 2025", f"1 {name}", f"28 {name}", f"Средняя цена за {name} 2025"])
        for block, key in (("Товар марки А-1", "А-1"), ("Товар марки А-3", None), ("Прочие товары", "ПТ")):
            ws.append([block])
            v = vals[key] if key else 30.0 + m
            prev_v = prices.get(m - 1, {}).get(key, v - 1) if key else v
            ws.append(["Республика", prev_v, v - 0.1, v + 0.1, v])
            ws.append(["г. Альфа", *(rng.uniform(10, 90, 4).round(2))])
    wb.save(path)


def etalon(path, prices, cols=("А-1", "ПТ")):
    """Эталон к бюллетеню: год (только в первой строке), месяц, столбцы cols."""
    write_rows(
        path,
        [
            [2025 if i == 0 else None, MONTHS[m - 1], *[vals[c] for c in cols]]
            for i, (m, vals) in enumerate(prices.items())
        ],
        header=[None, None, *cols],
    )
