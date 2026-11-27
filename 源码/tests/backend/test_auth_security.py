from __future__ import annotations

import base64
import asyncio
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.api import routes
from app.core import auth
from app.main import app
from app.repositories.content_assessment_task_history import InMemoryTaskHistoryRepository


def test_demo_login_is_off_by_default_and_never_discloses_credentials():
    with TestClient(app) as client:
        status = client.get('/v1/auth/mock/status')
        assert 'demo_login' not in status.json()
        assert client.post('/v1/auth/mock/demo-login', headers={'Origin': 'http://127.0.0.1:18093'}).status_code == 403


def test_explicit_test_demo_account_uses_signed_revocable_session(monkeypatch):
    monkeypatch.setattr(auth, 'DEMO_LOGIN_ENABLED', True)
    monkeypatch.setattr(auth, 'DEMO_USERNAME', 'tester')
    with TestClient(app) as client:
        status = client.get('/v1/auth/mock/status')
        assert status.json()['demo_login'] == {'username': 'tester', 'password': auth.MOCK_USERS['tester']['password']}
        assert auth.AUTH_SESSION_SECRET not in status.text
        assert set(status.json()) == {'authenticated', 'user', 'demo_login'}
        assert status.headers['cache-control'] == 'no-store'
        assert client.post('/v1/auth/mock/demo-login', headers={'Origin': 'https://untrusted.invalid'}).status_code == 403
        login = client.post('/v1/auth/mock/demo-login', json={'username': 'alice'}, headers={'Origin': 'http://127.0.0.1:18093'})
        assert login.status_code == 200
        assert login.json()['user_id'] == 'mock_tester'
        assert 'httponly' in login.headers['set-cookie'].lower()
        cookie = client.cookies.get(auth.AUTH_COOKIE_NAME)
        assert client.get('/v1/auth/mock/status').json()['authenticated'] is True
        client.post('/v1/auth/mock/logout', headers={'Origin': 'http://127.0.0.1:18093'})
        assert client.get('/v1/auth/mock/status', headers={'Cookie': f'{auth.AUTH_COOKIE_NAME}={cookie}'}).json()['authenticated'] is False


@pytest.mark.parametrize('changes', [
    {'RUNTIME_ENV': 'production'}, {'RUNTIME_ENV': 'local'},
    {'MOCK_AUTH_ENABLED': False}, {'MOCK_AUTH_ALLOWED': False}, {'DEMO_USERNAME': 'missing-account'},
])
def test_demo_login_rejects_wrong_environment_or_missing_account(monkeypatch, changes):
    monkeypatch.setattr(auth, 'DEMO_LOGIN_ENABLED', True)
    monkeypatch.setattr(auth, 'DEMO_USERNAME', 'tester')
    for name, value in changes.items():
        monkeypatch.setattr(auth, name, value)
    with pytest.raises(RuntimeError):
        auth.validate_auth_configuration()


def test_user_scoped_routes_reject_forged_scope_and_use_signed_session(monkeypatch):
    observed_scopes: list[str] = []

    class ScopeRecordingRepository:
        async def list_tasks(self, user_scope, **_kwargs):
            observed_scopes.append(user_scope)
            return [], 0

    monkeypatch.setattr(routes, "get_task_history_repo", lambda: ScopeRecordingRepository())

    with TestClient(app) as client:
        rejected = client.get("/v1/content-assessment/tasks", headers={"X-User-Scope": "victim"})
        assert rejected.status_code == 401

        login = client.post("/v1/auth/mock/login", json={
            "username": "security-test",
            "password": "correct-horse-battery-staple",
        }, headers={"Origin": "http://127.0.0.1:18093"})
        assert login.status_code == 200
        assert login.json()["user_id"] == "mock_security-test"
        set_cookie = login.headers["set-cookie"].lower()
        assert "httponly" in set_cookie
        assert "samesite=strict" in set_cookie

        response = client.get("/v1/content-assessment/tasks", headers={"X-User-Scope": "victim"})
        assert response.status_code == 200
        assert observed_scopes == ["mock_security-test"]

        status = client.get("/v1/auth/mock/status")
        assert status.json() == {
            "authenticated": True,
            "user": {"userId": "mock_security-test", "username": "security-test"},
        }

        client.post("/v1/auth/mock/logout", headers={"Origin": "http://127.0.0.1:18093"})
        assert client.get("/v1/content-assessment/tasks", headers={"X-User-Scope": "victim"}).status_code == 401


