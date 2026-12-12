"""Authentication endpoints."""

import logging
import re
import secrets
import time
from urllib.parse import quote, unquote

import jwt as _jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api import request_context
from cell_explorer_api.auth.anonymous import ANON_COOKIE, anon_id_from_cookie
from cell_explorer_api.auth.dependencies import require_auth
from cell_explorer_api.db import get_db
from cell_explorer_api.services import users
from cell_explorer_api.services.threads import claim_anonymous
from cell_explorer_api.auth.oidc import OidcClient
from cell_explorer_api.auth.models import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

_LOCALHOST_REDIRECT_RE = re.compile(r"^http://(localhost|127\.0\.0\.1):\d{1,5}(/.*)?$")
# The one API path login may return to: the MCP consent page (request ids are token_urlsafe).
_CONSENT_NEXT_RE = re.compile(r"/api/oauth/consent\?request=[A-Za-z0-9_-]+")
_CLI_STATE_EXP_SECONDS = 600  # 10 minutes
_LOGIN_FLOW_COOKIE_MAX_AGE = 600
# Set by logout so the next login asks which account to use. Long enough to
# outlive a sign-out that is followed by a sign-in days later.
_SIGNED_OUT_COOKIE = "cce_signed_out"
_SIGNED_OUT_COOKIE_MAX_AGE = 30 * 86400

