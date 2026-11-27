import ipaddress
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import pytest


BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
PROJECT_DIR = Path(__file__).resolve().parents[1]
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

# Pytest stays offline even if the invoking shell has shared service settings.
# Model and service contract tests supply local fixtures or mock transports.
os.environ["CONTENT_ASSESSMENT_LLM_ENABLED"] = "false"
os.environ["LITERATURE_SEARCH_API_URL"] = ""
os.environ["LITERATURE_FULLTEXT_API_URL"] = ""
os.environ["SENSITIVE_CHECK_API_URL"] = ""
# Exercise server login in tests without depending on a developer's environment.
os.environ["CONTENT_ASSESSMENT_MOCK_AUTH_ENABLED"] = "true"
os.environ["CONTENT_ASSESSMENT_MOCK_AUTH_ALLOWED"] = "true"
os.environ["ENV"] = "test"
_test_users = {
    "security-test": "correct-horse-battery-staple",
    **{name: "pytest-only-password-value" for name in (
        "alice", "bob", "owner", "other", "reviewer", "default", "user_001",
        "user_confirmation", "user_review", "reader", "tester", "platform_admin", "case-topic-urban-heat-v2",
        "case-topic-phage-v2", "case-topic-perovskite-v2", "case-assessment-platform",
        "case-assessment-drug", "case-assessment-battery-v2", "case-assessment-chip-v2",
        "case-assessment-standard", "case-assessment-cost",
    )},
}
os.environ["CONTENT_ASSESSMENT_MOCK_USERS"] = ",".join(
    f"{username}:{password}" for username, password in _test_users.items()
)
os.environ["CONTENT_ASSESSMENT_SESSION_SECRET"] = "pytest-only-session-secret-at-least-32-bytes"
os.environ["CONTENT_ASSESSMENT_AUTH_COOKIE_SECURE"] = "false"
# Set before application imports: TestClient startup and every unpatched
# repository access must stay away from the shared deployment database.
os.environ["USE_MEMORY_STORE"] = "true"
os.environ["ALLOWED_ORIGINS"] = "http://127.0.0.1:18093,http://localhost:18093,https://www.nstl.gov.cn"


@pytest.fixture(autouse=True)
def offline_network(monkeypatch):
    """Allow local fixtures and mock transports; fail on live HTTP services."""
    import httpx
    import requests.adapters

    def check_target(url):
        host = urlsplit(str(url)).hostname or ""
        if host.lower() == "localhost":
            return
        try:
            local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = False
        if not local:
            pytest.fail("Live HTTP access is disabled in pytest; use a mock transport")

    handle_request = httpx.HTTPTransport.handle_request
    handle_async_request = httpx.AsyncHTTPTransport.handle_async_request
    adapter_send = requests.adapters.HTTPAdapter.send

    def local_request(self, request):
        check_target(request.url)
        return handle_request(self, request)

    async def local_async_request(self, request):
        check_target(request.url)
        return await handle_async_request(self, request)

    def local_adapter_send(self, request, *args, **kwargs):
        check_target(request.url)
        return adapter_send(self, request, *args, **kwargs)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", local_request)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", local_async_request)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", local_adapter_send)


@pytest.fixture
def session_headers():
    """Issue real signed test sessions for route tests without a header bypass."""
    from app.core.auth import AUTH_COOKIE_NAME, create_session_cookie

    def create(user_label: str) -> dict[str, str]:
        from app.core.auth import MOCK_USERS

        user = MOCK_USERS[user_label]
        token = create_session_cookie(user)
        return {
            "Cookie": f"{AUTH_COOKIE_NAME}={token}",
            "Origin": "http://127.0.0.1:18093",
        }

    return create


@pytest.fixture
def authenticated_scope():
    """Supply verified identity only to tests that call handlers directly."""
    from app.core import auth

    @contextmanager
    def enter(username: str):
        signed = auth.create_session_cookie(auth.MOCK_USERS[username])
        identity = auth.verify_session_cookie(signed)
        assert identity is not None
        token = auth._authenticated_user_scope.set(identity["user_id"])
        try:
            yield identity["user_id"]
        finally:
            auth._authenticated_user_scope.reset(token)

    return enter
