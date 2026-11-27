"""Test-only account login and signed HttpOnly session endpoints."""

from __future__ import annotations

import hmac

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.responses import JSONResponse

from app.core import auth as auth_service

router = APIRouter()


class MockLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


@router.post("/v1/auth/mock/login")
async def mock_login(credentials: MockLoginRequest, request: Request) -> Response:
    if not auth_service.MOCK_AUTH_ENABLED:
        raise HTTPException(status_code=403, detail="当前环境未启用模拟登录")
    auth_service.validate_auth_configuration()
    user = auth_service.MOCK_USERS.get(credentials.username)
    supplied_password = credentials.password.encode("utf-8")
    expected_password = user["password"].encode("utf-8") if user else b"invalid-account-password"
    client_host = request.client.host if request.client else "unknown"
    failures = auth_service.record_login_failure(client_host, credentials.username)
    if failures > auth_service._LOGIN_FAILURE_LIMIT:
        raise HTTPException(status_code=429, detail="登录尝试过于频繁，请稍后重试", headers={"Retry-After": "300"})
    if user is None or not hmac.compare_digest(supplied_password, expected_password):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    auth_service.clear_login_failures(client_host, credentials.username)

    return await _session_response(user, request)


@router.post("/v1/auth/mock/demo-login")
async def demo_login(request: Request) -> Response:
    user = auth_service.get_demo_user()
    if user is None:
        raise HTTPException(status_code=403, detail="当前环境未开放测试体验登录")
    return await _session_response(user, request)


async def _session_response(user: dict[str, str], request: Request) -> Response:

    response = JSONResponse({
        "success": True,
        "user_id": user["user_id"],
        "username": user["username"],
    })
    # Replacing an existing login must invalidate that browser's previous token.
    try:
        await auth_service.revoke_session(request.cookies.get(auth_service.AUTH_COOKIE_NAME))
    except auth_service.AuthSessionStorageError as exc:
        raise HTTPException(status_code=503, detail="登录状态暂时不可用，请稍后重试") from exc
    response.set_cookie(
        key=auth_service.AUTH_COOKIE_NAME,
        value=auth_service.create_session_cookie(user),
        max_age=auth_service.AUTH_SESSION_TTL_SECONDS,
        httponly=True,
        secure=auth_service.AUTH_COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/v1/auth/mock/status")
async def mock_auth_status(request: Request) -> Response:
    try:
        session = await auth_service.authenticate_session(request.cookies.get(auth_service.AUTH_COOKIE_NAME))
    except auth_service.AuthSessionStorageError as exc:
        raise HTTPException(status_code=503, detail="登录状态暂时不可用，请稍后重试") from exc
    if session is None:
        payload: dict[str, object] = {"authenticated": False, "user": None}
    else:
        payload = {
            "authenticated": True,
            "user": {"userId": session["user_id"], "username": session["username"]},
        }
    demo_user = auth_service.get_demo_user()
    if demo_user is not None:
        # This dedicated shared test account is intentionally public when enabled.
        payload["demo_login"] = {"username": demo_user["username"], "password": demo_user["password"]}
    response = JSONResponse(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/v1/auth/mock/logout")
async def mock_logout(request: Request) -> Response:
    try:
        await auth_service.revoke_session(request.cookies.get(auth_service.AUTH_COOKIE_NAME))
    except auth_service.AuthSessionStorageError as exc:
        raise HTTPException(status_code=503, detail="退出暂时未完成，请稍后重试") from exc
    response = JSONResponse({"success": True})
    response.delete_cookie(
        key=auth_service.AUTH_COOKIE_NAME,
        path="/",
        secure=auth_service.AUTH_COOKIE_SECURE,
        httponly=True,
        samesite="strict",
    )
    response.headers["Cache-Control"] = "no-store"
    return response
