"""The pages: sign-in, sessions, the cross-site guard, and what each shows.

Supabase is replaced by FakeSessions and token checking by an authenticator
that also knows what an expired token is; everything else — routing, cookies,
templates, the core — is real.
"""

from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app.access import InvalidToken
from app.deps import get_authenticator, get_repository
from app.main import app
from app.web import session as sess
from app.web.pages import get_sessions

from fakes import FakeAuthenticator, FakeSessions, InMemoryRepository

BASE = "http://localhost:8000"  # PUBLIC_BASE_URL's default
SAME_SITE = {"Origin": BASE}


class _Authenticator(FakeAuthenticator):
    """FakeAuthenticator, plus tokens that have expired."""

    def authenticate(self, token):
        if token.startswith("expired"):
            raise InvalidToken("Signature has expired")
        return super().authenticate(token)


@pytest.fixture
def repo():
    r = InMemoryRepository()
    rig = r.create_project("Rig A", "FTH", drive_folder_id="folder-a")
    other = r.create_project("Rig Secret", "HMF", drive_folder_id="folder-b")
    r.add_member(rig.id, "op-di", "reviewer")
    r.add_member(other.id, "op-luke", "admin")
    for short in ("PAR-101", "PAR-33", "PAR-9"):
        r.get_or_create_joint(rig.id, short)
    return r


@pytest.fixture
def rig(repo):
    return next(p for p in repo.projects.values() if p.name == "Rig A")


@pytest.fixture
def sessions():
    return FakeSessions(passwords={"di@example.com": ("pw", "op-di")})


@pytest.fixture
def client(repo, sessions, monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("WEB_PASSWORD_LOGIN", raising=False)
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_authenticator] = lambda: _Authenticator()
    app.dependency_overrides[get_sessions] = lambda: sessions
    c = TestClient(app, base_url=BASE, follow_redirects=False)
    yield c
    app.dependency_overrides.clear()


def _signed_in(client, operator="op-di"):
    client.cookies.set(sess.ACCESS_COOKIE, operator)
    client.cookies.set(sess.REFRESH_COOKIE, f"refresh:{operator}")
    return client


def _set_cookies(response) -> dict:
    """Set-Cookie headers by name, with their attributes, lower-cased."""
    out = {}
    for header in response.headers.get_list("set-cookie"):
        name = header.split("=", 1)[0]
        out[name] = header.lower()
    return out


# ---------------------------------------------------------------------------
# Signing in
# ---------------------------------------------------------------------------


def test_pages_send_a_stranger_to_sign_in_and_back(client):
    r = client.get("/projects?x=1")
    assert r.status_code == 303
    assert r.headers["location"] == "/login?next=/projects%3Fx%3D1"


def test_the_sign_in_page_offers_google_only_by_default(client):
    r = client.get("/login")
    assert "Continue with Google" in r.text
    assert 'type="password"' not in r.text


def test_google_sign_in_uses_pkce(client):
    r = client.get("/auth/google?next=/projects/abc")

    assert r.status_code == 303
    query = parse_qs(urlparse(r.headers["location"]).query)
    verifier = client.cookies.get(sess.VERIFIER_COOKIE)
    # Only the hash of the secret goes to Supabase; the secret stays here.
    assert query["code_challenge"] == [sess.challenge_for(verifier)]
    assert verifier not in r.headers["location"]
    assert query["redirect_to"] == [f"{BASE}/auth/callback?next=/projects/abc"]
    cookie = _set_cookies(r)[sess.VERIFIER_COOKIE]
    assert "httponly" in cookie and "path=/auth" in cookie


def test_the_callback_exchanges_the_code_for_a_session(client, sessions):
    r = client.get("/auth/google?next=/projects")
    challenge = parse_qs(urlparse(r.headers["location"]).query)["code_challenge"][0]
    sessions.codes["the-code"] = (challenge, "op-di")

    r = client.get("/auth/callback?code=the-code&next=/projects")

    assert r.status_code == 303 and r.headers["location"] == "/projects"
    cookies = _set_cookies(r)
    for name in (sess.ACCESS_COOKIE, sess.REFRESH_COOKIE):
        assert "httponly" in cookies[name] and "samesite=lax" in cookies[name]
    assert client.get("/projects").status_code == 200


def test_a_code_without_its_verifier_is_refused(client, sessions):
    sessions.codes["the-code"] = (sess.challenge_for("whatever"), "op-di")

    r = client.get("/auth/callback?code=the-code")

    assert r.status_code == 303 and r.headers["location"].startswith("/login?error=")
    assert sess.ACCESS_COOKIE not in _set_cookies(r)


def test_the_return_address_cannot_point_off_site(client, sessions):
    """An open redirect would let a link through our sign-in land anywhere."""
    r = client.get("/auth/google?next=//evil.example/x")
    challenge = parse_qs(urlparse(r.headers["location"]).query)["code_challenge"][0]
    sessions.codes["c"] = (challenge, "op-di")

    r = client.get("/auth/callback?code=c&next=//evil.example/x")

    assert r.headers["location"] == "/projects"


