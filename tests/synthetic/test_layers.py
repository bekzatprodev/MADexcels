"""Слои зависимостей: модуль не импортирует модули из слоёв выше себя.

Слои — снизу вверх (ниже — то, от чего зависят все остальные). Описание — в ARCHITECTURE.md, «Слои».
Импорт внутри функции разрешён только из своего слоя (и в интерфейсах cli/web — ради быстрого запуска);
импорт нижних слоёв пишется в начале файла.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

LAYERS = [
    (
        "основа",
        [
            "madexcels",
            "madexcels.config",
            "madexcels.i18n",
            "madexcels.text",
            "madexcels.periods",
            "madexcels.names",
            "madexcels.model",
            "madexcels.ops.runtime",
            "madexcels.quality",
        ],
    ),
    ("чтение", ["madexcels.reader", "madexcels.cells", "madexcels.profiler"]),
    ("знания", ["madexcels.knowledge"]),
    ("операции", ["madexcels.ops", "madexcels.codegen", "madexcels.dictionary"]),
    ("сопоставление", ["madexcels.matcher"]),
    ("проверка", ["madexcels.verify"]),
    ("поиск сценария", ["madexcels.synth"]),
    ("запуск", ["madexcels.runner"]),
    ("интерфейсы", ["madexcels.cli", "madexcels.web", "madexcels.__main__"]),
]


def layer(mod: str) -> int:
    best = None
    for i, (_, prefixes) in enumerate(LAYERS):
        for p in prefixes:
            if (mod == p or mod.startswith(p + ".")) and (best is None or len(p) > best[1]):
                best = (i, len(p))
    assert best is not None, f"модуль {mod} не отнесён ни к одному слою — добавьте его в LAYERS"
    return best[0]


def imports():
    """(модуль, импортируемый модуль, внутри функции?, строка) для всех импортов внутри пакета."""
    for p in sorted((ROOT / "madexcels").rglob("*.py")):
        rel = p.relative_to(ROOT)
        mod = ".".join(rel.with_suffix("").parts).replace(".__init__", "")
        pkg = mod if p.name == "__init__.py" else mod.rsplit(".", 1)[0]
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ImportFrom):
                continue
            if node.level == 0 and not (node.module or "").startswith("madexcels"):
                continue
            if node.level:
                parts = pkg.split(".")
                target = ".".join(parts[: len(parts) - (node.level - 1)] + ([node.module] if node.module else []))
            else:
                target = node.module
            for a in node.names:
                sub = f"{target}.{a.name}"
                sub_path = ROOT / Path(*sub.split("."))
                is_mod = sub_path.with_suffix(".py").exists() or (sub_path / "__init__.py").exists()
                yield mod, sub if is_mod else target, node.col_offset > 0, node.lineno


def test_every_module_has_a_layer():
    for mod, _, _, _ in imports():
        layer(mod)


def test_no_imports_from_higher_layers():
    bad = [
        f"{m} → {t} ({LAYERS[layer(m)][0]} → {LAYERS[layer(t)][0]}), строка {ln}"
        for m, t, _, ln in imports()
        if layer(t) > layer(m)
    ]
    assert not bad, "импорт из слоя выше:\n" + "\n".join(bad)


def test_lower_layers_imported_at_top_of_file():
    bad = [
        f"{m} → {t}, строка {ln}"
        for m, t, lazy, ln in imports()
        if lazy and layer(t) < layer(m) and LAYERS[layer(m)][0] != "интерфейсы"
    ]
    assert not bad, "импорт нижнего слоя внутри функции — перенесите в начало файла:\n" + "\n".join(bad)
