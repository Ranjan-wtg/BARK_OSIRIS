from conftest import GOOD, csrf_of, login

CODE = "200300004"  # Sociologie (SOCB)
OTHER = "200300073"  # Psychologie (PSYB)


def edit(client, code, action, **overrides):
    page = client.get(f"/admin/course/{code}")
    data = {**GOOD, **overrides, "csrf": csrf_of(page.text), "action": action}
    return client.post(f"/admin/course/{code}", data=data)


# ---------- Student UI (US7, US8, US9) ----------

def test_student_pages_need_no_login(client):
    r = client.get("/")
    assert r.status_code == 200 and "1880 courses" in r.text
    assert client.get(f"/course/{CODE}").status_code == 200
    assert client.get("/compare").status_code == 200


def test_search_and_filters(client):
    r = client.get("/?q=sociology")
    assert "Introduction to sociology" in r.text
    r = client.get("/?faculty=SW&department=SOCB&block=1")
    assert "Introduction to sociology" in r.text and "Family sociology" not in r.text
    r = client.get("/?q=zzzznotacourse")
    assert "No courses match" in r.text
    partial = client.get("/?q=sociology", headers={"X-Partial": "1"})
    assert "<html" not in partial.text and "course" in partial.text


def test_unknown_course_gives_clear_404(client):
    r = client.get("/course/NOPE")
    assert r.status_code == 404 and "no course with code NOPE" in r.text


def test_compare(client):
    r = client.get(f"/compare?c={CODE}&c={OTHER}&c=NOPE")
    assert r.status_code == 200
    assert "Family sociology" in r.text and "Clinical Neuropsychology" in r.text
    assert "Not found in Osiris: NOPE" in r.text


# ---------- Authentication and access rights (US3) ----------

def test_back_office_requires_login(client):
    r = client.get(f"/admin/course/{CODE}")
    assert r.status_code == 303 and r.headers["location"].startswith("/admin/login")


def test_wrong_password_and_throttle(client):
    for _ in range(5):
        assert login(client, "soc", "wrong").status_code == 401
    assert login(client, "soc", "soc-password-123").status_code == 429


def test_coordinator_only_edits_own_department(coordinator):
    assert coordinator.get(f"/admin/course/{CODE}").status_code == 200
    r = coordinator.get(f"/admin/course/{OTHER}")
    assert r.status_code == 403 and "PSYB" in r.text
    assert coordinator.get("/admin/ooapi-check").status_code == 403


def test_csrf_required(coordinator):
    r = coordinator.post(f"/admin/course/{CODE}", data={**GOOD, "action": "save", "csrf": "forged"})
    assert r.status_code == 400


def test_security_headers(client):
    r = client.get("/")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"


# ---------- Back-office input (US1, US2) and integration (US5) ----------

def test_draft_then_publish_flow(coordinator):
    # A half-finished draft can be saved, and stays invisible to students.
    r = edit(coordinator, CODE, "save", assessment="", learning_outcomes="")
    assert r.status_code == 303
    page = coordinator.get(f"/admin/course/{CODE}")
    assert "Draft saved" in page.text and "Still missing" in page.text
    assert "No description yet." in coordinator.get(f"/course/{CODE}").text

    # Publishing with missing required fields is refused, with a clear message.
    r = edit(coordinator, CODE, "submit", assessment="")
    assert r.status_code == 422 and "Assessment is required before publishing" in r.text

    # Complete input publishes; the student page shows both sources.
    assert edit(coordinator, CODE, "submit").status_code == 303
    student = coordinator.get(f"/course/{CODE}").text
    assert "Analyse family trends" in student
    assert "src-osiris" in student and "src-input" in student

    # Further edits stay pending until published again.
    edit(coordinator, CODE, "save", assessment="Only a paper")
    assert "Written exam (60%)" in coordinator.get(f"/course/{CODE}").text
    assert "Only a paper" in coordinator.get(f"/admin/course/{CODE}/preview").text
    hist = coordinator.get(f"/admin/course/{CODE}/history").text
    assert "Published" in hist and "Only a paper" in hist


def test_invalid_values_rejected(coordinator):
    r = edit(coordinator, CODE, "save", study_load_ects="abc", level="phd-ish", description_en="short")
    assert r.status_code == 422
    assert "Enter a number" in r.text and "Choose one of the options" in r.text and "at least 40 characters" in r.text


def test_input_only_for_courses_in_osiris(admin):
    r = admin.get("/admin/course/NOT-IN-OSIRIS")
    assert r.status_code == 404 and "does not exist in the Osiris data" in r.text


def test_integration_report(admin):
    r = admin.get("/admin/integration")
    assert r.status_code == 200
    assert "6302" in r.text and "Non-standard start block" in r.text


# ---------- OOAPI endpoint (US6) ----------

def test_ooapi_only_published_and_valid(admin):
    from cursusinfo import spec
    assert admin.get("/ooapi/v5/courses").json()["items"] == []
    edit(admin, CODE, "submit")
    body = admin.get("/ooapi/v5/courses").json()
    assert len(body["items"]) == 1 and body["items"][0]["abbreviation"] == CODE
    assert spec.validate("/courses", body) == []

    cid = body["items"][0]["courseId"]
    course = admin.get(f"/ooapi/v5/courses/{cid}").json()
    assert spec.validate("/courses/{courseId}", course) == []
    assert course["learningOutcomes"][0][0]["value"] == "Analyse family trends"

    offerings = admin.get(f"/ooapi/v5/courses/{cid}/offerings").json()
    assert spec.validate("/courses/{courseId}/offerings", offerings) == []
    assert offerings["items"][0]["startDate"] == "2027-04-26"

    report = admin.get("/admin/ooapi-check.json").json()
    assert report["checked"] > 300 and report["failed"] == 0


def test_ooapi_errors_are_problem_json(client):
    r = client.get("/ooapi/v5/courses/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/problem+json")
    r = client.get("/ooapi/v5/courses?pageSize=7")
    assert r.status_code == 400 and "pageSize" in r.json()["detail"]
    assert client.post("/ooapi/v5/courses").status_code == 405


def test_ooapi_root_and_organizations(client):
    from cursusinfo import spec
    assert spec.validate("/", client.get("/ooapi/v5/").json()) == []
    orgs = client.get("/ooapi/v5/organizations?pageSize=250").json()
    assert spec.validate("/organizations", orgs) == []
    assert any(o["organizationType"] == "root" for o in orgs["items"])


def test_placeholder_input_is_rejected(coordinator):
    r = edit(coordinator, CODE, "save", name_en="0", resources="Book A\nn.v.t.")
    assert r.status_code == 422
    assert "&#39;0&#39; is a placeholder" in r.text and "Remove placeholder lines" in r.text


def test_osiris_zero_name_not_shown(client):
    page = client.get("/course/IA3V25001").text
    assert "<h1>Islamitische filosofie</h1>" in page
    listing = client.get("/?q=IA3V25001").text
    assert ">0</a>" not in listing and "Islamitische filosofie" in listing
    assert client.get("/course/202500001").status_code == 404  # dummy test course left out
