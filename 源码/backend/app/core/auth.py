"""Short-lived signed sessions for the explicitly enabled test login.

Production authentication must be provided by the platform identity service.
The mock login is deliberately limited to local and test runtime modes.
"""

from __future__ import annotations

import base64
import contextvars
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from collections import deque
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import urlsplit

from starlette.responses import JSONResponse

from app.core.config import get_allowed_origins
from app.repositories.auth_session import AuthSessionStorageError, get_session_revocations

AUTH_COOKIE_NAME = "content_assessment_session"
AUTH_SESSION_TTL_SECONDS = 8 * 60 * 60
AUTH_SESSION_ISSUER = "content-assessment"
AUTH_SESSION_SECRET = os.getenv("CONTENT_ASSESSMENT_SESSION_SECRET", "")
AUTH_COOKIE_SECURE = os.getenv("CONTENT_ASSESSMENT_AUTH_COOKIE_SECURE", "true").strip().lower() == "true"
MOCK_AUTH_ENABLED = os.getenv("CONTENT_ASSESSMENT_MOCK_AUTH_ENABLED", "false").strip().lower() == "true"
MOCK_AUTH_ALLOWED = os.getenv("CONTENT_ASSESSMENT_MOCK_AUTH_ALLOWED", "false").strip().lower() == "true"
DEMO_LOGIN_ENABLED = os.getenv("CONTENT_ASSESSMENT_DEMO_LOGIN_ENABLED", "false").strip().lower() == "true"
DEMO_USERNAME = os.getenv("CONTENT_ASSESSMENT_DEMO_USERNAME", "").strip()
RUNTIME_ENV = os.getenv("ENV", os.getenv("APP_ENV", "")).strip().lower()

_authenticated_user_scope: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "content_assessment_authenticated_user_scope", default=None
)

_USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.@-]{1,128}$")
_LOGIN_FAILURE_WINDOW_SECONDS = 5 * 60
_LOGIN_FAILURE_LIMIT = 10
_MAX_LOGIN_FAILURE_KEYS = 10_000
_login_failure_lock = threading.Lock()
_login_failures: dict[str, deque[float]] = {}


def _parse_mock_users(raw: str) -> dict[str, dict[str, str]]:
    users: dict[str, dict[str, str]] = {}
    for entry in raw.split(","):
        username, separator, password = entry.strip().partition(":")
        if not separator or not _USERNAME_PATTERN.fullmatch(username) or not password or username in users:
            continue
        users[username] = {
            "username": username,
            "user_id": f"mock_{username}",
            "password": password,
        }
    return users


MOCK_USERS = _parse_mock_users(os.getenv("CONTENT_ASSESSMENT_MOCK_USERS", ""))


def validate_auth_configuration() -> None:
    """Fail closed on unsafe or ambiguous mock-login configuration."""
    if DEMO_LOGIN_ENABLED and (not MOCK_AUTH_ENABLED or not MOCK_AUTH_ALLOWED or RUNTIME_ENV not in {"test", "testing"}):
        raise RuntimeError("Demo login requires explicitly enabled mock authentication and ENV=test")
    if not MOCK_AUTH_ENABLED:
        return
    if not MOCK_AUTH_ALLOWED:
        raise RuntimeError("Mock authentication requires explicit CONTENT_ASSESSMENT_MOCK_AUTH_ALLOWED=true in local/test only")
    if RUNTIME_ENV not in {"local", "development", "dev", "test", "testing"}:
        raise RuntimeError("Mock authentication is allowed only when ENV is local, development, or test")
    if len(AUTH_SESSION_SECRET.encode("utf-8")) < 32:
        raise RuntimeError("CONTENT_ASSESSMENT_SESSION_SECRET must contain at least 32 bytes when mock auth is enabled")
    if not MOCK_USERS:
        raise RuntimeError("CONTENT_ASSESSMENT_MOCK_USERS must define at least one test account when mock auth is enabled")
    if any(len(user["password"]) < 12 for user in MOCK_USERS.values()):
        raise RuntimeError("Mock login passwords must contain at least 12 characters")
    if DEMO_LOGIN_ENABLED and DEMO_USERNAME not in MOCK_USERS:
        raise RuntimeError("CONTENT_ASSESSMENT_DEMO_USERNAME must name a configured dedicated test account")


