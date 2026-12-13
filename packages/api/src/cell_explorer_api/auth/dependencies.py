"""FastAPI auth dependencies."""

import logging

import jwt
from fastapi import HTTPException, Request
import structlog

from cell_explorer_api import request_context
from cell_explorer_api.auth.oidc import OidcClient
from cell_explorer_api.auth.models import User
# A module import: services.users imports auth.models, so names would be circular.
from cell_explorer_api.services import users

logger = logging.getLogger(__name__)
log = structlog.get_logger(__name__)


async def require_auth(request: Request) -> User:
    """Validate the session cookie and return the resolved User.

    Raises 401 if not authenticated, 403 ``account_disabled`` if an admin disabled the account.
    """
    try:
        token_user = await _decode_or_refresh(request)
    except HTTPException as exc:
        if exc.status_code == 401:
            request_context.note_denial("not signed in")
        raise
    try:
        user = await users.resolve_person(request.app.state.db_engine, request.app.state.settings, token_user)
    except users.AccountDisabled:
        request_context.note_denial("account disabled")
        raise HTTPException(status_code=403, detail="account_disabled")
    request_context.note_user(str(user.id) if user.id else None)
    return user


async def _decode_or_refresh(request: Request) -> User:
    """The token's user from the access cookie, refreshing it if needed."""
    access_token = request.cookies.get("cce_access")
    refresh_token = request.cookies.get("cce_refresh")

    # No credentials at all — short-circuit before hitting OIDC config.
    if not access_token and not refresh_token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    if not request.app.state.settings.auth_enabled:
        raise HTTPException(status_code=501, detail="Authentication is not configured")

    oidc: OidcClient = request.app.state.oidc

    # Happy path: try to decode the access token if we have one.
    if access_token:
        try:
            return oidc.decode_token(access_token)
        except Exception as e:
            logger.warning("Access token decode failed: %s", e)

    # Access token missing or invalid — fall back to refresh.
    if not refresh_token:
        # Access cookie was present but invalid, and no refresh cookie — user must log in.
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        logger.info("Attempting token refresh")
        tokens = await oidc.refresh_token(refresh_token)
        user = oidc.decode_token(tokens["access_token"])
        request.state.new_access_token = tokens["access_token"]
        request.state.new_refresh_token = tokens.get("refresh_token", refresh_token)
        return user
    except Exception as refresh_err:
        user_id = await _expired_token_user_id(request, access_token)
        log.warning(
            f"Token refresh failed: {refresh_err}",
            **({"user_id": user_id, "unverified": True} if user_id else {}),
        )
        raise HTTPException(status_code=401, detail="Session expired")


async def _expired_token_user_id(request: Request, access_token: str | None) -> str | None:
    """The stored user the (expired) access token was issued to, for the log line.

    Reads the subject without verifying the token: it only picks a row to name
    in a log line and grants nothing. Never raises.
    """
    if not access_token:
        return None
    try:
        sub = jwt.decode(access_token, options={"verify_signature": False, "verify_exp": False}).get("sub")
        if not sub:
            return None
        user_id = await users.find_user_id(
            request.app.state.db_engine, request.app.state.settings, sub
        )
        return str(user_id) if user_id else None
    except Exception:  # noqa: BLE001 — logging aid only
        return None
