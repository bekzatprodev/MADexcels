"""Паттерн: в эталоне «Всего» = сумма нескольких столбцов строки (Зерно + Овощи + Фрукты).

Пример паттерна словаря. Новый паттерн — новый файл в этой папке
(удобнее всего скопировать _шаблон.py). Проверка: python -m madexcels dictionary
"""

import itertools

from madexcels.dictionary import operation


@operation(
    title="Сумма столбцов строки",
    params={"columns": "какие столбцы сложить", "out": "имя нового столбца"},
    describe="Сложить {columns} в каждой строке → «{out}»",
    column_params=["columns"],
    cost=1.1,
    example=dict(
        table={"a": [1.0, 2.0], "b": [10.0, None], "c": [100.0, 300.0]},
        params={"columns": ["a", "b", "c"], "out": "s"},
        expect={"s": [111.0, 302.0]},
    ),
)
def sum_columns(df, columns, out):
    res = df.copy()
    res[out] = res[list(columns)].sum(axis=1, min_count=1)
    return res


@sum_columns.propose
def _(ctx):
    # сумма трёх и более столбцов (сумму двух программа уже умеет)
    for k in (3, 4, 5):
        for combo in itertools.combinations(ctx.numeric_columns[:10], k):
            if ctx.fits(ctx.table[list(combo)].sum(axis=1, min_count=1)):
                yield {"columns": list(combo), "out": "сумма"}, f"сумма {', '.join(combo)} даёт нужные значения"