def get_demo_user() -> dict[str, str] | None:
    """The explicitly published, shared test account; never a personal account fallback."""
    if not DEMO_LOGIN_ENABLED:
        return None
    validate_auth_configuration()
    return MOCK_USERS[DEMO_USERNAME]


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _credential_version(username: str, password: str) -> str:
    message = f"credential-version:{username}:{password}".encode("utf-8")
    return hmac.new(AUTH_SESSION_SECRET.encode("utf-8"), message, hashlib.sha256).hexdigest()


def create_session_cookie(user: dict[str, str], *, now: int | None = None) -> str:
    validate_auth_configuration()
    configured_user = MOCK_USERS.get(user.get("username", ""))
    if configured_user is None or configured_user["user_id"] != user.get("user_id"):
        raise ValueError("Session user is not configured")
    issued_at = int(time.time()) if now is None else int(now)
    payload = {
        "iss": AUTH_SESSION_ISSUER,
        "ver": 1,
        "sub": configured_user["user_id"],
        "username": configured_user["username"],
        "cv": _credential_version(configured_user["username"], configured_user["password"]),
        "iat": issued_at,
        "exp": issued_at + AUTH_SESSION_TTL_SECONDS,
        "jti": secrets.token_urlsafe(16),
    }
    encoded = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = hmac.new(AUTH_SESSION_SECRET.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_b64url_encode(signature)}"