def test_mock_login_disabled_and_invalid_credentials_are_rejected(monkeypatch):
    monkeypatch.setattr(auth, "MOCK_AUTH_ENABLED", False)
    with TestClient(app) as client:
        disabled = client.post("/v1/auth/mock/login", json={
            "username": "security-test",
            "password": "correct-horse-battery-staple",
        }, headers={"Origin": "http://127.0.0.1:18093"})
        assert disabled.status_code == 403

    monkeypatch.setattr(auth, "MOCK_AUTH_ENABLED", True)
    with TestClient(app) as client:
        invalid = client.post("/v1/auth/mock/login", json={
            "username": "security-test",
            "password": "wrong-password",
        }, headers={"Origin": "http://127.0.0.1:18093"})
        assert invalid.status_code == 401
        assert client.get("/v1/content-assessment/tasks", headers={"X-User-Scope": "victim"}).status_code == 401


def test_signed_session_rejects_tampering_and_expired_session():
    user = auth.MOCK_USERS["security-test"]
    token = auth.create_session_cookie(user, now=100)
    assert auth.verify_session_cookie(token, now=101) == {
        "user_id": "mock_security-test",
        "username": "security-test",
    }
    assert auth.verify_session_cookie(token, now=100 + auth.AUTH_SESSION_TTL_SECONDS) is None
    replacement = "A" if token[-1] != "A" else "B"
    assert auth.verify_session_cookie(token[:-1] + replacement, now=101) is None


def test_public_cases_remain_available_without_a_session():
    with TestClient(app) as client:
        response = client.get("/v1/public-cases")
    assert response.status_code == 200