def test_password_sign_in_exists_only_when_switched_on(client, monkeypatch):
    form = {"email": "di@example.com", "password": "pw", "next": "/projects"}
    assert client.post("/login", data=form, headers=SAME_SITE).status_code == 404

    monkeypatch.setenv("WEB_PASSWORD_LOGIN", "1")
    assert 'type="password"' in client.get("/login").text
    bad = client.post("/login", data={**form, "password": "nope"}, headers=SAME_SITE)
    assert bad.status_code == 401 and "Invalid login credentials" in bad.text
    good = client.post("/login", data=form, headers=SAME_SITE)
    assert good.status_code == 303 and sess.ACCESS_COOKIE in _set_cookies(good)


def test_an_expired_session_is_renewed_on_the_way_through(client):
    client.cookies.set(sess.ACCESS_COOKIE, "expired-token")
    client.cookies.set(sess.REFRESH_COOKIE, "refresh:op-di")

    r = client.get("/projects")

    assert r.status_code == 200
    assert "Rig A" in r.text
    assert sess.ACCESS_COOKIE in _set_cookies(r)  # the new one, written back


def test_a_dead_session_goes_back_to_sign_in(client):
    client.cookies.set(sess.ACCESS_COOKIE, "expired-token")
    client.cookies.set(sess.REFRESH_COOKIE, "not-a-refresh-token")

    assert client.get("/projects").status_code == 303


def test_signing_out_ends_the_session_everywhere(client, sessions):
    _signed_in(client)

    r = client.post("/logout", headers=SAME_SITE)

    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert sessions.signed_out == ["op-di"]
    cookies = _set_cookies(r)
    assert all(name in cookies for name in (sess.ACCESS_COOKIE, sess.REFRESH_COOKIE))


# ---------------------------------------------------------------------------
# The cross-site guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Referer": "https://evil.example/page"},
        {},
    ],
)
def test_a_change_from_another_site_is_refused(client, sessions, headers):
    """The browser sends our cookies with any site's form; this is the stop."""
    _signed_in(client)

    r = client.post("/logout", headers=headers)

    assert r.status_code == 403
    assert sessions.signed_out == []


# ---------------------------------------------------------------------------
# Projects and the dashboard
# ---------------------------------------------------------------------------


def test_projects_lists_only_your_own_with_your_role(client):
    r = _signed_in(client).get("/projects")

    assert "Rig A" in r.text and "Reviewer" in r.text
    assert "Rig Secret" not in r.text


def test_the_dashboard_lists_joints_in_natural_order(client, rig):
    r = _signed_in(client).get(f"/projects/{rig.id}")

    assert r.status_code == 200
    text = r.text
    assert text.index("PAR-9") < text.index("PAR-33") < text.index("PAR-101")
    assert "You are Reviewer" in text


def test_the_dashboard_filters_by_search_and_status(client, rig):
    c = _signed_in(client)

    assert "PAR-101" not in c.get(f"/projects/{rig.id}?q=33").text.split("<tbody>")[1]
    assert "No joints match" in c.get(f"/projects/{rig.id}?status=uploaded").text


def test_the_table_refreshes_on_its_own(client, rig):
    r = _signed_in(client).get(f"/projects/{rig.id}/joints-table?q=PAR")

    assert r.status_code == 200
    assert r.text.lstrip().startswith('<div class="table-wrap" id="joints"')
    assert "<html" not in r.text


def test_someone_elses_project_looks_like_no_project(client, repo):
    secret = next(p for p in repo.projects.values() if p.name == "Rig Secret")

    r = _signed_in(client).get(f"/projects/{secret.id}")

    assert r.status_code == 404
    assert "Rig Secret" not in r.text


def test_text_from_the_photos_is_escaped(client, repo, rig):
    """Short numbers come from folder names, which anyone with Drive access
    can type. A page must never let one run as script."""
    repo.get_or_create_joint(rig.id, "<script>alert(1)</script>")

    r = _signed_in(client).get(f"/projects/{rig.id}")

    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;" in r.text


def test_a_page_opened_at_another_address_goes_to_the_right_one(sessions):
    """127.0.0.1 is localhost to a person, not to a cookie or the origin check."""
    app.dependency_overrides[get_sessions] = lambda: sessions
    elsewhere = TestClient(app, base_url="http://127.0.0.1:8000", follow_redirects=False)

    r = elsewhere.get("/login?next=/projects")

    assert r.status_code == 307
    assert r.headers["location"] == "http://localhost:8000/login?next=/projects"
    assert elsewhere.get("/health").status_code == 200  # not a page: answered where asked
    app.dependency_overrides.clear()
