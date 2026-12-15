"""Сценарии из кода: пользователь вставляет Python-код (например, написанный ИИ), программа его запускает.

Второй режим работы рядом со «сценариями по примерам». Когда перебор не находит
цепочку или задача слишком особенная, пользователь описывает её ИИ на стороне
(ChatGPT, Claude и т. п.), получает код и вставляет его в окно программы.

Договорённость о коде одна — функция `process(files)`:

    def process(files):
        # files: {"ключ": Path к файлу}, ключи задаются в сценарии
        df = pd.read_excel(files["sales"], header=2)
        return df.groupby("Регион", as_index=False)["Сумма"].sum()

- на входе словарь «ключ → путь к файлу» (pathlib.Path): код сам читает файлы
  как ему нужно — сырые таблицы часто с многоэтажными шапками;
- на выходе таблица pandas (DataFrame или Series) или словарь «имя листа → таблица»;
- внутри уже доступны pd, np, re, Path, datetime, date; остальное импортируется в коде.

Сценарий хранится в custom/<имя>.json: код, описание задачи и входные файлы.
Ключи файлов постоянны, поэтому на новых данных достаточно подставить другой
файл под тот же ключ. Запуск сохраняет результат в output/, журнал — в logs/.

Код выполняется внутри программы с правами пользователя — как любой скрипт,
который он запустил бы сам. Программа предупреждает об этом на странице кода.
"""

from __future__ import annotations

import ast
import contextlib
import io
import json
import linecache
import re
import threading
import time
import traceback
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .config import Paths
from .i18n import _
from .reader.io import read_grids
from .runner import _file_info

NAME_RX = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,40}$")
KEY_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")  # ключ файла: обычное имя Python
RESULT_SHEET = "Результат"  # лист результата, если process() вернула одну таблицу (данные не переводятся)
STDOUT_LIMIT = 20_000  # сколько символов print() сохранять в журнале и показывать

TEMPLATE = '''def process(files):
    """files: {"ключ": путь к файлу}. Вернуть таблицу pandas или {"лист": таблица}."""
    first = next(iter(files.values()))
    df = pd.read_excel(first)
    return df
'''

_RUN_LOCK = threading.Lock()  # print() перехватывается через sys.stdout — по одному запуску за раз


@dataclass
class InputFile:
    key: str  # имя, по которому код обращается к файлу: files["key"]
    file: str  # путь от корня проекта: raw/январь.xlsx


@dataclass
class CodeScenario:
    name: str
    title: str = ""
    goal: str = ""  # что нужно получить — словами; попадает в промпт для ИИ
    code: str = TEMPLATE
    inputs: list[InputFile] = field(default_factory=list)
    version: int = 1
    created: str = ""
    updated: str = ""

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.now().isoformat(timespec="seconds")
        self.created = self.created or now
        self.updated = now
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> CodeScenario:
        d = json.loads(path.read_text(encoding="utf-8"))
        d["inputs"] = [InputFile(**i) for i in d.get("inputs", [])]
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})

    def files(self) -> dict[str, str]:
        return {i.key: i.file for i in self.inputs}


def folder(paths: Paths) -> Path:
    return paths.root / "custom"


def scenario_path(paths: Paths, name: str) -> Path:
    return folder(paths) / f"{name}.json"


def list_scenarios(paths: Paths) -> list[CodeScenario]:
    out = []
    for p in sorted(folder(paths).glob("*.json")) if folder(paths).exists() else []:
        with contextlib.suppress(Exception):  # повреждённый файл не ломает список
            out.append(CodeScenario.load(p))
    return out


def default_key(file_name: str, taken: set[str]) -> str:
    """Ключ файла по его имени: латиница, цифры и «_»; имя кириллицей → file, file2…"""
    stem = re.sub(r"[^A-Za-z0-9_]+", "_", Path(file_name).stem).strip("_").lower()
    if not KEY_RX.match(stem):
        stem = "file"
    key, n = stem, 2
    while key in taken:
        key, n = f"{stem}{n}", n + 1
    return key


# ---------------------------------------------------------------------------
# Проверка кода
# ---------------------------------------------------------------------------


