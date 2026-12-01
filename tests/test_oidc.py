"""End-to-end OpenID Connect sign-in against a real (mock) OIDC provider over HTTP.

Covers the full authorization-code flow with PKCE, state and nonce, ID-token
verification (RS256, keys fetched from the provider's JWKS), and the split between
authentication (the IdP) and authorisation (data/users.json).
"""

import httpx
import pytest
from fastapi.testclient import TestClient
from oidc_provider_mock import User, run_server_in_thread

from cursusinfo.auth import UserDirectory
from cursusinfo.main import create_app


@pytest.fixture(scope="module")
def idp():
    users = [User(sub="u-1001", claims={"preferred_username": "soc", "name": "Soc Coordinator"}),
             User(sub="u-2002", claims={"preferred_username": "nobody"})]
    with run_server_in_thread(user_claims=users) as server:
        yield f"http://localhost:{server.server_port}"


def oidc_client(settings, idp):
    settings.oidc_issuer = idp
    settings.oidc_client_id = "cursusinfo"
    settings.oidc_client_secret = "test-client-secret"
    settings.base_url = "http://testserver"
    settings.enable_local_login = False
    UserDirectory(settings.users_file).save_user("soc", role="coordinator", departments=["SOCB"])  # no password
    return TestClient(create_app(settings), follow_redirects=False)


def sign_in(client, sub):
    start = client.get("/admin/login/oidc")
    assert start.status_code == 302
    auth_url = start.headers["location"]
    assert "code_challenge=" in auth_url and "state=" in auth_url and "nonce=" in auth_url
    idp_resp = httpx.post(auth_url, data={"sub": sub}, follow_redirects=False)
    callback = idp_resp.headers["location"]
    assert callback.startswith("http://testserver/admin/auth/callback?code=")
    return client.get(callback.removeprefix("http://testserver"))


def test_oidc_login_grants_local_rights(settings, idp):
    client = oidc_client(settings, idp)
    r = sign_in(client, "u-1001")
    assert r.status_code == 303 and r.headers["location"] == "/admin"
    page = client.get("/admin")
    assert "oidc login" in page.text and "can edit departments SOCB" in page.text
    assert client.get("/admin/course/200300004").status_code == 200
    assert client.get("/admin/course/200300073").status_code == 403  # other department


def test_oidc_user_without_rights_is_refused(settings, idp):
    client = oidc_client(settings, idp)
    r = sign_in(client, "u-2002")
    assert r.status_code == 403 and "no rights to manage course information" in r.text
    assert client.get("/admin").status_code == 303  # still not signed in


def test_local_login_can_be_switched_off(settings, idp):
    client = oidc_client(settings, idp)
    page = client.get("/admin/login")
    assert "Sign in with your institution account" in page.text and 'name="password"' not in page.text


def test_forged_callback_is_rejected(settings, idp):
    client = oidc_client(settings, idp)
    client.get("/admin/login/oidc")
    r = client.get("/admin/auth/callback?code=made-up&state=wrong")
    assert r.status_code == 400
