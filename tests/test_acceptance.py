"""Acceptance tests: one or more tests per acceptance criterion in
'Briefing user stories hackathonapplicatie v1.0', tagged with @criterion("USx.y").

Run `uv run pytest --acceptance-report=ACCEPTANCE.md` to get the criterion-by-criterion report.
"""

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import CSV, GOOD, ROOT, csrf_of, login
from cursusinfo import spec
from cursusinfo.main import create_app
from cursusinfo.ooapi import uid
from cursusinfo.store import Store

criterion = pytest.mark.criterion
CODE = "200300004"      # Family sociology, department SOCB (Sociologie), block 4
OTHER = "200300073"     # Clinical Neuropsychology, department PSYB
SOURCE_FILES = [p for p in (ROOT / "cursusinfo").rglob("*") if p.suffix in (".py", ".html", ".js", ".css")
                and "spec" not in p.parts]


def publish(client, code=CODE, **fields):
    page = client.get(f"/admin/course/{code}")
    return client.post(f"/admin/course/{code}", data={**GOOD, **fields, "csrf": csrf_of(page.text), "action": "submit"})


def save(client, code=CODE, **fields):
    page = client.get(f"/admin/course/{code}")
    return client.post(f"/admin/course/{code}", data={**GOOD, **fields, "csrf": csrf_of(page.text), "action": "save"})


def ooapi_course(client, code=CODE):
    items = client.get(f"/ooapi/v5/courses?primaryCode={code}").json()["items"]
    return items[0] if items else None


# ======================= US1 Enter additional course information =======================

@criterion("US1.1")
def test_us1_select_course_by_code(coordinator):
    # Find by code in the back office, open it by code; the code shown is the Osiris CURSUS value.
    dash = coordinator.get(f"/admin?q={CODE}").text
    assert f"/admin/course/{CODE}" in dash
    page = coordinator.get(f"/admin/course/{CODE}").text
    assert f"course code {CODE}" in page and "Family sociology" in page
    # The same identifier exists in the Osiris CSV.
    assert f";{CODE};" in CSV.read_text(encoding="cp1252")


@criterion("US1.1", "US5.1")
def test_us1_only_osiris_codes_accepted(admin):
    r = admin.get("/admin/course/NOT-IN-OSIRIS")
    assert r.status_code == 404 and "does not exist in the Osiris data" in r.text


@criterion("US1.2")
def test_us1_complete_edit_and_submit(coordinator):
    assert publish(coordinator).status_code == 303
    assert ooapi_course(coordinator)["description"][0]["value"] == GOOD["description_en"]
    # edit and submit again
    assert publish(coordinator, assessment="Oral exam").status_code == 303
    assert ooapi_course(coordinator)["assessment"][0]["value"] == "Oral exam"


@criterion("US1.2")
def test_us1_all_agreed_fields_are_in_the_form(coordinator):
    page = coordinator.get(f"/admin/course/{CODE}").text
    # Fields assigned to the input application in Datamapping.xlsx
    for name in ("description_en", "learning_outcomes", "assessment", "resources", "study_load_ects", "level",
                 "teaching_language", "mode_of_delivery", "name_en", "name_nl"):
        assert f'name="{name}"' in page, name


@criterion("US1.3")
def test_us1_missing_information_and_preview(coordinator):
    save(coordinator, assessment="", resources="")
    page = coordinator.get(f"/admin/course/{CODE}").text
    assert "Still missing" in page and "Assessment" in page and "Reading list and materials" in page
    assert re.search(r'<meter[^>]*value="\d+"', page)  # completeness meter
    preview = coordinator.get(f"/admin/course/{CODE}/preview").text
    assert "Preview of your draft" in preview and "No assessment information yet." in preview


# ======================= US2 Review and save input =======================

