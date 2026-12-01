"""Real-browser checks for 'Make sure the solution works on commonly used screen sizes' (GEN.3).

Starts the app on a local port and drives the installed Google Chrome with Playwright at
phone, tablet, laptop and desktop widths. Skipped when Chrome is not installed.
"""

import shutil
import socket
import threading
import time

import pytest
import uvicorn

from conftest import GOOD, csrf_of, login
from cursusinfo.main import create_app

CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
pytestmark = pytest.mark.skipif(CHROME is None, reason="no Chrome/Chromium installed")
playwright_api = pytest.importorskip("playwright.sync_api")

WIDTHS = [(360, 740), (390, 844), (768, 1024), (1024, 768), (1280, 800), (1920, 1080)]
PUBLIC = ["/", "/?q=sociology&faculty=SW", "/course/200300004", "/course/201400009",
          "/compare?c=200300004&c=200300007&c=200300022", "/about", "/admin/login", "/nope"]
STAFF = ["/admin", "/admin/course/200300004", "/admin/course/200300004/history", "/admin/integration"]

CHECK_JS = """() => {
  const doc = document.documentElement;
  const overflow = doc.scrollWidth - window.innerWidth;
  const small = [];
  for (const el of document.querySelectorAll('button, input:not([type=hidden]), select, textarea, .btn, .main-nav a')) {
    const r = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    if (r.width === 0 || style.visibility === 'hidden' || el.closest('[hidden], details:not([open])')) continue;
    if (el.type === 'checkbox' || el.type === 'radio') continue;   // the label is the target
    if (r.width < 24 || r.height < 24) small.push(el.outerHTML.slice(0, 80));
  }
  const h1 = document.querySelector('h1');
  return {overflow, small, h1: h1 ? h1.getBoundingClientRect().width > 0 : false};
}"""


@pytest.fixture()
def live_app(settings):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    settings.rate_limit_api = settings.rate_limit_login = 0
    app = create_app(settings)
    # publish three courses so course pages and the comparison have full content
    from fastapi.testclient import TestClient
    tc = TestClient(app, follow_redirects=False)
    login(tc, "admin", "admin-password-123")
    for code in ("200300004", "200300007", "200300022"):
        page = tc.get(f"/admin/course/{code}")
        tc.post(f"/admin/course/{code}", data={**GOOD, "csrf": csrf_of(page.text), "action": "submit"})
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


@pytest.mark.criterion("GEN.3")
def test_pages_fit_common_screen_sizes(live_app):
    problems, js_errors = [], []
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        page = browser.new_page()
        page.on("pageerror", lambda e: js_errors.append(str(e)))
        # sign in once (as admin) so the staff pages can be checked too
        page.goto(live_app + "/admin/login")
        page.fill("#username", "admin")
        page.fill("#password", "admin-password-123")
        page.click("form.form button[type=submit]")
        page.wait_for_url("**/admin")
        for width, height in WIDTHS:
            page.set_viewport_size({"width": width, "height": height})
            for path in PUBLIC + STAFF:
                page.goto(live_app + path)
                page.wait_for_load_state("load")
                r = page.evaluate(CHECK_JS)
                where = f"{path} at {width}px"
                if r["overflow"] > 1:
                    problems.append(f"{where}: page is {r['overflow']}px wider than the screen")
                if r["small"]:
                    problems.append(f"{where}: targets under 24px: {r['small'][:3]}")
                if not r["h1"]:
                    problems.append(f"{where}: no visible heading")
        browser.close()
    assert problems == [] and js_errors == [], problems + js_errors


@pytest.mark.criterion("GEN.3", "US7.1")
def test_phone_filters_fold_and_live_search_works(live_app):
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.goto(live_app + "/")
        assert page.eval_on_selector(".filter-panel", "d => d.open") is False   # folded on a phone
        page.fill("#q", "neuro")
        page.wait_for_url("**/?q=neuro*")
        page.wait_for_timeout(300)
        count = int(page.inner_text(".result-count strong"))
        assert 0 < count < 1880
        page.click("text=Filters")
        assert page.eval_on_selector(".filter-panel", "d => d.open") is True
        page.select_option("#block", "1")
        page.wait_for_url("**block=1*")
        # compare tray from the list
        page.goto(live_app + "/")
        buttons = page.locator("[data-compare]")
        buttons.nth(0).click()
        buttons.nth(1).click()
        assert page.inner_text("#compare-count") == "2"
        page.click("#compare-link")
        page.wait_for_selector("table.compare")
        browser.close()
