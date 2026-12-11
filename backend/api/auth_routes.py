"""
api/auth_routes.py — Google + Microsoft OAuth2 login/callback/me/logout endpoints.

Flow:
  GET /api/auth/providers       → {"google": bool, "microsoft": bool, "password": bool}
  GET /api/auth/login           → redirect to Google OAuth consent page
  GET /api/auth/microsoft/login → redirect to Microsoft (Entra ID) sign-in page
  GET /api/auth/callback        → exchange code (Google or Microsoft, chosen by
                                  the "state" prefix), set session cookie, redirect to /
  GET /api/auth/me       → return {email} or 401
  GET /api/auth/logout   → clear cookie + session, redirect to /
"""
from __future__ import annotations

import logging
import os
import secrets

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from auth import (
    SESSION_COOKIE,
    create_session,
    delete_session,
    get_current_user,
    get_google_creds,
    is_allowed,
    verify_session,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth")

_AUTH_URL  = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_INFO_URL  = "https://www.googleapis.com/oauth2/v3/userinfo"

# ── Microsoft (Entra ID / Azure AD) ───────────────────────────────
#   MICROSOFT_CLIENT_ID      — Application (client) ID
#   MICROSOFT_CLIENT_SECRET  — client secret *Value*
#   MICROSOFT_TENANT_ID      — tenant ID/domain for single-tenant apps, or
#                              "organizations" / "consumers"; default "common"
# Microsoft uses the same callback URL as Google (/api/auth/callback), so only
# one redirect URI has to be registered. The OAuth "state" starts with "ms."
# so the callback knows which provider to exchange the code with.
# Only OpenID scopes (no Microsoft Graph User.Read): name and email come from
# the ID token, so an app registration approved for basic sign-in needs no
# extra admin consent.
_MS_SCOPE    = "openid email profile"
_MS_STATE_PREFIX = "ms."


def _ms_config() -> dict | None:
    client_id     = os.getenv("MICROSOFT_CLIENT_ID", "").strip()
    client_secret = os.getenv("MICROSOFT_CLIENT_SECRET", "").strip()
    if not (client_id and client_secret):
        return None
    tenant = os.getenv("MICROSOFT_TENANT_ID", "").strip() or "common"
    base = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0"
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "auth_url": f"{base}/authorize",
        "token_url": f"{base}/token",
    }


def _redirect_uri(request: Request) -> str:
    override = os.getenv("REDIRECT_URI", "")
    if override:
        return override.rstrip("/")
    # Use forwarded headers so Railway's HTTPS proxy is detected correctly
    # (request.base_url gives http:// because internal traffic is plain HTTP)
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host  = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}/api/auth/callback"


# ── Which login methods are shown/allowed ─────────────────────────
# Default: Microsoft only. Google and email/password appear only when turned on.
# 1. Google Sheet "Weather Settings" tab (USERS_SHEET_ID): rows "google",
#    "microsoft", "password" with ON/OFF. Changes apply within ~1 minute.
# 2. Otherwise LOGIN_METHODS env var: comma-separated, e.g. "microsoft,google".
# 3. Otherwise Microsoft only.
# If that leaves no usable method (e.g. Microsoft is off or not configured),
# every configured method is turned back on so nobody is locked out.
_ALL_METHODS = ("google", "microsoft", "password")
_DEFAULT_METHODS = {"microsoft"}


def _configured(m: str) -> bool:
    if m == "google":
        return bool(get_google_creds())
    if m == "microsoft":
        return bool(_ms_config())
    return True


def _methods() -> set[str]:
    raw = os.getenv("LOGIN_METHODS", "").strip().lower()
    env = {m.strip() for m in raw.split(",") if m.strip()} if raw else set(_DEFAULT_METHODS)
    try:
        from utils.guest_config import setting_flag
    except Exception:
        setting_flag = lambda _name: None  # noqa: E731
    enabled = set()
    for m in _ALL_METHODS:
        flag = setting_flag(m)
        if flag is True or (flag is None and m in env):
            enabled.add(m)
    usable = {m for m in enabled if _configured(m)}
    return usable or {m for m in _ALL_METHODS if _configured(m)}


def _require(method: str) -> None:
    if method not in _methods():
        raise HTTPException(status_code=403, detail=f"{method.title()} login is disabled")


def _log_login(email: str, name: str, method: str) -> None:
    try:
        from utils.logger import log_event
        log_event(email, "login", f"{name} ({method})" if name else method)
        try:
            from utils.users_sheet import touch
            touch(email, name or "")
        except Exception:
            pass
    except Exception:
        pass


@router.get("/providers")
def providers():
    m = _methods()
    return {
        "google":    "google" in m,
        "microsoft": "microsoft" in m,
        "password":  "password" in m,
    }