@criterion("US2.1")
def test_us2_review_before_integration_processes_it(coordinator):
    save(coordinator)  # a draft only
    assert "Preview of your draft" in coordinator.get(f"/admin/course/{CODE}/preview").text
    # Not yet passed on: students and the OOAPI endpoint don't see drafts.
    assert "No description yet." in coordinator.get(f"/course/{CODE}").text
    assert ooapi_course(coordinator) is None
    publish(coordinator)
    assert ooapi_course(coordinator) is not None


@criterion("US2.2", "GEN.2")
def test_us2_clear_messages_missing(coordinator):
    r = publish(coordinator, assessment="", learning_outcomes="")
    assert r.status_code == 422
    assert "Not published yet: fill in or fix the highlighted fields." in r.text
    assert "Assessment is required before publishing." in r.text
    assert "Learning outcomes is required before publishing." in r.text
    assert 'href="#f-assessment"' in r.text  # each message links to its field


@criterion("US2.2", "GEN.2")
def test_us2_clear_messages_invalid(coordinator):
    r = save(coordinator, study_load_ects="lots", description_en="too short", name_en="0")
    assert r.status_code == 422 and "Not saved: fix the highlighted fields." in r.text
    assert "Enter a number, e.g. 7.5." in r.text
    assert "Write at least 40 characters" in r.text
    assert "is a placeholder, not real information" in r.text
    assert 'aria-invalid="true"' in r.text


@criterion("US2.3")
def test_us2_input_stays_linked_to_course(coordinator):
    publish(coordinator)
    assert "Analyse family trends" in coordinator.get(f"/course/{CODE}").text
    assert "Analyse family trends" not in coordinator.get("/course/200300007").text
    assert coordinator.app.state.s.store.get(CODE).published["assessment"] == GOOD["assessment"]


@criterion("US2.3")
def test_us2_input_stays_linked_after_osiris_reload(admin):
    publish(admin)
    page = admin.get("/admin/integration")
    admin.post("/admin/reload", data={"csrf": csrf_of(page.text)})
    assert "Analyse family trends" in admin.get(f"/course/{CODE}").text


@criterion("US2.4")
def test_us2_continue_later(settings):
    c1 = TestClient(create_app(settings), follow_redirects=False)
    login(c1, "soc", "soc-password-123")
    save(c1, assessment="Half-written assessm")
    # New app instance (restart) and new session: the draft is still there.
    c2 = TestClient(create_app(settings), follow_redirects=False)
    login(c2, "soc", "soc-password-123")
    assert "Half-written assessm" in c2.get(f"/admin/course/{CODE}").text
    assert "Draft saved" in c2.get(f"/admin/course/{CODE}/history").text


# ======================= US3 Authentication and access rights =======================

@criterion("US3.1")
def test_us3_anonymous_cannot_edit(client):
    assert client.get(f"/admin/course/{CODE}").status_code == 303
    r = client.post(f"/admin/course/{CODE}", data={**GOOD, "action": "submit"})
    assert r.status_code in (303, 400)
    assert ooapi_course(client) is None


@criterion("US3.1")
def test_us3_coordinator_limited_to_own_department(coordinator):
    assert coordinator.get(f"/admin/course/{OTHER}").status_code == 403
    page = coordinator.get(f"/admin/course/{CODE}")
    r = coordinator.post(f"/admin/course/{OTHER}", data={**GOOD, "csrf": csrf_of(page.text), "action": "submit"})
    assert r.status_code == 403 and ooapi_course(coordinator, OTHER) is None


@criterion("US3.1")
def test_us3_forged_form_rejected(coordinator):
    r = coordinator.post(f"/admin/course/{CODE}", data={**GOOD, "csrf": "forged", "action": "submit"})
    assert r.status_code == 400 and ooapi_course(coordinator) is None


@criterion("US3.2", "US7.3")
def test_us3_students_need_no_sign_in(client):
    for url in ("/", "/?q=sociology", f"/course/{CODE}", f"/compare?c={CODE}&c=200300007", "/about", "/ooapi/v5/courses"):
        r = client.get(url)
        assert r.status_code == 200, url
        assert "Staff sign in" in r.text or url.startswith("/ooapi")