_CLI_SUCCESS_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Logged in</title>
<style>body{{font-family:system-ui,sans-serif;text-align:center;padding:4em;color:#333}}</style>
</head><body>
<h2>Successfully logged in</h2>
<p>You can close this tab and return to your terminal.</p>
<script>
  fetch({redirect_uri!r}, {{
    method: "POST",
    headers: {{"Content-Type": "application/json"}},
    body: JSON.stringify({tokens_json})
  }}).then(() => {{
    document.body.innerHTML += "<p style='color:#080'>Terminal ready.</p>";
  }}).catch(() => {{
    document.body.innerHTML += "<p style='color:#c00'>Could not reach the CLI. Is it still running?</p>";
  }});
</script>
</body></html>"""


def _callback_uri(request: Request) -> str:
    """Build the OAuth callback URI, respecting proxy headers."""
    url = request.url_for("callback")
    forwarded_host = request.headers.get("x-forwarded-host")
    forwarded_proto = request.headers.get("x-forwarded-proto")
    if forwarded_host or forwarded_proto:
        host_parts = forwarded_host.split(":") if forwarded_host else []
        hostname = host_parts[0] if host_parts else url.hostname
        port = int(host_parts[1]) if len(host_parts) > 1 else None
        url = url.replace(
            hostname=hostname,
            port=port,
            scheme=forwarded_proto if forwarded_proto else url.scheme,
        )
    return str(url)


def _safe_next_path(next_path: str | None) -> str:
    """Return ``next_path`` if it is a page on this site, else ``/``.

    Only a path is accepted, never a URL: anything that a browser could resolve to another
    origin (``//host``, ``/\\host``, a scheme) falls back to the index page, so the parameter
    cannot be used as an open redirect. API paths fall back too, since they are not pages,
    except the MCP sign-in consent page for a pending request.
    """
    if _CONSENT_NEXT_RE.fullmatch(next_path or ""):
        return next_path
    if (
        not next_path
        or not next_path.startswith("/")
        or next_path.startswith("//")
        or "\\" in next_path
        or any(ord(c) < 0x20 or ord(c) == 0x7F for c in next_path)
        or next_path == "/api"
        or next_path.startswith(("/api/", "/api?"))
    ):
        return "/"
    return next_path


def _cookie_defaults(request: Request) -> dict:
    """Cookie settings — secure when the request arrived over HTTPS."""
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return {
        "httponly": True,
        "secure": proto == "https",
        "samesite": "lax",
        "path": "/api",
    }


def _require_auth_enabled(request: Request) -> None:
    """Raise 501 if auth is not configured."""
    if not request.app.state.settings.auth_enabled:
        raise HTTPException(status_code=501, detail="Authentication is not configured")


def _require_cli_state_secret(request: Request) -> str:
    secret = request.app.state.settings.cli_state_secret
    if not secret:
        raise HTTPException(
            status_code=501,
            detail="CLI_STATE_SECRET is not configured; CLI login is disabled",
        )
    return secret


def _sign_cli_state(secret: str, redirect_uri: str) -> str:
    now = int(time.time())
    return _jwt.encode(
        {
            "cli_flow": True,
            "redirect_uri": redirect_uri,
            "nonce": secrets.token_urlsafe(16),
            "iat": now,
            "exp": now + _CLI_STATE_EXP_SECONDS,
        },
        secret,
        algorithm="HS256",
    )


def _decode_cli_state(state: str, secret: str) -> dict | None:
    """Return decoded state dict if this is a valid CLI-flow state; else None.

    Raises HTTPException(400) if the state decodes but is expired.
    """
    try:
        decoded = _jwt.decode(state, secret, algorithms=["HS256"])
    except _jwt.ExpiredSignatureError:
        raise HTTPException(status_code=400, detail="CLI login state expired")
    except _jwt.InvalidTokenError:
        return None
    if decoded.get("cli_flow") is not True:
        return None
    return decoded


def _set_token_cookies(request: Request, response: Response, access_token: str, refresh_token: str) -> None:
    """Set access and refresh token cookies on a response."""
    defaults = _cookie_defaults(request)
    settings = request.app.state.settings
    response.set_cookie("cce_access", access_token, max_age=settings.access_cookie_max_age, **defaults)
    response.set_cookie("cce_refresh", refresh_token, max_age=settings.refresh_cookie_max_age, **defaults)


def _clear_token_cookies(response: Response) -> None:
    """Clear access and refresh token cookies."""
    response.delete_cookie("cce_access", path="/api")
    response.delete_cookie("cce_refresh", path="/api")


@router.get("/login")
async def login(request: Request, next_path: str | None = Query(None, alias="next")):
    """Redirect to Keycloak login page.

    ``next`` is the page to return to after login (a path on this site, e.g.
    ``/view?dataset=spectrum``). It is kept in a cookie for the round trip.
    After a sign-out the provider is asked to show its account chooser, so the
    user can pick a different account instead of being signed straight back in.
    """
    _require_auth_enabled(request)
    oidc: OidcClient = request.app.state.oidc
    state = secrets.token_urlsafe(32)
    redirect_uri = _callback_uri(request)
    prompt = "select_account" if request.cookies.get(_SIGNED_OUT_COOKIE) else None
    auth_url = oidc.authorization_url(redirect_uri=redirect_uri, state=state, prompt=prompt)
    response = RedirectResponse(url=auth_url, status_code=307)
    defaults = _cookie_defaults(request)
    flow_cookie = {
        "max_age": _LOGIN_FLOW_COOKIE_MAX_AGE,
        "httponly": True,
        "secure": defaults["secure"],
        "samesite": "lax",
        "path": "/api/auth",
    }
    response.set_cookie("cce_state", state, **flow_cookie)
    response.set_cookie("cce_next", quote(_safe_next_path(next_path), safe=""), **flow_cookie)
    return response


@router.get("/cli-login")
async def cli_login(request: Request, redirect_uri: str):
    """Browser OAuth flow for the CLI.

    The CLI passes its localhost callback URL. We validate it, sign it into a
    state JWT, and redirect to Keycloak. The existing /callback endpoint will
    detect the CLI flow on the way back.
    """
    _require_auth_enabled(request)
    secret = _require_cli_state_secret(request)

    if not _LOCALHOST_REDIRECT_RE.match(redirect_uri):
        raise HTTPException(
            status_code=400,
            detail="redirect_uri must be a localhost HTTP URL "
                   "(http://localhost:<port>/... or http://127.0.0.1:<port>/...)",
        )

    signed_state = _sign_cli_state(secret, redirect_uri)
    oidc: OidcClient = request.app.state.oidc
    api_callback_uri = _callback_uri(request)
    auth_url = oidc.authorization_url(redirect_uri=api_callback_uri, state=signed_state)
    return RedirectResponse(url=auth_url, status_code=307)


@router.get("/callback")
async def callback(request: Request, code: str, state: str, db: AsyncSession = Depends(get_db)):
    """Handle Keycloak callback — exchange code for tokens."""
    _require_auth_enabled(request)
    oidc: OidcClient = request.app.state.oidc

    # Try CLI flow first (state is a signed JWT).
    settings = request.app.state.settings
    if settings.cli_state_secret:
        cli_state = _decode_cli_state(state, settings.cli_state_secret)
        if cli_state is not None:
            redirect_uri = cli_state["redirect_uri"]
            tokens = await oidc.exchange_code(code, _callback_uri(request))
            import json as _json
            tokens_payload = {
                "access_token": tokens["access_token"],
                "refresh_token": tokens["refresh_token"],
                "expires_in": tokens.get("expires_in", 300),
            }
            html = _CLI_SUCCESS_HTML.format(
                redirect_uri=redirect_uri,
                tokens_json=_json.dumps(tokens_payload),
            )
            return Response(content=html, media_type="text/html", status_code=200)

    # Browser flow (existing path, unchanged semantics).
    expected_state = request.cookies.get("cce_state")
    if not expected_state or state != expected_state:
        return Response(status_code=400, content="Invalid state parameter")
    redirect_uri = _callback_uri(request)
    tokens = await oidc.exchange_code(code, redirect_uri)
    next_path = _safe_next_path(unquote(request.cookies.get("cce_next", "")))
    response = RedirectResponse(url=next_path, status_code=302)
    _set_token_cookies(request, response, tokens["access_token"], tokens["refresh_token"])
    # Chatted signed out on this browser? Keep those conversations: move
    # them into the account. Best effort — never block the sign-in.
    anon_id = anon_id_from_cookie(request)
    if anon_id:
        try:
            user = oidc.decode_token(tokens["access_token"])
            await claim_anonymous(db, anon_id=anon_id, user_sub=user.sub)
        except Exception:
            logger.warning("Could not move anonymous conversations on sign-in", exc_info=True)
        response.delete_cookie(ANON_COOKIE, path="/api")
    response.delete_cookie("cce_state", path="/api/auth")
    response.delete_cookie("cce_next", path="/api/auth")
    response.delete_cookie(_SIGNED_OUT_COOKIE, path="/api/auth")
    return response


@router.get("/me", response_model=User)
async def me(user: User = Depends(require_auth)):
    """Return the current user's identity."""
    return user.model_dump()


@router.post("/logout")
async def logout(request: Request):
    """Sign out: end the provider session, clear auth cookies, mark the browser.

    Ending the provider's SSO session is best effort — if it fails the user is
    still signed out here. The marker makes the next login ask for an account.
    """
    _require_auth_enabled(request)
    refresh_token = request.cookies.get("cce_refresh")
    if refresh_token:
        oidc: OidcClient = request.app.state.oidc
        try:
            await oidc.end_session(refresh_token)
        except Exception:
            logger.warning("Could not end the provider session on logout", exc_info=True)
    response = Response(status_code=200)
    _clear_token_cookies(response)
    response.set_cookie(
        _SIGNED_OUT_COOKIE,
        "1",
        max_age=_SIGNED_OUT_COOKIE_MAX_AGE,
        httponly=True,
        secure=_cookie_defaults(request)["secure"],
        samesite="lax",
        path="/api/auth",
    )
    return response


@router.post("/refresh")
async def refresh(request: Request):
    """Rotate session cookies using the refresh cookie.

    Idempotent endpoint used by the frontend's proactive-refresh timer to
    keep the access cookie fresh before its TTL expires. Avoids the
    rotation race that happens when multiple parallel requests all try to
    refresh after expiry. Returns 401 if no refresh cookie or if Keycloak
    rejects the refresh.
    """
    _require_auth_enabled(request)
    refresh_token = request.cookies.get("cce_refresh")
    if not refresh_token:
        request_context.note_denial("not signed in")
        raise HTTPException(status_code=401, detail="No refresh cookie")
    oidc: OidcClient = request.app.state.oidc
    try:
        tokens = await oidc.refresh_token(refresh_token)
    except Exception:
        request_context.note_denial("not signed in")
        raise HTTPException(status_code=401, detail="Refresh failed")
    response = Response(status_code=204)
    _set_token_cookies(
        request,
        response,
        tokens["access_token"],
        tokens.get("refresh_token", refresh_token),
    )
    return response


@router.post("/token-exchange", response_model=User)
async def token_exchange(request: Request):
    """Exchange an external access token for session cookies."""
    _require_auth_enabled(request)
    oidc: OidcClient = request.app.state.oidc
    body = await request.json()
    access_token = body.get("accessToken")
    if not access_token:
        return Response(status_code=400, content="accessToken required")
    try:
        token_user = oidc.decode_token(access_token)
    except Exception:
        request_context.note_denial("not signed in")
        return Response(status_code=401, content="Invalid token")
    settings = request.app.state.settings
    try:
        user = await users.resolve_person(request.app.state.db_engine, settings, token_user)
    except users.AccountDisabled:
        request_context.note_denial("account disabled")
        raise HTTPException(status_code=403, detail="account_disabled")
    request_context.note_user(str(user.id) if user.id else None)
    response = Response(status_code=200)
    defaults = _cookie_defaults(request)
    response.set_cookie("cce_access", access_token, max_age=settings.access_cookie_max_age, **defaults)
    response.body = user.model_dump_json().encode()
    response.media_type = "application/json"
    return response
