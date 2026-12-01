"""Production safeguards: start-up checks, rate limits, safe Osiris reloads, health checks,
audit log, migrations, backups and privacy defaults."""

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import CSV, GOOD, csrf_of, login
from cursusinfo.config import Settings
from cursusinfo.main import create_app
from cursusinfo.ops import RateLimiter
from cursusinfo.store import MIGRATIONS, Store

ROOT = Path(__file__).resolve().parent.parent


def prod_settings(settings):
    settings.app_env = "production"
    settings.secret_key = "x" * 48
    settings._generated_secret = False
    settings.https_only_cookies = True
    settings.base_url = "https://cursusinfo.example.nl"
    settings.enable_local_login = False
    settings.oidc_issuer = "https://login.example.nl"
    settings.oidc_client_id = "cursusinfo"
    settings.oidc_client_secret = "secret"
    settings.contact_email = "support@uu.nl"
    return settings


# ---------- start-up checks ----------

def test_production_refuses_unsafe_settings(settings):
    settings.app_env = "production"
    with pytest.raises(RuntimeError) as e:
        create_app(settings)
    msg = str(e.value)
    for needle in ("HTTPS_ONLY_COOKIES", "BASE_URL", "ENABLE_LOCAL_LOGIN", "OIDC_ISSUER", "CONTACT_EMAIL"):
        assert needle in msg


def test_production_starts_with_safe_settings_and_sends_hsts(settings):
    client = TestClient(create_app(prod_settings(settings)), base_url="https://testserver")
    r = client.get("/")
    assert r.status_code == 200
    assert "max-age=31536000" in r.headers["strict-transport-security"]
    assert 'name="password"' not in client.get("/admin/login").text  # test login is off


def test_development_lists_problems_without_refusing(settings):
    assert Settings.production_problems(settings)  # dev defaults are not production-safe...
    assert TestClient(create_app(settings)).get("/").status_code == 200  # ...but still start


# ---------- rate limiting ----------

def test_rate_limiter_window():
    rl = RateLimiter(limit=3, window=60)
    assert [rl.hit("ip")[0] for _ in range(4)] == [True, True, True, False]
    assert rl.hit("other-ip")[0] is True
    assert RateLimiter(limit=0).hit("ip")[0] is True  # 0 = off


def test_api_rate_limit_returns_problem_json(settings):
    settings.rate_limit_api = 5
    client = TestClient(create_app(settings))
    codes = [client.get("/ooapi/v5/").status_code for _ in range(6)]
    assert codes == [200] * 5 + [429]
    r = client.get("/ooapi/v5/courses")
    assert r.headers["content-type"].startswith("application/problem+json")
    assert int(r.headers["retry-after"]) > 0
    assert client.get("/").status_code == 200  # student pages are not limited


def test_login_rate_limit_per_ip(settings):
    settings.rate_limit_login = 3
    client = TestClient(create_app(settings), follow_redirects=False)
    codes = [login(client, f"user{i}", "wrong").status_code for i in range(4)]
    assert codes[:3] == [401, 401, 401] and codes[3] == 429


# ---------- safe Osiris reloads ----------

def test_truncated_osiris_file_does_not_wipe_catalogue(settings, tmp_path):
    lines = CSV.read_bytes().split(b"\r\n")
    small = tmp_path / "osiris.csv"
    small.write_bytes(b"\r\n".join(lines[:200]))  # header + 199 rows: a cut-off export
    settings.osiris_csv = CSV
    app = create_app(settings)
    client = TestClient(app, follow_redirects=False)
    assert login(client, "admin", "admin-password-123").status_code == 303

    settings.osiris_csv = small
    page = client.get("/admin/integration")
    client.post("/admin/reload", data={"csrf": csrf_of(page.text)})
    assert len(app.state.s.osiris.courses) == 1880  # old data kept
    report = client.get("/admin/integration").text
    assert "rejected, previous data kept" in report and "cut off" in report
    health = client.get("/healthz").json()
    assert health["status"] == "ok" and "lastRejectedReload" in health
    assert any(e["event"] == "osiris_reload_rejected" for e in app.state.s.store.audit_entries())


def test_unreadable_osiris_file_keeps_previous_data(settings, tmp_path):
    app = create_app(settings)
    client = TestClient(app, follow_redirects=False)
    login(client, "admin", "admin-password-123")
    settings.osiris_csv = tmp_path / "missing.csv"
    client.post("/admin/reload", data={"csrf": csrf_of(client.get("/admin/integration").text)})
    assert len(app.state.s.osiris.courses) == 1880


def test_health_is_503_without_data(settings, tmp_path):
    settings.osiris_csv = tmp_path / "missing.csv"
    r = TestClient(create_app(settings)).get("/healthz")
    assert r.status_code == 503 and r.json()["status"] == "degraded"


def test_health_ok(client):
    body = client.get("/healthz").json()
    assert body["status"] == "ok" and body["courses"] == 1880


# ---------- audit log ----------

def test_audit_log_records_security_events(client):
    login(client, "soc", "wrong")
    login(client, "soc", "soc-password-123")
    client.get("/admin/course/200300073")  # other department -> denied
    page = client.get("/admin/course/200300004")
    client.post("/admin/course/200300004", data={**GOOD, "csrf": csrf_of(page.text), "action": "submit"})
    events = [e["event"] for e in client.app.state.s.store.audit_entries()]
    assert {"login_failed", "login", "access_denied", "publish"} <= set(events)
    assert client.get("/admin/audit").status_code == 403  # coordinators can't read it