@criterion("US3.3")
def test_us3_test_solution_and_replacement_documented(client):
    login_page = client.get("/admin/login").text
    assert "Test login for the hackathon" in login_page and "OpenID Connect" in login_page
    readme = (ROOT / "README.md").read_text()
    assert "ENABLE_LOCAL_LOGIN=0" in readme and "OIDC_ISSUER" in readme
    deploy = (ROOT / "deploy" / "README.md").read_text()
    assert "Register an OIDC client" in deploy


@criterion("US3.4")
def test_us3_no_hard_coded_secrets_in_source():
    pattern = re.compile(r"""(secret_key|client_secret|password|token)\s*[:=]\s*["'][^"'\s]{6,}["']""", re.I)
    hits = []
    for p in SOURCE_FILES:
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line) and "environ" not in line:
                hits.append(f"{p.relative_to(ROOT)}:{n}: {line.strip()}")
    assert hits == []
    ignored = (ROOT / ".gitignore").read_text()
    assert "data/*" in ignored and ".env" in ignored  # users.json, database and .env stay out of version control


@criterion("US3.4")
def test_us3_secrets_not_sent_to_browser(settings):
    settings.oidc_client_secret = "client-secret-xyz"  # present in config, must never reach the browser
    client = TestClient(create_app(settings), follow_redirects=False)
    login(client, "admin", "admin-password-123")
    publish(client)
    bodies = [client.get(u).text for u in ("/", f"/course/{CODE}", "/admin", f"/admin/course/{CODE}", "/admin/audit",
                                           "/admin/integration", "/about", "/static/app.js", "/static/edit.js")]
    bodies.append(json.dumps(client.get(f"/ooapi/v5/courses?primaryCode={CODE}").json()))
    cookie = client.cookies.get("cursusinfo_session") or ""
    import base64
    decoded = base64.b64decode(cookie.split(".")[0] + "==").decode("utf-8", "replace")
    for secret in (settings.secret_key, "client-secret-xyz", "scrypt$", "admin-password-123"):
        assert all(secret not in b for b in bodies), secret
        assert secret not in decoded, secret
    users = json.loads(settings.users_file.read_text())["users"]
    assert all(u["password"].startswith("scrypt$") for u in users.values() if "password" in u)  # hashed at rest


@criterion("US3.5")
def test_us3_openid_connect_supported():
    # The end-to-end OIDC flow (PKCE, state, nonce, ID token check, rights from users.json) is
    # tested against a real mock identity provider in test_oidc.py; this checks it is wired in.
    oidc_tests = (ROOT / "tests" / "test_oidc.py").read_text()
    assert "def test_oidc_login_grants_local_rights" in oidc_tests
    assert "code_challenge" in oidc_tests


# ======================= US4 Process Osiris data =======================

@criterion("US4.1", "GEN.1")
def test_us4_uses_supplied_csv(client):
    s = client.app.state.s
    assert s.osiris.source.endswith("Osiris Course data CSV.csv")
    assert len(s.osiris.courses) == 1880 and len(s.osiris.offerings) == 1996
    # every course in the CSV (except the two dummy test courses) is in the student list
    codes = {line.split(";")[4] for line in CSV.read_text(encoding="cp1252").splitlines()[1:] if line.strip(";")}
    assert codes - set(s.osiris.courses) == {"202500001", "202500002"}
    assert "Islamitische filosofie" in client.get("/?q=IA3V25001").text


def bad_csv(tmp_path, extra_rows: str) -> Path:
    lines = CSV.read_text(encoding="cp1252").splitlines()
    p = tmp_path / "osiris.csv"
    p.write_text("\r\n".join(lines[:300]) + "\r\n" + extra_rows, encoding="utf-8")
    return p


