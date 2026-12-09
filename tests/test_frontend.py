"""The frontend is plain HTML/CSS/JS served by FastAPI. These tests guard that contract."""
import re
from pathlib import Path

from fastapi.testclient import TestClient

from backend.main import app

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
PAGES = ["overview", "pipelines", "activity", "incidents", "investigation", "fixes", "knowledge", "analytics", "settings"]


def test_index_and_assets_served():
    with TestClient(app) as c:
        r = c.get("/")
        assert r.status_code == 200 and "DataSentinel AI" in r.text
        for path in re.findall(r'(?:src|href)="(/(?:js|css)/[^"]+)"', r.text):
            a = c.get(path)
            assert a.status_code == 200, path
        assert "javascript" in c.get("/js/app.js").headers["content-type"]
        for p in PAGES:
            assert c.get(f"/js/pages/{p}.js").status_code == 200, p


def test_all_nine_pages_exist_and_no_framework():
    for p in PAGES:
        assert (FRONTEND / "js" / "pages" / f"{p}.js").exists()
    blob = "".join(f.read_text() for f in FRONTEND.rglob("*") if f.suffix in {".js", ".html"})
    for banned in ("react", "vue", "angular", "next/", "jquery"):
        assert not re.search(rf"\b{re.escape(banned)}\b", blob, re.I), banned
    assert not (FRONTEND / "package.json").exists()


def test_every_dynamic_value_goes_through_escaping_helpers():
    """No page may assign raw strings to innerHTML; rendering must use the escaping html`` helper."""
    for f in (FRONTEND / "js" / "pages").glob("*.js"):
        assert "innerHTML" not in f.read_text(), f"{f.name} writes innerHTML directly"
