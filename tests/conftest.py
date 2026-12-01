import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cursusinfo.auth import UserDirectory  # noqa: E402
from cursusinfo.config import Settings  # noqa: E402
from cursusinfo.main import create_app  # noqa: E402

CSV = ROOT.parent / "Osiris Course data CSV.csv"

GOOD = {
    "description_en": "A course about families, trends, theory and quantitative research methods in Europe.",
    "learning_outcomes": "Analyse family trends\nExplain theories of family change",
    "assessment": "Written exam (60%) and paper (40%)",
    "resources": "Book A\nhttps://example.org/article",
    "study_load_ects": "7.5",
    "level": "bachelor",
    "teaching_language": "nld",
    "mode_of_delivery": ["on campus"],
}


@pytest.fixture()
def settings(tmp_path):
    s = Settings()
    s.osiris_csv = CSV
    s.database = tmp_path / "db.sqlite3"
    s.users_file = tmp_path / "users.json"
    s.secret_key = "test-secret"
    users = UserDirectory(s.users_file)
    users.save_user("admin", role="admin", password="admin-password-123")
    users.save_user("soc", role="coordinator", password="soc-password-123", departments=["SOCB"])
    return s


@pytest.fixture()
def client(settings):
    return TestClient(create_app(settings), follow_redirects=False)


def csrf_of(html: str) -> str:
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    assert m, "no csrf token in page"
    return m.group(1)


def login(client, username, password):
    page = client.get("/admin/login")
    r = client.post("/admin/login", data={"username": username, "password": password, "csrf": csrf_of(page.text), "next": "/admin"})
    return r


@pytest.fixture()
def admin(client):
    assert login(client, "admin", "admin-password-123").status_code == 303
    return client


@pytest.fixture()
def coordinator(client):
    assert login(client, "soc", "soc-password-123").status_code == 303
    return client


# ---------- acceptance report ----------
# Tests tagged @pytest.mark.criterion("US1.1", ...) are collected per criterion of the
# official briefing; `pytest --acceptance-report=FILE` writes a Markdown report.

CRITERIA = {
    "US1.1": "The user can select or identify the course by its course code or identifier; the same identifier is in the Osiris CSV and the input UI.",
    "US1.2": "The user can complete, edit and submit the agreed additional fields to the Integration.",
    "US1.3": "The user can see which information is still missing, for example through a preview feature.",
    "US2.1": "The user can review their input before it is processed by the Integration.",
    "US2.2": "The input UI displays clear messages when information is missing or invalid.",
    "US2.3": "The input remains linked to the correct course.",
    "US2.4": "The user can continue working on it later (from the user story).",
    "US3.1": "Only authorised users can add or edit course information.",
    "US3.2": "Students can use the Student UI without signing in.",
    "US3.3": "The team uses a test solution and describes how it could later be replaced with proper authentication.",
    "US3.4": "Secrets, passwords or tokens are not hard-coded in the source code or unnecessarily exposed to the browser.",
    "US3.5": "Bonus: the application supports SAML 2.0 and/or OpenID Connect.",
    "US4.1": "The solution uses the courses supplied in the Osiris CSV file.",
    "US4.2": "The Integration clearly indicates when a row cannot be read or linked to a course.",
    "US4.3": "Osiris data remains identifiable as such.",
    "US5.1": "The Integration uses a shared course code or identifier, or a documented mapping, to link the data.",
    "US5.2": "The source of the information (Osiris or the input UI) remains clear.",
    "US5.3": "The Integration handles missing or unlinkable information and gives a clear status or message.",
    "US6.1": "The endpoint makes the agreed course information available according to the selected OOAPI specification.",
    "US6.2": "The exchanged data is validated against the selected OOAPI specification.",
    "US6.3": "The selected security measures and access controls for the endpoint are documented.",
    "US7.1": "The Student UI displays an overview of courses in a list.",
    "US7.2": "Core information from the Osiris CSV and the input tool is displayed for each course in the overview.",
    "US7.3": "The course offering is accessible without signing in.",
    "US8.1": "The Student UI displays the course data combined by the Integration.",
    "US8.2": "Description, learning outcomes, assessment and reading list are shown (data mapping fields).",
    "US8.3": "The source of the information is visible to administrators and, where relevant, to students.",
    "US9.1": "Optional: students can compare courses.",
    "GEN.1": "Demonstrate the complete data flow: Osiris CSV and back-office input, through the Integration, to the Student UI and OOAPI endpoint.",
    "GEN.2": "Clear messages when data is empty, missing or invalid.",
    "GEN.3": "Works on commonly used screen sizes.",
    "MAP.1": "Every field in Datamapping.xlsx reaches the OOAPI output from the agreed source.",
}

_results: dict[str, list[tuple[str, str]]] = {}


def pytest_addoption(parser):
    parser.addoption("--acceptance-report", default=None, help="write a Markdown acceptance report to this file")


def pytest_configure(config):
    config.addinivalue_line("markers", "criterion(*ids): acceptance criteria from the briefing that this test proves")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call" or (rep.when == "setup" and rep.outcome != "passed"):
        for mark in item.iter_markers("criterion"):
            for cid in mark.args:
                _results.setdefault(cid, []).append((item.nodeid.split("::")[-1], rep.outcome))


def pytest_sessionfinish(session, exitstatus):
    path = session.config.getoption("--acceptance-report")
    if not path:
        return
    lines = ["# Acceptance report", "",
             "Each acceptance criterion from *Briefing user stories hackathonapplicatie v1.0* with the automated "
             "tests that prove it. Generated by `uv run pytest --acceptance-report=...`.", "",
             "| Criterion | Requirement | Tests | Result |", "|---|---|---|---|"]
    for cid, text in CRITERIA.items():
        tests = _results.get(cid, [])
        if not tests:
            result = "not covered"
        elif all(o == "passed" for _, o in tests):
            result = "pass"
        else:
            result = "FAIL"
        names = "<br>".join(f"`{n}`" + ("" if o == "passed" else f" ({o})") for n, o in tests) or "–"
        lines.append(f"| {cid} | {text} | {names} | **{result}** |")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
