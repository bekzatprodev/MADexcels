"""Командная строка.

Примеры (имена файлов и задач — условные):
    python -m madexcels inspect raw/source.xlsx
    python -m madexcels inspect raw/source.xlsx --sheet "январь_2025" --rows 10
    python -m madexcels tasks
    python -m madexcels find examples/table.xlsx raw/source.xlsx --limit 5
    python -m madexcels ops
    python -m madexcels dictionary
    python -m madexcels run scenarios/report.json
    python -m madexcels run scenarios/report.json --source SRC_SOURCE=raw/new.xlsx
    python -m madexcels steps scenarios/report.json --rows 5
    python -m madexcels baseline scenarios/report.json
    python -m madexcels codegen scenarios/report.json
    python -m madexcels match report --save
    python -m madexcels verify scenarios/report.json
    python -m madexcels verify scenarios/report.json --accept-exceptions
    python -m madexcels web
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from .config import default_settings
from .i18n import LANGS, _, set_language, translate
from .model import Task
from .profiler import profile_table
from .reader import read_file


def _cmd_inspect(a: argparse.Namespace) -> int:
    pf = read_file(a.file, sheets=[a.sheet] if a.sheet else None)
    print(_("Файл: {path}; листов: {n}", path=pf.path, n=len(pf.sheets)))
    for ps in pf.sheets:
        for reg in ps.regions:
            s = reg.summary()
            print(_("\n=== Лист «{sheet}»  период: {x}", sheet=ps.grid.sheet, x=s["period"] or "—"))
            print(
                _(
                    "  шапка: строки {x}; подписи: {n} ст.; показатели: {value_cols} ст.; строк данных: {data_rows}",
                    x=[r + 1 for r in reg.header_rows] or "—",
                    n=len(reg.label_cols),
                    value_cols=s["value_cols"],
                    data_rows=s["data_rows"],
                )
            )
            if s["blocks"]:
                print(_("  блоки:"))
                for b in s["blocks"]:
                    print(f"    • {b}")
            for w in s["warnings"]:
                print(f"  ! {w}")
        for n in ps.notes:
            print(_("  сноска: {x}", x=n[:150]))
        if a.rows and ps.tables:
            with pd.option_context("display.width", 200, "display.max_columns", 12, "display.max_colwidth", 40):
                print(ps.tables[0].head(a.rows).to_string())
        if a.profile and ps.tables:
            prof = profile_table(ps.tables[0])
            print(_("  профиль:"))
            for c in prof.columns:
                extra = (
                    _(
                        " периодичность={periodicity} пропусков={period_gaps}",
                        periodicity=c.periodicity,
                        period_gaps=c.period_gaps,
                    )
                    if c.periodicity
                    else ""
                )
                print(
                    _(
                        "    {x:50s} {kind:9s} {role:9s} уник={n_unique:<5d} пропуски={missing_share:.0%}{extra}",
                        x=c.name[:50],
                        kind=c.kind,
                        role=c.role,
                        n_unique=c.n_unique,
                        missing_share=c.missing_share,
                        extra=extra,
                    )
                )
            print(_("  ключи: {keys}", keys=prof.keys))
    return 0


def _cmd_tasks(a: argparse.Namespace) -> int:
    st = default_settings(a.root)
    files = sorted(st.paths.tasks.glob("*.json"))
    if not files:
        print(_("Задач нет: добавьте описание в папку tasks/"))
    for f in files:
        t = Task.load(f)
        print(f"{t.name}: {t.title}  [{t.update_mode}]")
        for e in t.examples:
            print(
                _("   эталон {file} ({x}) ← {x2}", file=e.file, x=e.sheet or _("первый лист"), x2=", ".join(e.sources))
            )
    return 0


def _cmd_find(a: argparse.Namespace) -> int:
    """Отладочная команда: где в сырых файлах встречаются числа эталона."""
    from .cells import CellIndex

    target = CellIndex.from_files([read_file(a.example)])
    raw = CellIndex.from_files([read_file(f) for f in a.sources])
    vals = target.frame[target.frame.role == "value"].head(a.limit)
    for _i, t in vals.iterrows():
        hits = raw.find(t.value, abs_tol=a.tol)
        print(
            _(
                "\n{addr} = {value}  [{row_label} / {col_label}]  → совпадений: {n}",
                addr=t.addr,
                value=t.value,
                row_label=t.row_label,
                col_label=t.col_label,
                n=len(hits),
            )
        )
        for _j, h in hits.head(5).iterrows():
            print(
                _(
                    "   {file} «{sheet}»!{addr}  блок: {x}  строка: {x2}  период: {period}",
                    file=h.file,
                    sheet=h.sheet,
                    addr=h.addr,
                    x=h.block[:40],
                    x2=h.row_label[:40],
                    period=h.period,
                )
            )
    return 0


def _cmd_ops(a: argparse.Namespace) -> int:
    from .ops import registry

    group = None
    for spec in sorted(registry.REGISTRY.values(), key=lambda s: (s.group, s.name)):
        if spec.group != group:
            group = spec.group
            print(f"\n[{translate(group)}]")
        print(f"  {spec.name:26s} {translate(spec.title)}")
        if a.verbose:
            for name, (doc, req) in spec.params.items():
                print(f"      {name:20s} {'*' if req else ' '} {translate(doc)}")
    return 0


def _root(a: argparse.Namespace) -> Path:
    return default_settings(a.root).paths.root


def _cmd_steps(a: argparse.Namespace) -> int:
    """Выполнить сценарий по шагам без проверок и без сохранения (для отладки)."""
    from .model import Scenario
    from .ops.engine import ScenarioError, run_scenario

    sc = Scenario.load(a.scenario)
    try:
        rr = run_scenario(sc, _root(a))
    except ScenarioError as e:
        print(_("Ошибка. {e}", e=e))
        return 1
    print(_("Сценарий «{name}»: {title}", name=sc.name, title=sc.title))
    for s in rr.steps:
        print(
            _(
                "  {no}. {description}  →  {x}×{x2}  ({seconds:.2f} с)",
                no=s.no,
                description=s.description,
                x=s.table.shape[0],
                x2=s.table.shape[1],
                seconds=s.seconds,
            )
        )
        for i in s.issues:
            print(f"       ! {i}")
    if a.rows:
        with pd.option_context("display.width", 200, "display.max_columns", 12):
            print(rr.result.head(a.rows).to_string())
    return 0


def _cmd_run(a: argparse.Namespace) -> int:
    """Запуск на текущих файлах с проверками до и после; результат — в output/, журнал — в logs/."""
    from .model import Scenario
    from .runner import run_with_checks

    root = _root(a)
    sc = Scenario.load(a.scenario)
    task = None
    try:
        task = _task_for(sc.name, root, a.task)
    except SystemExit:
        pass
    sources = {}
    for item in a.source or []:
        if "=" not in item:
            raise SystemExit(_("--source ожидает ПАРАМЕТР=путь, получено: {item}", item=item))
        k, v = item.split("=", 1)
        sources[k.strip()] = v.strip()
    rep = run_with_checks(
        sc, root, task, sources=sources, mode=a.mode, force=a.force, previous=a.previous, save=not a.dry
    )
    print(rep.text())
    if a.rows and rep.result is not None:
        with pd.option_context("display.width", 200, "display.max_columns", 12):
            print(rep.result.head(a.rows).to_string())
    if rep.log:
        print(_("Журнал: {x}", x=rep.log.relative_to(root)))
    return 0 if rep.ok else 2


def _cmd_baseline(a: argparse.Namespace) -> int:
    """Принять текущую структуру файлов как эталонную для проверок перед запуском."""
    from .model import Scenario
    from .runner import save_baseline

    p = save_baseline(Scenario.load(a.scenario), _root(a))
    print(_("Профиль структуры сохранён: {p}", p=p))
    return 0


def _cmd_codegen(a: argparse.Namespace) -> int:
    from .codegen import save_scenario
    from .model import Scenario

    p = Path(a.scenario)
    _js, py = save_scenario(Scenario.load(p), a.out or p.parent)
    print(_("Скрипт: {py}", py=py))
    return 0


def _cmd_match(a: argparse.Namespace) -> int:
    from .codegen import save_scenario
    from .matcher import match_task
    from .ops.engine import describe_step
    from .synth.draft import build_draft

    root = _root(a)
    task_path = Path(a.task) if a.task.endswith(".json") else root / "tasks" / f"{a.task}.json"
    task = Task.load(task_path)
    rc = 0
    for i in range(len(task.examples)):
        rep = match_task(task, root, i)
        print(rep.text())
        d = build_draft(rep)
        print(_("\nЧерновик сценария:"), d.shape or _("не собран"))
        if d.scenario:
            for no, s in enumerate(d.scenario.steps, 1):
                print(f"  {no}. {describe_step(s)}")
        if d.comparison:
            print(("  ✓ " if d.ok else "  ✗ ") + d.comparison.summary())
            for m in d.comparison.mismatches[:10]:
                print(
                    _(
                        "     строка {x}, «{col}»: ожидалось {expected}, получено {got}",
                        x=m["row"] + 1,
                        col=m["col"],
                        expected=m["expected"],
                        got=m["got"],
                    )
                )
        for at in d.attempts:
            print(f"  {at}")
        for nt in d.notes:
            print(f"  {nt}")
        if d.reason:
            print(f"  {d.reason}")
        if d.verify is not None and len(task.examples) > 1:
            print("  " + d.verify.text().replace("\n", "\n  "))
        if a.save and d.ok:
            js, py = save_scenario(d.scenario, root / "scenarios")
            from .runner import save_baseline

            save_baseline(d.scenario, root)
            print(_("  Сохранено: {x}, {x2}", x=js.relative_to(root), x2=py.relative_to(root)))
        elif a.save:
            print(_("  Не сохранено: черновик не совпал с эталоном"))
            rc = 1
    return rc


def _task_for(scenario_name: str, root: Path, explicit: str | None) -> Task:
    if explicit:
        return Task.load(Path(explicit) if explicit.endswith(".json") else root / "tasks" / f"{explicit}.json")
    for name in (scenario_name, scenario_name.removesuffix("_manual")):
        f = root / "tasks" / f"{name}.json"
        if f.exists():
            return Task.load(f)
    raise SystemExit(_("Не найдена задача для сценария «{scenario_name}»: укажите --task", scenario_name=scenario_name))


def _cmd_verify(a: argparse.Namespace) -> int:
    from .codegen import save_scenario
    from .model import Scenario
    from .verify import add_exceptions, propose_exceptions, verify_scenario
    from .verify.report import save_report

    root = _root(a)
    sc = Scenario.load(a.scenario)
    task = _task_for(sc.name, root, a.task)
    rep = verify_scenario(sc, task, root)
    print(rep.text())
    if not a.no_log:
        x, _md = save_report(rep, root / "logs")
        print(_("\nОтчёт: {x}", x=x.relative_to(root)))
    if rep.ok:
        return 0
    proposals = [(c, propose_exceptions(c)) for c in rep.checks if not c.ok]
    proposals = [(c, st) for c, st in proposals if st is not None]
    if not proposals:
        print(_("\nРасхождения нельзя оформить как исключения: нужен другой сценарий (match / перебор)."))
        return 1
    for c, st in proposals:
        print(
            _(
                "\nПример {x}: расхождений немного ({n}). Их можно сохранить как ручные значения (исключения) с пометкой «_ручное_значение»:",
                x=c.example_no + 1,
                n=len(st.params["values"]),
            )
        )
        for v in st.params["values"]:
            print(f"   {v['key']} «{v['column']}» = {v['value']}  ({v['note']})")
    if not a.accept_exceptions:
        print(_("\nЧтобы принять их, запустите ту же команду с --accept-exceptions"))
        return 1
    new = sc
    for _col, st in proposals:
        new = add_exceptions(new, st)
    rep2 = verify_scenario(new, task, root)
    print("\n" + rep2.text())
    if rep2.ok:
        js, py = save_scenario(new, Path(a.scenario).parent)
        from .runner import save_baseline

        save_baseline(new, root)
        print(_("Сохранена версия {version}: {js}, {py}", version=new.version, js=js, py=py))
        if not a.no_log:
            save_report(rep2, root / "logs")
        return 0
    return 1


def _cmd_code(a: argparse.Namespace) -> int:
    """Сценарии из кода: list — список, prompt — промпт для ИИ, run — запуск."""
    from . import usercode as uc

    paths = default_settings(a.root).paths
    if a.action == "list":
        items = uc.list_scenarios(paths)
        if not items:
            print(_("Сценариев из кода нет (папка custom/)."))
        for sc in items:
            files = ", ".join(f"{i.key}={i.file}" for i in sc.inputs)
            print(f"{sc.name}  v{sc.version}  {sc.title}\n    {files}")
        return 0
    if not a.name:
        print(_("Укажите имя сценария: python -m madexcels code {action} <имя>", action=a.action))
        return 2
    p = uc.scenario_path(paths, a.name)
    if not uc.NAME_RX.match(a.name) or not p.exists():
        print(_("Нет сценария из кода «{name}» в custom/.", name=a.name))
        return 1
    sc = uc.CodeScenario.load(p)
    if a.action == "prompt":
        print(uc.ai_prompt(sc, paths.root, a.rows if a.rows is not None else 10))
        return 0
    overrides = {}
    for item in a.input or []:
        key, sep, path = item.partition("=")
        if not sep or key not in sc.files():
            print(_("Неверный --input «{item}»: нужно КЛЮЧ=путь, ключи: {keys}", item=item, keys=", ".join(sc.files())))
            return 2
        overrides[key] = path
    run = uc.run_code(sc, paths.root, overrides)
    uc.save_run(run, sc, paths)
    if run.stdout:
        print(run.stdout.rstrip())
    if not run.ok:
        print(_("Ошибка:") + "\n" + run.error)
        print(_("Журнал: logs/{log}", log=run.log))
        return 1
    for sheet, df in run.sheets.items():
        print(_("Лист «{sheet}»: {n} строк × {m} столбцов", sheet=sheet, n=len(df), m=df.shape[1]))
        if a.rows:
            print(df.head(a.rows).to_string())
    print(_("Результат: output/{out}  ·  журнал: logs/{log}", out=run.output, log=run.log))
    return 0


def _cmd_web(a: argparse.Namespace) -> int:
    try:
        from .web import run
    except ImportError as e:
        print(_("Нужен Flask: pip install -r requirements.txt ({e})", e=e))
        return 1
    run(a.root, port=a.port, open_browser=not a.no_browser)
    return 0


def _cmd_dictionary(a) -> int:
    bad = 0
    from . import knowledge as kn

    k = kn.CURRENT
    print(_("Знания: {x}", x=kn.knowledge_path()) + ("" if Path(kn.knowledge_path()).exists() else _(" (файла нет)")))
    print(
        _(
            "  месяцев: {n}, кварталов: {n2}, обозначений «нет данных»: {n3}, масштабов: {n4}, синонимов: {n5}",
            n=len(k.months),
            n2=len(k.quarters),
            n3=len(k.not_observed),
            n4=len(k.scales),
            n5=len(k.synonyms),
        )
    )
    for e in k.errors:
        bad += 1
        print(f"  ✗ {e}")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    # язык нужен раньше, чем строится справка команд, поэтому --lang читается заранее
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--lang", choices=list(LANGS))
    known, _rest = pre.parse_known_args(argv)
    if known.lang:
        set_language(known.lang)

    p = argparse.ArgumentParser(prog="madexcels", description=_("Вывод сценария построения Excel-таблиц по примерам"))
    p.add_argument("--root", default=None, help=_("папка проекта (по умолчанию — корень программы)"))
    p.add_argument(
        "--lang",
        choices=list(LANGS),
        help=_("язык сообщений: ru, en, ky (по умолчанию — переменная MADEXCELS_LANG или ru)"),
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    pi = sub.add_parser("inspect", help=_("показать, как программа поняла файл"))
    pi.add_argument("file")
    pi.add_argument("--sheet")
    pi.add_argument("--rows", type=int, default=0, help=_("показать N первых строк таблицы"))
    pi.add_argument("--profile", action="store_true", help=_("показать профиль столбцов"))
    pi.set_defaults(func=_cmd_inspect)

    pt = sub.add_parser("tasks", help=_("список задач из папки tasks/"))
    pt.set_defaults(func=_cmd_tasks)

    pf = sub.add_parser("find", help=_("найти числа эталона в сырых файлах"))
    pf.add_argument("example")
    pf.add_argument("sources", nargs="+")
    pf.add_argument("--limit", type=int, default=5)
    pf.add_argument("--tol", type=float, default=1e-9)
    pf.set_defaults(func=_cmd_find)

    po = sub.add_parser("ops", help=_("список операций библиотеки"))
    po.add_argument("-v", "--verbose", action="store_true", help=_("показать параметры"))
    po.set_defaults(func=_cmd_ops)

    pd_ = sub.add_parser(
        "dictionary", help=_("словарь dictionary/Знания.xlsx: что программа знает о данных, ошибки в правилах")
    )
    pd_.set_defaults(func=_cmd_dictionary)

    pr = sub.add_parser("run", help=_("запустить сценарий на текущих файлах с проверками; результат — в output/"))
    pr.add_argument("scenario")
    pr.add_argument("--task", help=_("задача (по умолчанию — по имени сценария)"))
    pr.add_argument("--source", action="append", help=_("другой файл: ПАРАМЕТР=путь (можно несколько раз)"))
    pr.add_argument(
        "--mode", choices=["rebuild", "update"], help=_("заново или обновлением (по умолчанию — из задачи)")
    )
    pr.add_argument("--previous", help=_("прошлый результат для режима update (по умолчанию — последний в output/)"))
    pr.add_argument("--force", action="store_true", help=_("запустить, даже если структура файлов изменилась"))
    pr.add_argument("--dry", action="store_true", help=_("ничего не сохранять"))
    pr.add_argument("--rows", type=int, default=0, help=_("показать N первых строк результата"))
    pr.set_defaults(func=_cmd_run)

    ps = sub.add_parser("steps", help=_("выполнить сценарий по шагам без проверок и сохранения (отладка)"))
    ps.add_argument("scenario")
    ps.add_argument("--rows", type=int, default=0)
    ps.set_defaults(func=_cmd_steps)

    pb = sub.add_parser("baseline", help=_("принять текущую структуру файлов как эталонную"))
    pb.add_argument("scenario")
    pb.set_defaults(func=_cmd_baseline)

    pc = sub.add_parser("codegen", help=_("сгенерировать .py из сценария (JSON)"))
    pc.add_argument("scenario")
    pc.add_argument("--out", help=_("папка для скрипта (по умолчанию рядом с JSON)"))
    pc.set_defaults(func=_cmd_codegen)

    pm = sub.add_parser("match", help=_("найти источники столбцов эталона и собрать черновик сценария"))
    pm.add_argument("task", help=_("имя задачи из tasks/ или путь к JSON"))
    pm.add_argument("--save", action="store_true", help=_("сохранить черновик в scenarios/, если он совпал с эталоном"))
    pm.set_defaults(func=_cmd_match)

    pv = sub.add_parser("verify", help=_("проверить сценарий на всех примерах задачи; отчёт — в logs/"))
    pv.add_argument("scenario")
    pv.add_argument("--task", help=_("задача (по умолчанию — по имени сценария)"))
    pv.add_argument(
        "--accept-exceptions",
        action="store_true",
        help=_("сохранить немногие расхождения как ручные значения (исключения)"),
    )
    pv.add_argument("--no-log", action="store_true", help=_("не сохранять отчёт в logs/"))
    pv.set_defaults(func=_cmd_verify)

    pk = sub.add_parser("code", help=_("сценарии из кода пользователя (папка custom/): list, prompt, run"))
    pk.add_argument("action", choices=["list", "prompt", "run"])
    pk.add_argument("name", nargs="?")
    pk.add_argument("--input", action="append", help=_("другой файл под ключом: КЛЮЧ=путь (можно несколько раз)"))
    pk.add_argument("--rows", type=int, default=None, help=_("строк из каждого листа в промпте / строк результата"))
    pk.set_defaults(func=_cmd_code)

    pw = sub.add_parser("web", help=_("локальный веб-интерфейс (http://127.0.0.1:5000)"))
    pw.add_argument("--port", type=int, default=5000)
    pw.add_argument("--no-browser", action="store_true", help=_("не открывать браузер автоматически"))
    pw.set_defaults(func=_cmd_web)

    a = p.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