@criterion("US4.2", "US5.3", "GEN.2")
def test_us4_unreadable_and_unlinkable_rows_reported(settings, tmp_path):
    settings.osiris_csv = bad_csv(tmp_path,
        ";SW;SOCB;Sociologie;;Naam;Name;Naam;Name;2026;1;7-9-2026;13-11-2026;t1;8-6-2026;26-6-2026\r\n"           # no code
        "999001;SW;SOCB;Sociologie;ZZZ1;Naam;Name;Naam;Name;2026;1;31-2-2026;13-11-2026;t1;8-6-2026;26-6-2026\r\n"   # bad date
        "999001;SW;SOCB;Sociologie;ZZZ2;Naam;Name;Naam;Name;2026;1;7-9-2026;13-11-2026;t1;8-6-2026;26-6-2026\r\n")   # conflicting
    client = TestClient(create_app(settings), follow_redirects=False)
    login(client, "admin", "admin-password-123")
    report = client.get("/admin/integration").text
    assert "Row has no course code (CURSUS) or offering id (CBLO_ID)" in report
    assert "STARTDATUM &#39;31-2-2026&#39; is not a valid date" in report
    assert "is linked to course ZZZ1 on an earlier line, but to ZZZ2 here" in report
    assert "Rejected" in report and re.search(r"<td>30[0-9]</td>", report)  # line numbers shown


@criterion("US4.3", "US5.2", "US8.3")
def test_us4_osiris_data_identifiable(client):
    page = client.get(f"/course/{CODE}").text
    assert page.count("src-osiris") >= 2 and "From Osiris" in page
    assert "When and how to enrol" in page and "26 Apr 2027" in page


@criterion("US4.3", "US5.2")
def test_us4_osiris_identifiable_in_ooapi(admin):
    publish(admin)
    course = ooapi_course(admin)
    assert "organization" in course["ext"]["sources"]["osiris"] and "description" in course["ext"]["sources"]["backOffice"]
    off = admin.get(f"/ooapi/v5/courses/{course['courseId']}/offerings").json()["items"][0]
    assert off["ext"]["source"] == "osiris" and off["primaryCode"] == {"codeType": "offeringCode", "code": "384619"}


# ======================= US5 Link and combine =======================

@criterion("US5.1")
def test_us5_linked_on_course_code_documented():
    readme = (ROOT / "README.md").read_text()
    assert "Linked on the Osiris course code" in readme
    assert "Link key: the Osiris course code (CURSUS)" in (ROOT / "cursusinfo" / "integration.py").read_text()


@criterion("US5.2", "US8.3")
def test_us5_source_visible_to_admins(coordinator):
    publish(coordinator, name_en="Family sociology: an introduction")
    edit = coordinator.get(f"/admin/course/{CODE}").text
    assert "Osiris data" in edit and "Read-only here. Change these in Osiris." in edit
    page = coordinator.get(f"/course/{CODE}").text
    assert "From the coordinator" in page and "From Osiris" in page
    assert ooapi_course(coordinator)["ext"]["sources"]["backOffice"][-1] == "name"  # overridden name is marked


@criterion("US5.3", "GEN.2")
def test_us5_missing_information_shown_clearly(client):
    page = client.get(f"/course/{CODE}").text
    for msg in ("No description yet.", "No learning outcomes yet.", "No assessment information yet.", "No reading list yet.",
                "Not provided yet", "The coordinator has not published information for this course yet."):
        assert msg in page, msg


@criterion("US5.3")
def test_us5_unlinkable_input_reported(settings, tmp_path):
    Store(settings.database).submit("GONE-FROM-OSIRIS", {**GOOD, "learning_outcomes": ["x"]}, "soc")
    client = TestClient(create_app(settings), follow_redirects=False)
    login(client, "admin", "admin-password-123")
    report = client.get("/admin/integration").text
    assert "Back-office input that cannot be linked" in report and "GONE-FROM-OSIRIS" in report
    assert client.get("/course/GONE-FROM-OSIRIS").status_code == 404
    assert ooapi_course(client, "GONE-FROM-OSIRIS") is None