@router.get("/microsoft/login")
def microsoft_login(request: Request):
    _require("microsoft")
    ms = _ms_config()
    if not ms:
        raise HTTPException(status_code=503, detail="Microsoft login not configured")

    from authlib.integrations.requests_client import OAuth2Session
    oauth = OAuth2Session(
        client_id=ms["client_id"],
        redirect_uri=_redirect_uri(request),
        scope=_MS_SCOPE,
    )
    auth_url, _ = oauth.create_authorization_url(
        ms["auth_url"],
        state=_MS_STATE_PREFIX + secrets.token_urlsafe(16),
        response_mode="query",
        prompt="select_account",
    )
    return RedirectResponse(auth_url)


def _microsoft_userinfo(request: Request, code: str) -> tuple[str, str]:
    ms = _ms_config()
    if not ms:
        raise HTTPException(status_code=503, detail="Microsoft login not configured")

    from authlib.integrations.requests_client import OAuth2Session
    oauth = OAuth2Session(
        client_id=ms["client_id"],
        client_secret=ms["client_secret"],
        redirect_uri=_redirect_uri(request),
        scope=_MS_SCOPE,
    )
    try:
        token = oauth.fetch_token(ms["token_url"], code=code, grant_type="authorization_code")
        claims = _jwt_claims(token.get("id_token", ""))
    except Exception as e:
        log.warning("Microsoft OAuth callback failed: %s", e)
        raise HTTPException(status_code=400, detail=f"Authentication failed: {e}")
    email = (claims.get("email") or claims.get("preferred_username") or claims.get("upn") or "").lower()
    name  = claims.get("name") or email
    return email, name


def _jwt_claims(id_token: str) -> dict:
    """Decode an ID token's payload.

    The token was received directly from Microsoft's token endpoint over TLS in
    the authorization-code flow, which OpenID Connect Core (section 3.1.3.7)
    allows in place of signature validation.
    """
    import base64
    import json
    payload = id_token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


@router.get("/login")
def login(request: Request):
    _require("google")
    creds = get_google_creds()
    if not creds:
        raise HTTPException(status_code=503, detail="Google OAuth not configured")

    from authlib.integrations.requests_client import OAuth2Session
    oauth = OAuth2Session(
        client_id=creds["client_id"],
        redirect_uri=_redirect_uri(request),
        scope="openid email profile",
    )
    auth_url, _ = oauth.create_authorization_url(_AUTH_URL, access_type="offline")
    return RedirectResponse(auth_url)


def _google_userinfo(request: Request, code: str) -> tuple[str, str]:
    creds = get_google_creds()
    if not creds:
        raise HTTPException(status_code=503, detail="Google OAuth not configured")

    from authlib.integrations.requests_client import OAuth2Session
    oauth = OAuth2Session(
        client_id=creds["client_id"],
        client_secret=creds["client_secret"],
        redirect_uri=_redirect_uri(request),
    )
    try:
        oauth.fetch_token(_TOKEN_URL, code=code, grant_type="authorization_code")
        info  = oauth.get(_INFO_URL).json()
        email = info.get("email", "").lower()
        name  = info.get("name", email)
    except Exception as e:
        log.warning("OAuth callback failed: %s", e)
        raise HTTPException(status_code=400, detail=f"Authentication failed: {e}")
    return email, name


@router.get("/callback")
def callback(
    request: Request,
    code: str = "",
    error: str = "",
    error_description: str = "",
    state: str = "",
):
    if error:
        raise HTTPException(status_code=400, detail=f"OAuth error: {error_description or error}")
    if not code:
        raise HTTPException(status_code=400, detail="Missing code")

    if state.startswith(_MS_STATE_PREFIX):
        provider = "Microsoft"
        _require("microsoft")
        email, name = _microsoft_userinfo(request, code)
    else:
        provider = "Google"
        _require("google")
        email, name = _google_userinfo(request, code)

    if not email:
        raise HTTPException(status_code=400, detail=f"No email returned from {provider}")

    if not is_allowed(email):
        raise HTTPException(status_code=403, detail=f"Access denied for {email}")

    session_token = create_session(email)
    _log_login(email, name, provider)

    response = RedirectResponse("/", status_code=302)
    response.set_cookie(
        SESSION_COOKIE,
        session_token,
        httponly=True,
        samesite="lax",
        max_age=30 * 86400,
        path="/",
    )
    return response


@router.get("/me")
def me(request: Request):
    email = get_current_user(request)
    if not email:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    return {"email": email}


class _PasswordLoginBody(BaseModel):
    email: str
    password: str


@router.post("/password-login")
def password_login(body: _PasswordLoginBody):
    _require("password")
    from utils.guest_config import get_password_users
    users = get_password_users()
    email = body.email.strip().lower()
    stored = users.get(email)
    if not stored or stored != body.password:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    session_token = create_session(email)
    _log_login(email, "", "password")
    response = JSONResponse({"ok": True})
    response.set_cookie(SESSION_COOKIE, session_token, httponly=True, samesite="lax", max_age=30 * 86400, path="/")
    return response


@router.get("/logout")
def logout(request: Request):
    token = request.cookies.get(SESSION_COOKIE, "")
    delete_session(token)
    response = RedirectResponse("/", status_code=302)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response
