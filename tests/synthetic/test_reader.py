"""Чтение искусственных файлов с типичными трудностями."""

from datetime import datetime

import openpyxl
import pandas as pd
import pytest

from madexcels.cells import CellIndex
from madexcels.profiler import profile_table
from madexcels.reader import read_file


@pytest.fixture
def bulletin(tmp_path):
    """Лист в стиле статистического бюллетеня: название, шапка в 2 строки, блоки, сноски."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "март_2024"
    ws["A1"] = "Средние цены по городам в марте 2024 года"
    ws.merge_cells("A1:E1")
    ws["A2"] = "(ед. за штуку)"
    ws["C3"], ws["D3"], ws["E3"] = "Средняя цена за февраль 2024", "1 марта", "Средняя цена за март 2024"
    ws["C4"], ws["D4"], ws["E4"] = "Average for February 2024", "March 1", "Average for March 2024"
    ws["A6"] = "Товар А-1"
    rows = [
        ("Итого", "Total", 50.0, 51.0, 51.5),
        ("г. Альфа", "Alfa", 49.0, 50.0, "-"),
        ("г. Бета", "Beta", "1 050,5", 52, 53),
    ]
    r = 7
    for row in rows:
        for c, v in enumerate(row, start=1):
            ws.cell(r, c, v)
        r += 1
    ws.cell(r, 1, "Прочие товары")
    r += 1
    for row in [("Итого", "Total", 60.0, 61.0, 62.0), ("г. Альфа", "Alfa", 59.0, 60.0, 61.0)]:
        for c, v in enumerate(row, start=1):
            ws.cell(r, c, v)
        r += 1
    ws.cell(r + 1, 1, "- - Товар не наблюдается.")
    ws.cell(r + 2, 1, "1 Рассчитано по формуле.")
    p = tmp_path / "bulletin.xlsx"
    wb.save(p)
    return p


def test_bulletin_layout(bulletin):
    pf = read_file(bulletin)
    ps = pf.sheets[0]
    reg = ps.regions[0]
    assert reg.period.key() == "2024-03"
    assert reg.header_rows == [2, 3]
    assert reg.title_rows == [0, 1]
    assert reg.label_cols == [0, 1]
    assert reg.value_cols == [2, 3, 4]
    assert list(dict.fromkeys(reg.block_of_row.values())) == ["Товар А-1", "Прочие товары"]
    assert len(reg.data_rows) == 5
    assert len(ps.notes) == 2

    t = ps.tables[0]
    assert "блок" in t.columns
    # «1 050,5» прочитано как число, «-» — как пропуск
    assert t.iloc[2, 4] == pytest.approx(1050.5)
    assert pd.isna(t.iloc[1, 6])


def test_bulletin_cell_periods(bulletin):
    idx = CellIndex.from_files([read_file(bulletin)])
    f = idx.frame
    assert set(f[f.c == 2].period) == {"2024-02"}  # из шапки столбца
    assert set(f[f.c == 3].period) == {"2024-03-01"}  # «1 марта» + год листа
    hit = idx.find(1050.5)
    assert len(hit) == 1 and hit.iloc[0].block == "Товар А-1"
    assert idx.find(1050.5).iloc[0].note == "число из текста"


def test_hierarchical_year_and_profile(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([None, None, "А", "Б"])
    months = ["январь", "февраль", "март"]
    for y in (2024, 2025):
        for i, m in enumerate(months):
            ws.append([y if i == 0 else None, m, 1.5 + i, 2.5 + i])
    p = tmp_path / "t.xlsx"
    wb.save(p)
    ps = read_file(p).sheets[0]
    t = ps.tables[0]
    assert list(t["[A]"]) == [2024] * 3 + [2025] * 3
    prof = profile_table(t)
    assert prof.column("[A]").kind == "year"
    assert prof.column("[B]").kind == "month"
    assert ["[A]", "[B]"] in prof.keys
    idx = CellIndex.from_files([read_file(p)])
    v = idx.frame[idx.frame.role == "value"]
    assert v.period.iloc[0] == "2024-01" and v.period.iloc[-1] == "2025-03"


def test_daily_dates_with_text_date_and_notes(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "2009"
    ws.append(["дата*", "USD", "10 BEF"])
    ws.append([datetime(2009, 1, 1), 39.4, 1.1])
    ws.append([datetime(2009, 1, 8), 39.5, 1.2])
    ws.append(["26.12.09**", 44.09, 1.3])
    ws.append(["* - курсы действуют с указанных дат"])
    p = tmp_path / "rates.xlsx"
    wb.save(p)
    ps = read_file(p).sheets[0]
    t = ps.tables[0]
    assert t["дата*"].iloc[-1] == pd.Timestamp(2009, 12, 26)
    assert ps.notes == ["* - курсы действуют с указанных дат"]
    idx = CellIndex.from_files([read_file(p)])
    assert idx.find(44.09).iloc[0].period == "2009-12-26"


def test_csv_semicolon_decimal_comma(tmp_path):
    p = tmp_path / "data.csv"
    p.write_text("Регион;Значение\nСевер;1 234,5\nЮг;12,25\n", encoding="cp1251")
    t = read_file(p).sheets[0].tables[0]
    assert list(t["Значение"]) == [1234.5, 12.25]
    assert list(t["Регион"]) == ["Север", "Юг"]


def test_formulas_are_kept(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["a", "b", "сумма"])
    ws.append([1, 2, "=A2+B2"])
    p = tmp_path / "f.xlsx"
    wb.save(p)
    g = read_file(p).sheets[0].grid
    assert g.formulas[(1, 2)] == "=A2+B2"


def test_source_file_not_modified(bulletin):
    before = bulletin.read_bytes()
    read_file(bulletin)
    assert bulletin.read_bytes() == before


def test_two_tables_side_by_side_and_stacked(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    # слева две таблицы одна под другой, справа через пустой столбец — третья
    ws.append(["Таблица 1. Население", None, None, None, "Таблица 3. Цены"])
    ws.append(["Регион", "2024", "2025", None, "Товар", "Цена"])
    ws.append(["Север", 1.5, 1.6, None, "Хлеб", 30.0])
    ws.append(["Юг", 2.5, 2.7, None, "Молоко", 80.0])
    ws.append([])
    ws.append([])
    ws.append(["Таблица 2. ВВП"])
    ws.append(["Регион", "ВВП"])
    ws.append(["Север", 10.0])
    ws.append(["Юг", 20.0])
    ws.append(["Источник: условный"])
    p = tmp_path / "multi.xlsx"
    wb.save(p)
    ps = read_file(p).sheets[0]
    assert len(ps.regions) == 3 and len(ps.tables) == 3
    names = sorted(tuple(t.columns[1:]) for t in ps.tables)
    assert names == [("Регион", "2024", "2025"), ("Регион", "ВВП"), ("Товар", "Цена")]
    t2 = next(t for t in ps.tables if "ВВП" in t.columns)
    assert t2["ВВП"].tolist() == [10.0, 20.0]
    assert any("таблица" in w for w in ps.regions[0].warnings)
    idx = CellIndex.from_files([read_file(p)])
    assert idx.find(80.0).iloc[0].addr == "F4"


def test_large_xlsx_is_streamed(tmp_path, monkeypatch):
    from madexcels.reader import io as rio

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["k", "v"])
    for i in range(50):
        ws.append([f"r{i}", float(i)])
    p = tmp_path / "big.xlsx"
    wb.save(p)
    monkeypatch.setattr(rio, "LARGE_XLSX_BYTES", 10)  # «большой» для теста
    pf = read_file(p)
    assert len(pf.sheets[0].tables[0]) == 50
    assert any("потоково" in w for w in pf.warnings)