# ======================= US6 OOAPI =======================

@criterion("US6.1", "MAP.1")
def test_us6_data_mapping_fields_in_ooapi(admin):
    publish(admin, mode_of_delivery=["on campus", "hybrid"])
    c = ooapi_course(admin)
    # Input application fields
    assert c["abbreviation"] == CODE
    assert c["level"] == "bachelor" and c["teachingLanguage"] == "nld"
    assert c["modeOfDelivery"] == ["on campus", "hybrid"]
    assert c["studyLoad"] == {"studyLoadUnit": "ects", "value": 7.5}
    assert c["description"][0]["value"] == GOOD["description_en"]
    assert [x[0]["value"] for x in c["learningOutcomes"]] == ["Analyse family trends", "Explain theories of family change"]
    assert c["resources"] == ["Book A", "https://example.org/article"]
    assert c["assessment"][0]["value"] == GOOD["assessment"]
    assert c["name"][0]["value"] == "Family sociology: trends, theory and quantitative research"
    # Osiris fields: organisation chain university > faculty > department
    dept = admin.get(f"/ooapi/v5/organizations/{c['organization']}").json()
    fac = admin.get(f"/ooapi/v5/organizations/{dept['parent']}").json()
    uni = admin.get(f"/ooapi/v5/organizations/{fac['parent']}").json()
    assert (dept["organizationType"], dept["shortName"]) == ("department", "SOCB")
    assert (fac["organizationType"], fac["shortName"]) == ("faculty", "SW")
    assert (uni["organizationType"], uni["name"][0]["value"]) == ("root", "Utrecht University")
    # Docenten -> coordinators
    first_teacher = admin.app.state.s.osiris.courses[CODE].teachers[0]
    assert len(c["coordinators"]) == 5 and c["coordinators"][0] == uid("person", first_teacher)
    # Offering: academic year + start block, dates and enrolment window
    off = admin.get(f"/ooapi/v5/courses/{c['courseId']}/offerings").json()["items"][0]
    assert (off["startDate"], off["endDate"]) == ("2027-04-26", "2027-07-02")
    assert (off["enrollStartDate"], off["enrollEndDate"]) == ("2026-11-02", "2026-11-20")
    session = admin.get(f"/ooapi/v5/academic-sessions/{off['academicSession']}").json()
    assert session["primaryCode"]["code"] == "2026-4" and session["name"][0]["value"] == "Block 4 2026"
    year = admin.get(f"/ooapi/v5/academic-sessions/{session['parent']}").json()
    assert year["academicSessionType"] == "academic year" and year["primaryCode"]["code"] == "2026"


@criterion("US6.1")
def test_us6_name_override_from_input(admin):
    publish(admin, name_en="Families in Europe")
    assert ooapi_course(admin)["name"][0]["value"] == "Families in Europe"


@criterion("US6.2")
def test_us6_every_response_validated(admin):
    publish(admin)
    publish(admin, code="200300007")
    results = spec.self_check(admin.app.state.s.api)
    assert len(results) > 100 and [r for r in results if not r.ok] == []
    page = admin.get("/admin/ooapi-check").text
    assert "responses match the specification" in page
    # the validator really rejects non-compliant data
    assert spec.validate("/courses/{courseId}", {"courseId": "not-a-uuid", "name": []})


@criterion("US6.3")
def test_us6_security_documented(client):
    readme = (ROOT / "README.md").read_text()
    assert "read-only public course information" in readme and "RATE_LIMIT_API" in readme
    about = client.get("/about").text
    assert "Read-only, no login" in about
    assert client.post("/ooapi/v5/courses").status_code == 405  # documented: GET only
    deploy = (ROOT / "deploy" / "README.md").read_text()
    assert "Rate limiting" in deploy


# ======================= US7 Browse =======================