def verify_session_cookie(value: str | None, *, now: int | None = None) -> dict[str, str] | None:
    if (
        not MOCK_AUTH_ENABLED
        or not MOCK_AUTH_ALLOWED
        or RUNTIME_ENV not in {"local", "development", "dev", "test", "testing"}
        or not value
        or not AUTH_SESSION_SECRET
        or len(value) > 4096
    ):
        return None
    try:
        encoded, supplied_signature = value.split(".", 1)
        expected_signature = _b64url_encode(
            hmac.new(AUTH_SESSION_SECRET.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(supplied_signature, expected_signature):
            return None

        payload: Any = json.loads(_b64url_decode(encoded))
        if not isinstance(payload, dict):
            return None
        issued_at = payload.get("iat")
        expires_at = payload.get("exp")
        current_time = int(time.time()) if now is None else int(now)
        if (
            payload.get("iss") != AUTH_SESSION_ISSUER
            or payload.get("ver") != 1
            or isinstance(issued_at, bool)
            or not isinstance(issued_at, int)
            or isinstance(expires_at, bool)
            or not isinstance(expires_at, int)
            or issued_at > current_time + 60
            or expires_at <= current_time
            or expires_at != issued_at + AUTH_SESSION_TTL_SECONDS
            or current_time - issued_at >= AUTH_SESSION_TTL_SECONDS
            or not isinstance(payload.get("jti"), str)
            or not payload["jti"]
        ):
            return None

        username = payload.get("username")
        user_id = payload.get("sub")
        user = MOCK_USERS.get(username) if isinstance(username, str) else None
        if (
            user is None
            or user_id != user["user_id"]
            or not isinstance(payload.get("cv"), str)
            or not hmac.compare_digest(payload["cv"], _credential_version(user["username"], user["password"]))
        ):
            return None
        return {"user_id": user["user_id"], "username": user["username"]}
    except (ValueError, TypeError, UnicodeError, OverflowError):
        return None


async def authenticate_session(value: str | None) -> dict[str, str] | None:
    user = verify_session_cookie(value)
    if user is None or value is None:
        return None
    token_hash = hashlib.sha256(value.encode("utf-8")).hexdigest()
    if await get_session_revocations().is_revoked(token_hash):
        return None
    return user


async def revoke_session(value: str | None) -> None:
    if not value or verify_session_cookie(value) is None:
        return
    token_hash = hashlib.sha256(value.encode("utf-8")).hexdigest()
    await get_session_revocations().revoke(token_hash, AUTH_SESSION_TTL_SECONDS)


def record_login_failure(client_host: str, username: str, *, now: float | None = None) -> int:
    """Record a failed attempt and return the number of attempts in the window."""
    current_time = time.monotonic() if now is None else now
    key = f"{client_host[:128]}:{username[:128].lower()}"
    with _login_failure_lock:
        attempts = _login_failures.setdefault(key, deque(maxlen=_LOGIN_FAILURE_LIMIT + 1))
        while attempts and current_time - attempts[0] >= _LOGIN_FAILURE_WINDOW_SECONDS:
            attempts.popleft()
        attempts.append(current_time)
        if len(_login_failures) > _MAX_LOGIN_FAILURE_KEYS:
            expired = [
                item_key for item_key, values in _login_failures.items()
                if not values or current_time - values[-1] >= _LOGIN_FAILURE_WINDOW_SECONDS
            ]
            for item_key in expired:
                _login_failures.pop(item_key, None)
            if len(_login_failures) > _MAX_LOGIN_FAILURE_KEYS:
                _login_failures.pop(next(iter(_login_failures)))
        return len(attempts)


def clear_login_failures(client_host: str, username: str) -> None:
    key = f"{client_host[:128]}:{username[:128].lower()}"
    with _login_failure_lock:
        _login_failures.pop(key, None)


def get_authenticated_user_scope() -> str | None:
    return _authenticated_user_scope.get()


def _cookie_from_headers(headers: list[tuple[bytes, bytes]]) -> str | None:
    raw = next((value.decode("latin-1") for key, value in headers if key.lower() == b"cookie"), "")
    if not raw:
        return None
    cookie = SimpleCookie()
    try:
        cookie.load(raw)
    except Exception:
        return None
    morsel = cookie.get(AUTH_COOKIE_NAME)
    return morsel.value if morsel else None


def _canonical_origin(value: str) -> str | None:
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            return None
        host = parsed.hostname
        if not host:
            return None
        port = parsed.port
        default_port = 80 if parsed.scheme == "http" else 443
        authority = host.lower() if port in {None, default_port} else f"{host.lower()}:{port}"
        return f"{parsed.scheme.lower()}://{authority}"
    except ValueError:
        return None


def _allowed_origin(value: str | None) -> bool:
    origin = _canonical_origin(value or "")
    if not origin:
        return False
    allowed = {_canonical_origin(candidate) for candidate in get_allowed_origins()}
    return origin in allowed


class AuthMiddleware:
    """Require a verified session and same-origin CSRF protection for private APIs."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "GET").upper()
        is_login_or_session_path = path in {
            "/v1/auth/mock/login",
            "/v1/auth/mock/demo-login",
            "/v1/auth/mock/status",
            "/v1/auth/mock/logout",
        }
        is_protected_path = _is_protected_api_path(path)
        if method not in {"GET", "HEAD", "OPTIONS"} and (is_protected_path or is_login_or_session_path):
            origin = next(
                (value.decode("latin-1") for key, value in scope.get("headers", []) if key.lower() == b"origin"),
                None,
            )
            if not _allowed_origin(origin):
                response = JSONResponse(status_code=403, content={"detail": "请求来源未通过校验"})
                await response(scope, receive, send)
                return

        if not is_protected_path or _is_public_api_path(path):
            await self.app(scope, receive, send)
            return

        try:
            user = await authenticate_session(_cookie_from_headers(scope.get("headers", [])))
        except AuthSessionStorageError:
            response = JSONResponse(status_code=503, content={"detail": "登录状态暂时不可用，请稍后重试"})
            await response(scope, receive, send)
            return
        if user is None:
            response = JSONResponse(status_code=401, content={"detail": "请先登录平台账号"})
            await response(scope, receive, send)
            return

        token = _authenticated_user_scope.set(user["user_id"])

        async def send_private_response(message):
            if message["type"] == "http.response.start":
                # User data and file bodies must not survive an account switch
                # in a browser or shared proxy cache.
                headers = [(key, value) for key, value in message.get("headers", [])
                           if key.lower() not in {b"cache-control", b"pragma"}]
                headers.extend([(b"cache-control", b"no-store"), (b"pragma", b"no-cache")])
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_private_response)
        finally:
            _authenticated_user_scope.reset(token)


def _is_protected_api_path(path: str) -> bool:
    return path.startswith("/v1/") or path in {
        "/api/platform/feedback/submit",
        "/api/service/nstl/web/user-feedback/submit",
    }


def _is_public_api_path(path: str) -> bool:
    return (
        path == "/v1/public-cases"
        or path.startswith("/v1/public-cases/")
        or path in {
            "/v1/auth/mock/login",
            "/v1/auth/mock/demo-login",
            "/v1/auth/mock/status",
            "/v1/auth/mock/logout",
        }
    )
