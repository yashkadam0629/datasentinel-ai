"""Browser smoke test: registers, runs a scenario, approves the fix, uploads a document.
Requires a running server on a FRESH database and `pip install playwright && playwright install chromium`.
Usage: DS_URL=http://localhost:8000 python scripts/e2e_ui_smoke.py [output_dir]
"""
import os, sys, json
BASE = os.environ.get('DS_URL', 'http://localhost:8000')
from playwright.sync_api import sync_playwright
S = sys.argv[1] if len(sys.argv) > 1 else "."; errors = []
os.makedirs(f"{S}/shots", exist_ok=True)
with sync_playwright() as p:
    b = p.chromium.launch(); ctx = b.new_context(viewport={"width": 1440, "height": 900}); pg = ctx.new_page()
    pg.on("pageerror", lambda e: errors.append(f"PAGEERROR {e}"))
    pg.on("console", lambda m: errors.append(f"CONSOLE {m.text}") if m.type == "error" else None)
    pg.on("response", lambda r: errors.append(f"HTTP {r.status} {r.url}") if r.status >= 400 and "/api/" in r.url and r.status != 409 else None)
    pg.goto(BASE + "/"); pg.wait_for_selector("#login-form")
    pg.screenshot(path=f"{S}/shots/00_login.png")
    pg.click("#login-toggle"); pg.fill("#login-email", "admin@demo.io"); pg.fill("#login-password", "password123"); pg.fill("#login-name", "Ada Admin")
    pg.click("#login-submit"); pg.wait_for_selector("#nav a"); pg.wait_for_selector(".kpi")
    print("ws:", pg.inner_text("#ws-state"))
    pg.screenshot(path=f"{S}/shots/01_overview_empty.png")
    # run scenario from the pipelines page
    pg.click("a[data-route=pipelines]"); pg.wait_for_selector("#run-scn")
    pg.select_option("#scn", "record_drop_40"); pg.click("#run-scn"); pg.wait_for_selector("#run-result a", timeout=30000)
    print("run result:", pg.inner_text("#run-result")[:160].replace("\n"," "))
    pg.screenshot(path=f"{S}/shots/02_pipelines.png", full_page=True)
    pg.click("#run-result a"); pg.wait_for_selector(".timeline, .tabs"); pg.wait_for_selector("a:has-text('Review fix')")
    pg.screenshot(path=f"{S}/shots/03_investigation.png", full_page=True)
    for t in ("evidence", "timeline", "logs"):
        pg.click(f"[data-tab={t}]"); pg.wait_for_timeout(200); pg.screenshot(path=f"{S}/shots/03_inv_{t}.png", full_page=True)
    print("pending pill:", pg.inner_text("#pending-pill"))
    pg.click("a:has-text('Review fix')"); pg.wait_for_selector("#approve")
    pg.screenshot(path=f"{S}/shots/04_fix_review.png", full_page=True)
    pg.fill("#reason", "Reviewed diff in UI test"); pg.click("#approve"); pg.wait_for_selector(".modal"); pg.click("[data-x=yes]")
    pg.wait_for_selector(".notice:has-text(\"Resolved and verified\")", timeout=30000)
    print("resolved ok; toast:", [t.inner_text() for t in pg.query_selector_all(".toast")])
    pg.screenshot(path=f"{S}/shots/05_resolved.png", full_page=True)
    # escalated scenario
    pg.click("a[data-route=pipelines]"); pg.wait_for_selector("#run-scn"); pg.select_option("#scn", "duplicate_transactions"); pg.click("#run-scn"); pg.wait_for_selector("#run-result a", timeout=30000)
    # knowledge
    pg.click("a[data-route=knowledge]"); pg.wait_for_selector("#file", state="attached")
    pg.set_input_files("#file", {"name": "join_runbook.md", "mimeType": "text/markdown", "buffer": b"# Join runbook\n\nWhen sales row counts drop, check whether an INNER JOIN on customers removes unmatched rows. Use a LEFT JOIN."})
    pg.wait_for_selector("#up-result .badge"); pg.fill("#q", "INNER JOIN drops sales rows"); pg.click("#search"); pg.wait_for_selector("#results .badge")
    print("search:", pg.inner_text("#results")[:120].replace("\n"," "))
    pg.screenshot(path=f"{S}/shots/06_knowledge.png", full_page=True)
    for route in ("overview", "activity", "incidents", "fixes", "analytics", "settings"):
        pg.click(f"a[data-route={route}]"); pg.wait_for_timeout(900); pg.screenshot(path=f"{S}/shots/07_{route}.png", full_page=True)
    print("activity events visible:", )
    pg.click("a[data-route=activity]"); pg.wait_for_timeout(500); print(len(pg.query_selector_all(".ev")), "events in feed")
    # pdf download
    pg.click("a[data-route=analytics]"); pg.wait_for_selector("[data-f=pdf]")
    with pg.expect_download() as d: pg.click("[data-f=pdf]")
    print("download:", d.value.suggested_filename)
    # mobile
    m = b.new_context(viewport={"width": 390, "height": 800}); mp = m.new_page(); mp.on("pageerror", lambda e: errors.append(f"MOBILE PAGEERROR {e}"))
    mp.goto(BASE + "/"); mp.wait_for_selector("#login-form"); mp.fill("#login-email", "admin@demo.io"); mp.fill("#login-password", "password123"); mp.click("#login-submit")
    mp.wait_for_selector(".kpi"); mp.screenshot(path=f"{S}/shots/08_mobile.png")
    print("mobile h-scroll:", mp.evaluate("document.documentElement.scrollWidth > window.innerWidth"))
    b.close()
print("ERRORS:", json.dumps(errors, indent=1) if errors else "none")