def test_https_session_cookie_is_secure_and_not_cacheable(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_COOKIE_SECURE", True)
    with TestClient(app, base_url="https://testserver") as client:
        login = client.post("/v1/auth/mock/login", json={
            "username": "security-test", "password": "correct-horse-battery-staple",
        }, headers={"Origin": "https://www.nstl.gov.cn"})
        assert login.status_code == 200
        assert "; secure" in login.headers["set-cookie"].lower()
        assert login.headers["cache-control"] == "no-store"
        assert client.get("/v1/auth/mock/status").json()["authenticated"] is True


def test_mock_auth_configuration_requires_explicit_test_only_opt_in(monkeypatch):
    monkeypatch.setattr(auth, "MOCK_AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "MOCK_AUTH_ALLOWED", False)
    monkeypatch.setattr(auth, "RUNTIME_ENV", "test")
    try:
        auth.validate_auth_configuration()
    except RuntimeError as exc:
        assert "MOCK_AUTH_ALLOWED" in str(exc)
    else:
        raise AssertionError("Mock auth must reject a missing explicit allow flag")

    monkeypatch.setattr(auth, "MOCK_AUTH_ALLOWED", True)
    monkeypatch.setattr(auth, "RUNTIME_ENV", "production")
    try:
        auth.validate_auth_configuration()
    except RuntimeError as exc:
        assert "only when ENV" in str(exc)
    else:
        raise AssertionError("Mock auth must reject production runtime configuration")

    monkeypatch.setattr(auth, "RUNTIME_ENV", "test")
    auth.validate_auth_configuration()


@pytest.mark.parametrize("configuration,error", [
    ({"AUTH_SESSION_SECRET": "short-secret"}, "at least 32 bytes"),
    ({"MOCK_USERS": {}}, "at least one test account"),
    ({"MOCK_USERS": {"weak": {"username": "weak", "user_id": "mock_weak", "password": "123456"}}}, "at least 12 characters"),
])
def test_mock_auth_startup_rejects_weak_or_missing_secrets(monkeypatch, configuration, error):
    for name, value in configuration.items():
        monkeypatch.setattr(auth, name, value)
    with pytest.raises(RuntimeError, match=error):
        auth.validate_auth_configuration()


@pytest.mark.parametrize("headers", [
    {},
    {"Origin": "https://untrusted.example"},
    {"Origin": "null"},
    {"Origin": "https://www.nstl.gov.cn.untrusted.example"},
    {"Origin": "http://127.0.0.1:18093/path"},
])
def test_login_and_cookie_mutations_reject_missing_or_untrusted_origins(headers, session_headers):
    with TestClient(app) as client:
        login = client.post("/v1/auth/mock/login", json={
            "username": "security-test", "password": "correct-horse-battery-staple",
        }, headers=headers)
        assert login.status_code == 403
        assert "set-cookie" not in login.headers

        signed = session_headers("alice")
        signed.pop("Origin")
        signed.update(headers)
        mutation = client.post("/v1/content-assessment/run", json={"user_input": "test"}, headers=signed)
        assert mutation.status_code == 403
        assert client.post("/v1/auth/mock/logout", headers=signed).status_code == 403


def test_session_is_invalidated_after_account_removal_or_password_rotation(monkeypatch):
    user = auth.MOCK_USERS["security-test"]
    token = auth.create_session_cookie(user, now=100)
    monkeypatch.setattr(auth, "MOCK_USERS", {**auth.MOCK_USERS, "security-test": {**user, "password": "rotated-password-value"}})
    assert auth.verify_session_cookie(token, now=101) is None
    monkeypatch.setattr(auth, "MOCK_USERS", {})
    assert auth.verify_session_cookie(token, now=101) is None


@pytest.mark.parametrize("patch", [
    {"iss": "another-service"},
    {"exp": 100 + auth.AUTH_SESSION_TTL_SECONDS + 1},
    {"iat": True},
    {"exp": True},
    {"username": []},
    {"sub": "mock_another-account"},
])
def test_signed_session_strictly_validates_claims(patch):
    token = auth.create_session_cookie(auth.MOCK_USERS["security-test"], now=100)
    encoded = token.split(".", 1)[0]
    payload = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    payload.update(patch)
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    signature = base64.urlsafe_b64encode(hmac.new(
        auth.AUTH_SESSION_SECRET.encode(), encoded.encode(), hashlib.sha256,
    ).digest()).rstrip(b"=").decode()
    assert auth.verify_session_cookie(f"{encoded}.{signature}", now=101) is None


def test_login_repeated_failures_are_throttled(monkeypatch):
    monkeypatch.setattr(auth, "_login_failures", {})
    with TestClient(app) as client:
        for _ in range(auth._LOGIN_FAILURE_LIMIT):
            response = client.post("/v1/auth/mock/login", json={
                "username": "security-test", "password": "incorrect-value",
            }, headers={"Origin": "http://127.0.0.1:18093"})
            assert response.status_code == 401
        rejected = client.post("/v1/auth/mock/login", json={
            "username": "security-test", "password": "correct-horse-battery-staple",
        }, headers={"Origin": "http://127.0.0.1:18093"})
        assert rejected.status_code == 429
        assert rejected.headers["retry-after"] == "300"


@pytest.mark.parametrize("method,path", [
    ("GET", "/v1/tasks"),
    ("POST", "/v1/content-assessment/run"),
    ("GET", "/v1/content-assessment/tasks/private-task"),
    ("GET", "/v1/content-assessment/tasks/private-task/stream?user_scope=mock_alice"),
    ("GET", "/v1/content-assessment/tasks/private-task/export?format=md"),
    ("POST", "/v1/content-assessment/tasks/private-task/confirmation"),
    ("POST", "/v1/content-assessment/tasks/private-task/stop"),
    ("DELETE", "/v1/content-assessment/tasks/private-task"),
    ("POST", "/v1/topic-selection/run"),
    ("GET", "/v1/topic-selection/tasks/private-task"),
    ("GET", "/v1/topic-selection/tasks/private-task/stream?user_scope=mock_alice"),
    ("GET", "/v1/topic-selection/tasks/private-task/export?format=md"),
    ("POST", "/v1/files/upload"),
    ("GET", "/v1/files/file_0123456789abcdef.txt"),
    ("GET", "/v1/parsed-files/private-file"),
    ("POST", "/v1/parsed-files/batch"),
    ("POST", "/api/platform/feedback/submit"),
    ("POST", "/api/service/nstl/web/user-feedback/submit"),
])
def test_private_api_families_cannot_authenticate_with_caller_scope(method, path):
    with TestClient(app) as client:
        response = client.request(method, path, headers={
            "X-User-Scope": "mock_alice", "Origin": "http://127.0.0.1:18093",
        })
        assert response.status_code == 401


@pytest.mark.parametrize("cookie", ["invalid", "...", "broken.signature", "A" * 4097])
def test_invalid_cookie_is_rejected_without_server_error(cookie):
    with TestClient(app) as client:
        response = client.get("/v1/tasks", headers={"Cookie": f"{auth.AUTH_COOKIE_NAME}={cookie}"})
        assert response.status_code == 401


def test_non_ascii_session_is_invalid_instead_of_raising():
    assert auth.verify_session_cookie("é.invalid") is None


def test_logout_revokes_a_copied_cookie_across_clients(session_headers):
    signed = session_headers("alice")
    with TestClient(app) as original:
        assert original.get("/v1/auth/mock/status", headers=signed).json()["authenticated"] is True
        logout = original.post("/v1/auth/mock/logout", headers=signed)
        assert logout.status_code == 200
    with TestClient(app) as replay:
        assert replay.get("/v1/auth/mock/status", headers=signed).json()["authenticated"] is False
        assert replay.get("/v1/tasks", headers=signed).status_code == 401


def test_relogin_revokes_the_previous_cookie():
    credentials = {"username": "security-test", "password": "correct-horse-battery-staple"}
    with TestClient(app) as browser:
        first = browser.post("/v1/auth/mock/login", json=credentials,
                             headers={"Origin": "http://127.0.0.1:18093"})
        assert first.status_code == 200
        previous = browser.cookies.get(auth.AUTH_COOKIE_NAME)
        second = browser.post("/v1/auth/mock/login", json=credentials,
                              headers={"Origin": "http://127.0.0.1:18093"})
        assert second.status_code == 200
        assert browser.cookies.get(auth.AUTH_COOKIE_NAME) != previous
        assert browser.get("/v1/auth/mock/status").json()["authenticated"] is True
    with TestClient(app) as replay:
        assert replay.get("/v1/auth/mock/status", headers={
            "Cookie": f"{auth.AUTH_COOKIE_NAME}={previous}",
        }).json()["authenticated"] is False


@pytest.mark.parametrize("method,path", [
    ("GET", "/v1/tasks"),
    ("GET", "/v1/auth/mock/status"),
    ("POST", "/v1/auth/mock/logout"),
    ("POST", "/v1/auth/mock/login"),
])
def test_session_store_failure_closes_access_with_503(monkeypatch, session_headers, method, path):
    class UnavailableStore:
        async def is_revoked(self, _token_hash):
            raise auth.AuthSessionStorageError("unavailable storage detail")

        async def revoke(self, _token_hash, _ttl):
            raise auth.AuthSessionStorageError("unavailable storage detail")

    monkeypatch.setattr(auth, "get_session_revocations", UnavailableStore)
    with TestClient(app) as client:
        response = client.request(method, path, headers=session_headers("alice"), json={
            "username": "security-test", "password": "correct-horse-battery-staple",
        })
        assert response.status_code == 503
        assert "unavailable storage detail" not in response.text


@pytest.mark.parametrize("handler,task_type", [
    (routes.stream_task, "创新性评估"),
    (routes.stream_topic_selection_task, "智能选题"),
])
def test_open_stream_stops_after_session_revocation(monkeypatch, authenticated_scope, handler, task_type):
    class RunningTaskRepository:
        reads = 0

        async def get(self, task_id, user_scope):
            self.reads += 1
            return {"task_id": task_id, "user_scope": user_scope, "task_type": task_type,
                    "status": "running", "updated_at": str(self.reads)}

    repo = RunningTaskRepository()
    monkeypatch.setattr(routes, "get_task_history_repo", lambda: repo)
    monkeypatch.setattr(routes, "_assessment_reader_task", lambda task: task)
    cookie = auth.create_session_cookie(auth.MOCK_USERS["alice"])
    request = Request({"type": "http", "method": "GET", "path": "/stream", "headers": [
        (b"cookie", f"{auth.AUTH_COOKIE_NAME}={cookie}".encode()),
    ]})

    async def consume():
        with authenticated_scope("alice"):
            response = await handler("private-task", request, x_user_scope=None, user_scope=None)
            assert response.headers["cache-control"] == "no-store"
            iterator = response.body_iterator
            assert "event: state" in await anext(iterator)
            await auth.revoke_session(cookie)
            assert "event: auth_expired" in await anext(iterator)
            with pytest.raises(StopAsyncIteration):
                await anext(iterator)
        # Revocation is checked before another private task read.
        assert repo.reads == 1

    asyncio.run(consume())


@pytest.mark.parametrize("agent,task_type", [
    ("content-assessment", "创新性评估"),
    ("topic-selection", "智能选题"),
])
def test_task_reads_mutations_exports_and_streams_cannot_cross_accounts(monkeypatch, session_headers, agent, task_type):
    repo = InMemoryTaskHistoryRepository()
    asyncio.run(repo.create({
        "task_id": "alice-private-task", "user_scope": "mock_alice", "task_type": task_type,
        "status": "completed", "title": "private title", "created_at": "2026-11-24T00:00:00+08:00",
        "updated_at": "2026-11-24T00:00:00+08:00", "state": {},
    }))
    monkeypatch.setattr(routes, "get_task_history_repo", lambda: repo)
    base = f"/v1/{agent}/tasks/alice-private-task"
    attacker = {**session_headers("bob"), "X-User-Scope": "mock_alice"}
    with TestClient(app) as client:
        for method, suffix in [("GET", ""), ("DELETE", ""), ("POST", "/stop"),
                               ("GET", "/export?format=md"), ("GET", "/reviews")]:
            response = client.request(method, base + suffix, headers=attacker)
            assert response.status_code == 404, (method, suffix, response.text)
        stream = client.get(base + "/stream?user_scope=mock_alice", headers=attacker)
        assert stream.status_code == 200
        assert "event: error" in stream.text
        assert "private title" not in stream.text
        assert client.get(f"/v1/{agent}/tasks", headers=attacker).json().get("items") == []
    # Cross-account stop/delete requests must not change the owner's record.
    assert asyncio.run(repo.get("alice-private-task", "mock_alice"))["status"] == "completed"