def check_code(code: str) -> list[str]:
    """Ошибки, из-за которых код не запустится: синтаксис и наличие process(files)."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [_("Синтаксическая ошибка в строке {line}: {msg}", line=e.lineno or "?", msg=e.msg)]
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "process"]
    if not funcs:
        return [_("В коде нет функции process(files) — программа вызывает именно её.")]
    a = funcs[-1].args
    if len(a.posonlyargs) + len(a.args) < 1 and not a.vararg:
        return [_("Функция process должна принимать один аргумент: process(files).")]
    return []


# ---------------------------------------------------------------------------
# Запуск
# ---------------------------------------------------------------------------


@dataclass
class CodeRun:
    ok: bool
    sheets: dict[str, pd.DataFrame] = field(default_factory=dict)
    stdout: str = ""
    error: str = ""  # текст ошибки для пользователя (с трассировкой по его коду)
    seconds: float = 0.0
    files: dict[str, str] = field(default_factory=dict)  # ключ → путь, на которых запускали
    output: str | None = None  # имя файла в output/
    log: str | None = None  # имя журнала в logs/


def _namespace() -> dict[str, Any]:
    return {
        "__name__": "madexcels_user_code",
        "pd": pd,
        "np": np,
        "re": re,
        "Path": Path,
        "datetime": datetime,
        "date": date,
    }


def _normalize(result: Any) -> dict[str, pd.DataFrame]:
    if isinstance(result, pd.Series):
        result = result.to_frame()
    if isinstance(result, pd.DataFrame):
        return {RESULT_SHEET: result}
    if isinstance(result, dict) and result:
        out = {}
        for k, v in result.items():
            if isinstance(v, pd.Series):
                v = v.to_frame()
            if not isinstance(v, pd.DataFrame):
                raise TypeError(_("Лист «{k}»: нужна таблица pandas, а получено {t}.", k=k, t=type(v).__name__))
            out[_sheet_name(str(k), out)] = v
        return out
    raise TypeError(
        _(
            "process() должна вернуть таблицу pandas или словарь «лист → таблица», а вернула {t}.",
            t=type(result).__name__,
        )
    )


def _sheet_name(name: str, taken: dict) -> str:
    s = re.sub(r"[\[\]:*?/\\]", "_", name).strip() or "Лист"
    s = s[:31]
    base, n = s, 2
    while s in taken:
        s = f"{base[:28]}_{n}"
        n += 1
    return s


def _user_traceback(exc: BaseException, fname: str) -> str:
    """Трассировка только по коду пользователя: строки программы ему не нужны."""
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == fname]
    lines = []
    for f in frames:
        lines.append(_("строка {line}, в {func}: {code}", line=f.lineno, func=f.name, code=(f.line or "").strip()))
    lines.append(f"{type(exc).__name__}: {exc}")
    return "\n".join(lines)


def run_code(
    sc: CodeScenario,
    root: Path,
    overrides: dict[str, str] | None = None,
) -> CodeRun:
    """Выполнить process(files) сценария. overrides: ключ → другой путь от корня проекта."""
    files = sc.files() | {k: v for k, v in (overrides or {}).items() if k in sc.files() and v}
    run = CodeRun(ok=False, files=files)
    problems = check_code(sc.code)
    missing = [f"{k} = {v or '—'}" for k, v in files.items() if not v or not (root / v).is_file()]
    if missing:
        problems.append(_("Не найдены файлы: {files}", files=", ".join(missing)))
    if problems:
        run.error = "\n".join(problems)
        return run

    fname = f"<{sc.name}>"
    linecache.cache[fname] = (len(sc.code), None, sc.code.splitlines(True), fname)  # строки кода в трассировке
    buf = io.StringIO()
    t0 = time.perf_counter()
    with _RUN_LOCK:
        try:
            ns = _namespace()
            with contextlib.redirect_stdout(buf):
                exec(compile(sc.code, fname, "exec"), ns)  # noqa: S102 — это и есть назначение режима
                result = ns["process"]({k: root / v for k, v in files.items()})
            run.sheets = _normalize(result)
            run.ok = True
        except Exception as e:
            run.error = _user_traceback(e, fname)
        finally:
            run.seconds = round(time.perf_counter() - t0, 3)
            run.stdout = buf.getvalue()[:STDOUT_LIMIT]
    return run


def save_run(run: CodeRun, sc: CodeScenario, paths: Paths) -> None:
    """Сохранить результат в output/ (если запуск удался) и журнал в logs/ (всегда)."""
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    if run.ok:
        paths.output.mkdir(parents=True, exist_ok=True)
        out = paths.output / f"{sc.name}_v{sc.version}_{stamp}.xlsx"
        with pd.ExcelWriter(out, engine="openpyxl") as w:
            for sheet, df in run.sheets.items():
                df.to_excel(w, sheet_name=sheet, index=not isinstance(df.index, pd.RangeIndex))
        run.output = out.name
    paths.logs.mkdir(parents=True, exist_ok=True)
    log = paths.logs / f"код_{sc.name}_{stamp}.json"
    info = {
        "сценарий": sc.name,
        "версия": sc.version,
        "время": datetime.now().isoformat(timespec="seconds"),
        "успешно": run.ok,
        "секунд": run.seconds,
        "файлы": {
            k: (_file_info(paths.root / v) | {"путь": v}) if (paths.root / v).exists() else {"путь": v}
            for k, v in run.files.items()
        },
        "листы": {k: {"строк": len(v), "столбцов": v.shape[1]} for k, v in run.sheets.items()},
        "результат": run.output,
        "вывод": run.stdout,
        "ошибка": run.error,
    }
    log.write_text(json.dumps(info, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    run.log = log.name


# ---------------------------------------------------------------------------
# Промпт для ИИ
# ---------------------------------------------------------------------------


def _col_letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(c) -> str:
    v = c.text if c.text is not None else c.value
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).replace("\n", " ").replace("\t", " ")[:40]


def last_error(sc: CodeScenario, paths) -> str:
    """Ошибка последнего запуска из журнала logs/ (пусто, если запуск удался или его не было)."""
    logs = sorted(paths.logs.glob(f"код_{sc.name}_*.json")) if paths.logs.exists() else []
    if not logs:
        return ""
    try:
        return json.loads(logs[-1].read_text(encoding="utf-8")).get("ошибка") or ""
    except (OSError, ValueError):
        return ""


def file_preview(path: Path, rows: int = 10, max_cols: int = 20) -> str:
    """Начало каждого листа файла как текстовая сетка: номера строк Excel и буквы столбцов."""
    try:
        grids = read_grids(path)
    except Exception as e:
        return _("  (не удалось прочитать: {e})", e=e)
    parts = []
    for g in grids:
        ncols = min(g.ncols, max_cols)
        parts.append(_("  Лист «{sheet}»: {r} строк × {c} столбцов", sheet=g.sheet, r=g.nrows, c=g.ncols))
        if rows <= 0 or not g.nrows:
            continue
        parts.append("    | " + " | ".join(_col_letter(j) for j in range(ncols)))
        for r in range(min(rows, g.nrows)):
            parts.append(f"  {r + 1:>2} | " + " | ".join(_cell(g.cell(r, j)) for j in range(ncols)))
        if g.ncols > max_cols:
            parts.append(_("    … ещё столбцов: {n}", n=g.ncols - max_cols))
    return "\n".join(parts)


def ai_prompt(sc: CodeScenario, root: Path, rows: int = 10) -> str:
    """Текст для ИИ: правила для process(files), шапка для автосохранения, начало файлов и задача в конце.

    Задача стоит последней: пользователь вставляет промпт в чат с ИИ и дописывает её сразу после.
    """
    lines = [
        _("Напиши на Python функцию process(files) для обработки Excel-файлов. Мою задачу я опишу в конце."),
        "",
        _("ПРАВИЛА:"),
        _("- files — словарь «ключ → путь к файлу» (pathlib.Path); ключи — из строк «# input» ниже."),
        _('- Читай файлы сам: pd.read_excel(files["ключ"], sheet_name=..., header=...) или pd.read_csv(...).'),
        _("- Верни таблицу pandas (DataFrame) или словарь «имя листа → DataFrame» — программа сохранит его в Excel."),
        _("- pd, np, re, Path, datetime, date уже доступны; другие модули импортируй внутри кода."),
        _("- Доступны библиотеки: pandas, numpy, openpyxl, xlrd. Не используй интернет, input() и запись файлов."),
        _("- Не изменяй исходные файлы. print() можно — вывод покажется пользователю."),
        _("- Ответь одним блоком кода Python без пояснений вне кода."),
        _("- Начни код с шапки из комментариев — по ней программа сама сохранит задачу:"),
        "    # name: " + _("короткое имя латиницей, например sales_summary"),
        "    # title: " + _("название обработки в одну строку"),
    ]
    if sc.inputs:
        lines += [f"    # input {i.key}: {Path(i.file).name or '…'}" for i in sc.inputs]
    else:
        lines.append("    # input sales: " + _("точное имя файла, например продажи_январь.xlsx"))
    lines.append(_('  Строка «# input» — на каждый файл, который читает код; ключ — латиницей, как в files["ключ"].'))
    lines.append("")
    if sc.inputs:
        lines.append(_("ФАЙЛЫ (первые строки каждого листа, номера строк как в Excel):"))
        for i in sc.inputs:
            lines.append("")
            lines.append(f'files["{i.key}"]  ← {Path(i.file).name or "—"}')
            p = root / i.file
            lines.append(
                file_preview(p, rows) if i.file and p.is_file() else _("  (файл не найден: {f})", f=i.file or "—")
            )
    else:
        lines.append(
            _("ФАЙЛЫ: прикреплены к этому сообщению. Посмотри их структуру: где шапка, где данные, какие листы.")
        )
    if sc.code.strip() and sc.code.strip() != TEMPLATE.strip():
        lines += ["", _("ТЕКУЩИЙ КОД (исправь или перепиши):"), "```python", sc.code.rstrip(), "```"]
    lines += ["", _("ЗАДАЧА:"), sc.goal.strip() or ""]
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------
# Разбор ответа ИИ: код и шапка «# name / # title / # input ключ: файл»
# ---------------------------------------------------------------------------

_FENCE = re.compile(r"```[ \t]*(?:python|py)?[ \t]*\n(.*?)```", re.S | re.I)
_HEADER = re.compile(r"^\s*#\s*(name|title|input)\b[ \t]*([A-Za-z_][A-Za-z0-9_]*)?[ \t]*[:=][ \t]*(.*?)\s*$", re.I)
_FILES_KEY = re.compile(r"""files\[\s*["']([^"']+)["']\s*\]""")


@dataclass
class ParsedAnswer:
    code: str
    name: str = ""
    title: str = ""
    inputs: list[InputFile] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def extract_code(text: str) -> str:
    """Код из ответа ИИ: блок ```python … ``` с process(), иначе весь текст."""
    text = text.replace("\r\n", "\n")
    blocks = _FENCE.findall(text)
    if blocks:
        with_process = [b for b in blocks if "def process" in b]
        return (with_process or blocks)[0].strip("\n") + "\n"
    return text.strip("\n") + "\n"


def _find_file(value: str, available: list[str]) -> str | None:
    value = value.strip().strip("'\"`")
    if value in available:
        return value
    name = Path(value).name.lower()
    hits = [f for f in available if Path(f).name.lower() == name]
    return hits[0] if hits else None


def _safe_name(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_]+", "_", text).strip("_").lower()
    if s and not s[0].isalpha():
        s = "s_" + s
    return s[:40] if s else ""


def parse_answer(text: str, available: list[str]) -> ParsedAnswer:
    """Понять ответ ИИ: код, имя, название и какие файлы под какими ключами.

    available — файлы проекта (raw/…, examples/…). Файл из шапки, которого ещё нет в проекте,
    запоминается как raw/<имя>: задача сохраняется, а файл выбирается или загружается на её странице.
    Ключи files["…"] из кода без строки «# input» тоже становятся входами — пока без файла.
    """
    code = extract_code(text)
    res = ParsedAnswer(code=code)
    for line in code.splitlines():
        m = _HEADER.match(line)
        if not m:
            if line.strip() and not line.lstrip().startswith("#"):
                break  # шапка — только комментарии в начале кода
            continue
        kind, key, value = m.group(1).lower(), m.group(2), m.group(3)
        if kind == "name":
            res.name = _safe_name(value)
        elif kind == "title":
            res.title = value
        elif key and key not in {i.key for i in res.inputs}:
            value = value.strip().strip("'\"`")
            found = _find_file(value, available)
            res.inputs.append(InputFile(key, found or (f"raw/{Path(value).name}" if value else "")))
    known = {i.key for i in res.inputs}
    res.inputs += [InputFile(k, "") for k in dict.fromkeys(_FILES_KEY.findall(code)) if k not in known]
    res.problems += check_code(code)
    if not res.name:
        res.name = _safe_name(res.title) or "script"
    return res


# ---------------------------------------------------------------------------
# Самостоятельный скрипт
# ---------------------------------------------------------------------------

SCRIPT = '''"""{title}