def test_admin_can_read_audit_log(admin):
    r = admin.get("/admin/audit")
    assert r.status_code == 200 and "login" in r.text


# ---------- database ----------

def test_migrations_upgrade_old_database_without_losing_data(tmp_path):
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.executescript(MIGRATIONS[0] + "INSERT INTO course_input VALUES ('X', '{}', 'u', 't', NULL, NULL, NULL);")
    c.commit()
    c.close()
    s = Store(p)
    assert s.migrate() == len(MIGRATIONS)
    assert s.counts()["inputs"] == 1
    s.audit("test")


def test_newer_database_is_refused(tmp_path):
    p = tmp_path / "future.db"
    Store(p)
    c = sqlite3.connect(p)
    c.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
    c.commit()
    c.close()
    with pytest.raises(RuntimeError, match="newer than this application"):
        Store(p)


def test_backup_script_with_retention(settings, tmp_path):
    spec = importlib.util.spec_from_file_location("backup", ROOT / "scripts" / "backup.py")
    backup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backup)
    Store(settings.database).submit("200300004", {"description_en": "x"}, "u")
    settings.backup_dir = tmp_path / "backups"
    settings.backup_keep = 2
    for _ in range(3):
        target = backup.run(settings, verify=True)
    assert len([p for p in settings.backup_dir.iterdir()]) == 2
    assert Store(target / "cursusinfo.sqlite3").counts()["inputs"] == 1
    assert (target / "users.json").exists()


# ---------- privacy ----------

def test_staff_ids_hidden_by_default(client, settings):
    r = client.get("/course/200300004")
    staff = client.app.state.s.osiris.courses["200300004"].teachers[0]  # read from the CSV, not hard-coded
    assert staff not in r.text and "5 teachers listed in Osiris" in r.text
    assert "No courses match" in client.get(f"/?q={staff}").text  # not searchable either


def test_staff_ids_can_be_shown(settings):
    settings.show_staff_ids = True
    client = TestClient(create_app(settings))
    staff = client.app.state.s.osiris.courses["200300004"].teachers[0]
    assert staff in client.get("/course/200300004").text


# ---------- regressions found while debugging ----------

def test_removed_user_loses_access_immediately(settings):
    from cursusinfo.auth import UserDirectory
    client = TestClient(create_app(settings), follow_redirects=False)
    assert login(client, "soc", "soc-password-123").status_code == 303
    assert client.get("/admin/course/200300004").status_code == 200
    users = UserDirectory(settings.users_file)
    data = users._load()
    data.pop("soc")
    import json
    settings.users_file.write_text(json.dumps({"users": data}))
    assert client.get("/admin/course/200300004").status_code == 303  # signed out, sent to login


def test_changed_rights_apply_immediately(settings):
    from cursusinfo.auth import UserDirectory
    client = TestClient(create_app(settings), follow_redirects=False)
    login(client, "soc", "soc-password-123")
    assert client.get("/admin/course/200300073").status_code == 403  # PSYB course
    UserDirectory(settings.users_file).save_user("soc", role="coordinator", password="soc-password-123",
                                                departments=["SOCB", "PSYB"])
    assert client.get("/admin/course/200300073").status_code == 200


def test_corrupt_users_file_fails_closed(settings):
    from cursusinfo.auth import UserDirectory
    settings.users_file.write_text("{broken")
    client = TestClient(create_app(settings), follow_redirects=False)
    assert login(client, "admin", "admin-password-123").status_code == 401  # no crash, no access
    with pytest.raises(RuntimeError, match="corrupted"):
        UserDirectory(settings.users_file).save_user("x", role="admin", password="whatever-123")
    assert settings.users_file.read_text() == "{broken"  # not overwritten


def test_watcher_stops_cleanly(tmp_path):
    from cursusinfo.ops import OsirisWatcher
    w = OsirisWatcher(CSV, 1, lambda d: None)
    w.start()
    w.stop()
    w.join(timeout=3)
    assert not w.is_alive()


def test_list_varies_on_partial_header(client):
    assert "X-Partial" in client.get("/").headers["vary"]
    r = client.get("/", headers={"X-Partial": "1"})
    assert "X-Partial" in r.headers["vary"] and r.headers["cache-control"] == "no-store"


def test_blank_compare_codes_ignored(client):
    r = client.get("/compare?c=&c=%20&c=200300004")
    assert "Not found" not in r.text


def test_ooapi_bad_date_filter_is_400(admin):
    page = admin.get("/admin/course/200300004")
    admin.post("/admin/course/200300004", data={**GOOD, "csrf": csrf_of(page.text), "action": "submit"})
    cid = admin.get("/ooapi/v5/courses").json()["items"][0]["courseId"]
    assert admin.get(f"/ooapi/v5/courses/{cid}/offerings?since=garbage").status_code == 400
    assert admin.get(f"/ooapi/v5/courses/{cid}/offerings?since=2026-01-01").status_code == 200


def test_backup_refuses_missing_database(settings, tmp_path):
    spec = importlib.util.spec_from_file_location("backup", ROOT / "scripts" / "backup.py")
    backup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backup)
    settings.database = tmp_path / "does-not-exist.sqlite3"
    with pytest.raises(SystemExit, match="Nothing was backed up"):
        backup.run(settings)
    assert not settings.database.exists()
