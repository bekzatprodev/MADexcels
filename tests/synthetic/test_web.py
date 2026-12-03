"""Веб-интерфейс: весь путь «задача → источники → сценарий → запуск» через тестовый клиент."""

import io
import json
import re

import openpyxl
import pytest

flask = pytest.importorskip("flask")

from helpers import bulletin as _bulletin  # noqa: E402
from helpers import etalon as _etalon

from madexcels.model import Task  # noqa: E402
from madexcels.web import create_app  # noqa: E402


@pytest.fixture
def root(tmp_path):
    for d in ("raw", "examples", "tasks", "scenarios", "output", "logs"):
        (tmp_path / d).mkdir()
    prices = {m: {"А-1": 50.0 + m * 1.37, "ПТ": 60.0 + m * 0.91} for m in (1, 2, 3, 4)}
    _bulletin(tmp_path / "raw" / "b.xlsx", prices)
    _etalon(tmp_path / "examples" / "e.xlsx", prices)
    return tmp_path


@pytest.fixture
def client(root):
    app = create_app(root)
    app.testing = True
    return app.test_client()


def _text(resp) -> str:
    return resp.get_data(as_text=True)


def test_full_path(client, root):
    r = client.get("/")
    assert r.status_code == 200 and "Задач пока нет" in _text(r)

    r = client.post(
        "/tasks/new",
        data={"name": "demo", "title": "Демо", "etalon": "e.xlsx", "sources": ["b.xlsx"], "update_mode": "rebuild"},
    )
    assert r.status_code == 302 and r.headers["Location"].endswith("/task/demo")
    assert Task.load(root / "tasks" / "demo.json").examples[0].sources == ["raw/b.xlsx"]

    r = client.get("/task/demo")
    html = _text(r)
    assert r.status_code == 200
    assert "совпадает с эталоном ✓" in html and "«А-1»" in html and "Общее правило" in html

    r = client.post("/task/demo/save")
    assert r.status_code == 302 and r.headers["Location"].endswith("/scenario/demo")
    assert (root / "scenarios" / "demo.json").exists() and (root / "scenarios" / "demo.py").exists()
    assert list((root / "logs").glob("проверка_demo_v1_*.xlsx"))

    r = client.get("/scenario/demo")
    html = _text(r)
    assert r.status_code == 200 and "совпадает с эталоном ✓" in html and "Почему:" in html

    js = client.get("/api/scenario/demo/step/1").get_json()
    assert js["shape"][0] > 0 and "extract_labeled" in js["code"]

    r = client.post("/scenario/demo/run")
    html = _text(r)
    assert r.status_code == 200 and "Скачать Excel" in html
    out = re.search(r"output/([^<\"]+\.xlsx)", html).group(1)
    assert (root / "output" / out).exists() and out.startswith("demo_v1_")
    assert client.get(f"/output/{out}").status_code == 200

    assert client.get("/scenario/demo/download/py").status_code == 200
    r = client.get("/")
    assert "проверен ✓" in _text(r)


def test_new_task_validation(client):
    r = client.post("/tasks/new", data={"name": "1bad", "etalon": "нет.xlsx"})
    assert r.status_code == 400
    html = _text(r)
    assert "латинские буквы" in html and "Выберите эталон" in html


def test_upload_never_overwrites(client, root):
    before = (root / "raw" / "b.xlsx").read_bytes()
    r = client.post(
        "/upload",
        data={"kind": "raw", "files": (io.BytesIO(b"x"), "b.xlsx")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert "не перезаписан" in _text(r)
    assert (root / "raw" / "b.xlsx").read_bytes() == before
    r = client.post(
        "/upload",
        data={"kind": "raw", "files": (io.BytesIO(b"a;b\n1;2\n"), "новый файл.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert (root / "raw" / "новый файл.csv").exists()
    r = client.post(
        "/upload",
        data={"kind": "raw", "files": (io.BytesIO(b"x"), "evil.sh")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert not (root / "raw" / "evil.sh").exists()


def test_bad_names_and_paths(client):
    assert client.get("/task/../etc").status_code == 404
    assert client.get("/task/нет_такой").status_code == 404
    assert client.get("/output/..%2Fsecret").status_code == 404


def test_decision_and_exclusions_saved(client, root):
    client.post("/tasks/new", data={"name": "demo", "etalon": "e.xlsx", "sources": ["b.xlsx"]})
    client.get("/task/demo")
    # выбрать вторую гипотезу для «А-1» (похожее название) и исключить лист
    r = client.post("/task/demo/decide", data={"choice::А-1": "1", "exclude_sheet": ["январь_2025"]})
    assert r.status_code == 302
    t = json.loads((root / "tasks" / "demo.json").read_text(encoding="utf-8"))
    assert t["exclude"]["sheets"] == ["январь_2025"]
    assert len(t["decisions"]) == 1 and t["decisions"][0]["column"] == "А-1"
    html = _text(client.get("/task/demo"))
    assert "ваш выбор" in html


def test_exceptions_via_web(client, root):
    client.post("/tasks/new", data={"name": "demo", "etalon": "e.xlsx", "sources": ["b.xlsx"]})
    client.get("/task/demo")
    client.post("/task/demo/save")
    wb = openpyxl.load_workbook(root / "examples" / "e.xlsx")
    wb.active["C3"] = 77.7
    wb.save(root / "examples" / "e.xlsx")
    html = _text(client.get("/scenario/demo"))
    assert "не совпадает" in html and "Принять как исключения" in html
    r = client.post("/scenario/demo/exceptions", follow_redirects=True)
    html = _text(r)
    assert "версия 2" in html and "совпадает с эталоном ✓" in html and "ручное значение" in html


def test_task_without_files_explains(client, root):
    client.post("/tasks/new", data={"name": "demo", "etalon": "e.xlsx", "sources": ["b.xlsx"]})
    (root / "raw" / "b.xlsx").unlink()
    r = client.get("/task/demo")
    assert r.status_code == 409 and "не хватает файлов" in _text(r) and "raw/b.xlsx" in _text(r)