Сценарий из кода MADexcels «{name}», версия {version}.
Запуск без программы:  python {name}.py
Нужны pandas и openpyxl (для .xls — xlrd). Пути к файлам — в FILES ниже, от папки скрипта.
"""

import re
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
FILES = {files}

# ---- код пользователя ----
{code}
# ---- конец кода пользователя ----


if __name__ == "__main__":
    result = process({{k: (HERE / v) for k, v in FILES.items()}})
    if isinstance(result, pd.Series):
        result = result.to_frame()
    sheets = result if isinstance(result, dict) else {{"{sheet}": result}}
    out = HERE / "{name}_{{:%Y-%m-%d_%H%M%S}}.xlsx".format(datetime.now())
    with pd.ExcelWriter(out, engine="openpyxl") as w:
        for name, df in sheets.items():
            df.to_excel(w, sheet_name=str(name)[:31], index=not isinstance(df.index, pd.RangeIndex))
    print("Готово:", out)
'''


def standalone_script(sc: CodeScenario) -> str:
    files = "{\n" + "".join(f"    {i.key!r}: {('../' + i.file)!r},\n" for i in sc.inputs) + "}"
    return SCRIPT.format(
        title=(sc.title or sc.name).replace('"""', "'''"),
        name=sc.name,
        version=sc.version,
        files=files,
        code=sc.code.rstrip() + "\n",
        sheet=RESULT_SHEET,
    )
