"""Генерация самостоятельного Python-скрипта из сценария.

Скрипт собирается из:
- параметров сценария (вверху, их можно править руками);
- функций load() / transform() / save() — строки шагов — те же вызовы функций
  runtime.py (registry.render), которыми программа выполняет сценарий;
- копий нужных функций из ops/runtime.py (внизу).

Скрипт не импортирует программу MADexcels: нужны только pandas, numpy,
openpyxl (и xlrd для старых .xls).
"""

from __future__ import annotations

import inspect
import textwrap
from datetime import datetime
from pathlib import Path

import jinja2

from .. import __version__
from ..dictionary import PLUGINS
from ..i18n import use_language
from ..knowledge import script_lines
from ..model import Scenario
from ..ops import registry
from ..ops import runtime as rt
from ..ops.engine import describe_step, step_code

_TEMPLATE = (Path(__file__).parent / "templates" / "script.py.j2").read_text(encoding="utf-8")
_PRELUDE_START = "# --- prelude start ---"
_PRELUDE_END = "# --- prelude end ---"


def _prelude() -> tuple[str, str]:
    """Импорты и константы из начала runtime.py."""
    src = Path(rt.__file__).read_text(encoding="utf-8")
    body = src[src.index(_PRELUDE_START) + len(_PRELUDE_START) : src.index(_PRELUDE_END)].strip("\n")
    lines = body.splitlines()
    imports = [ln for ln in lines if ln.startswith(("import ", "from "))]
    rest = "\n".join(ln for ln in lines if not ln.startswith(("import ", "from "))).strip("\n")
    return "\n".join(imports), rest


def _helper_closure(names: list[str]) -> list[str]:
    seen: set[str] = set()
    stack = list(names)
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        stack.extend(rt.HELPER_DEPS.get(n, []))

    # порядок — как в runtime.py, затем функции словаря по имени, чтобы скрипт был стабильным
    def key(n):
        fn = getattr(rt, n)
        if getattr(fn, "_madexcels_plugin", False):
            return (1, 0, n)
        return (0, inspect.getsourcelines(fn)[1], n)

    return sorted(seen, key=key)


def _source(name: str) -> str:
    """Текст функции для скрипта; у функций словаря — без декоратора @operation."""

    if name in PLUGINS:
        return PLUGINS[name].source
    return inspect.getsource(getattr(rt, name)).rstrip()


def _comment(text: str, width: int = 96) -> list[str]:
    out = []
    for para in text.splitlines() or [""]:
        out.extend(textwrap.wrap(para, width=width) or [""])
    return out


def _split_top_level(s: str) -> list[str]:
    """Разделить текст аргументов по запятым верхнего уровня (вне скобок и строк)."""
    parts, depth, quote, buf, i = [], 0, None, [], 0
    while i < len(s):
        ch = s[i]
        buf.append(ch)
        if quote:
            if ch == "\\":
                buf.append(s[i + 1])
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            buf.pop()
            parts.append("".join(buf).strip())
            buf = []
        i += 1
    if "".join(buf).strip():
        parts.append("".join(buf).strip())
    return parts


def _wrap_call(line: str, width: int = 100) -> list[str]:
    """Длинный вызов `x = f(a, b=1, ...)` → по аргументу на строку."""
    if len(line) <= width or "\n" in line or not line.endswith(")"):
        return [line]
    k = line.find("(")
    if k < 0:
        return [line]
    head, inner = line[: k + 1], line[k + 1 : -1]
    args = _split_top_level(inner)
    if len(args) < 2:
        return [line]
    return [head] + [f"    {a}," for a in args] + [")"]


def _step_block(no: int, step) -> list[str]:
    lines = [f"# Шаг {no}. {ln}" if i == 0 else f"#   {ln}" for i, ln in enumerate(_comment(describe_step(step) + "."))]
    if step.comment:
        lines += [f"#   Почему: {ln}" if i == 0 else f"#   {ln}" for i, ln in enumerate(_comment(step.comment))]
    for ln in step_code(step).splitlines():
        lines += _wrap_call(ln)
    return lines


def generate_script(scenario: Scenario, filename: str | None = None) -> str:
    """Текст самостоятельного скрипта. Скрипт всегда по-русски, на каком бы языке ни работала программа:
    он живёт отдельно от неё, и один сценарий должен давать один и тот же .py."""
    with use_language("ru"):
        return _render_script(scenario, filename)


def _render_script(scenario: Scenario, filename: str | None) -> str:
    load_steps, transform_steps, helpers = [], [], ["save_excel"]
    for no, step in enumerate(scenario.steps, start=1):
        spec = registry.get(step.op)
        helpers += spec.helpers
        (load_steps if spec.kind == registry.LOAD else transform_steps).append((no, step))

    params = []
    entries = scenario.param_entries()
    if "OUTPUT" not in entries:
        entries["OUTPUT"] = {
            "value": f"output/{scenario.name}.xlsx",
            "kind": "path",
            "comment": "куда сохранить результат",
        }
    for name, e in entries.items():
        val = f"BASE / {e['value']!r}" if e["kind"] == "path" else registry.lit(e["value"])
        params.append({"name": name, "value": val, "comment": e["comment"]})

    imports, constants = _prelude()

    extra = script_lines()
    if extra:
        constants = constants + "\n\n" + extra
    helper_src = [_source(n) for n in _helper_closure(helpers)]

    env = jinja2.Environment(
        undefined=jinja2.StrictUndefined, trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True
    )
    text = env.from_string(_TEMPLATE).render(
        sc=scenario,
        filename=filename or f"{scenario.name}.py",
        generated=datetime.now().strftime("%Y-%m-%d %H:%M"),
        version=__version__,
        steps=[(no, describe_step(s)) for no, s in enumerate(scenario.steps, start=1)],
        params=params,
        load_blocks=[_step_block(no, s) for no, s in load_steps],
        load_outputs=[s.output for _, s in load_steps],
        transform_blocks=[_step_block(no, s) for no, s in transform_steps],
        result=scenario.result_name,
        imports=imports,
        constants=constants,
        helpers=helper_src,
    )
    compile(text, filename or "<сценарий>", "exec")  # скрипт обязан быть синтаксически верным
    return text


def save_scenario(scenario: Scenario, folder: str | Path) -> tuple[Path, Path]:
    """Сохранить описание шагов (JSON) и сгенерированный скрипт рядом."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    js = folder / f"{scenario.name}.json"
    py = folder / f"{scenario.name}.py"
    scenario.save(js)
    py.write_text(generate_script(scenario, py.name), encoding="utf-8")
    return js, py