@criterion("US7.1")
def test_us7_overview_list(client):
    page = client.get("/").text
    assert '<ul class="cards">' in page and page.count('class="card"') == 30
    assert "1880 courses" in page
    assert "Next page" in page


@criterion("US7.2")
def test_us7_core_info_from_both_sources(admin):
    publish(admin)
    html = admin.get(f"/?q={CODE}").text
    card = html[html.index('class="card"'):]
    # Osiris: name, department, faculty, code, blocks
    for text in ("Family sociology", "Sociologie", "Social and Behavioural Sciences", f"Code {CODE}", "Runs in block 4"):
        assert text in card, text
    # Input tool: description, credits, language, level
    for text in ("A course about families", "7.5 EC", "Dutch", "Bachelor"):
        assert text in card, text


@criterion("US7.1", "US7.2")
def test_us7_search_and_filters(client):
    assert "Introduction to sociology" in client.get("/?q=sociology").text
    r = client.get("/?faculty=SW&department=SOCB&block=1").text
    assert "Introduction to sociology" in r and "Family sociology" not in r


# ======================= US8 Course details =======================

@criterion("US8.1", "US8.2")
def test_us8_combined_course_page(admin):
    publish(admin)
    page = admin.get(f"/course/{CODE}").text
    for text in ("About this course", "A course about families", "What you will learn", "Analyse family trends",
                 "How you are assessed", "Written exam (60%) and paper (40%)", "Reading list and materials", "Book A",
                 "7.5 EC", "Bachelor", "Dutch", "On campus",                       # input
                 "Block 4", "26 Apr 2027", "2 Jul 2027", "Enrolment period 2 Nov 2026", "5 teachers"):  # Osiris
        assert text in page, text


@criterion("US8.3")
def test_us8_source_visible_to_students_where_relevant(admin):
    publish(admin)
    page = admin.get(f"/course/{CODE}").text
    assert "From the coordinator" in page and "published" in page and "From Osiris" in page


# ======================= US9 Compare =======================

@criterion("US9.1")
def test_us9_compare_courses(admin):
    publish(admin)
    publish(admin, code="200300007", assessment="Two written exams")
    page = admin.get(f"/compare?c={CODE}&c=200300007").text
    assert "Family sociology" in page and "Introduction to sociology" in page
    assert 'class="differs"' in page and "Show only differences" in page
    assert "Runs in block 4" in page and "Runs in block 1" in page


# ======================= General =======================

@criterion("GEN.1")
def test_complete_data_flow(admin):
    """Osiris CSV + back-office input -> Integration -> Student UI and OOAPI, in one run."""
    assert "Family sociology" in admin.get(f"/course/{CODE}").text               # CSV -> Student UI
    assert ooapi_course(admin) is None                                          # nothing published yet
    assert publish(admin).status_code == 303                                    # back-office input
    student = admin.get(f"/course/{CODE}").text
    assert "Analyse family trends" in student and "26 Apr 2027" in student      # combined in Student UI
    c = ooapi_course(admin)
    assert c["learningOutcomes"][0][0]["value"] == "Analyse family trends"      # combined in OOAPI
    off = admin.get(f"/ooapi/v5/courses/{c['courseId']}/offerings").json()
    assert off["items"][0]["startDate"] == "2027-04-26"
    assert spec.validate("/courses/{courseId}", admin.get(f"/ooapi/v5/courses/{c['courseId']}").json()) == []


@criterion("GEN.2")
def test_clear_messages_for_empty_states(client):
    assert "No courses match these filters." in client.get("/?q=zzzz-no-such-course").text
    assert "Pick at least two courses to compare." in client.get("/compare").text
    r = client.get("/course/NOPE")
    assert r.status_code == 404 and "There is no course with code NOPE in the Osiris data." in r.text
    r = client.get("/ooapi/v5/courses?pageSize=7")
    assert r.status_code == 400 and "pageSize must be one of" in r.json()["detail"]
