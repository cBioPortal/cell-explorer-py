"""Optional authentication dependency."""

import logging

from fastapi import Request

from cell_explorer_api import request_context
from cell_explorer_api.auth.models import User
# A module import: services.users imports auth.models, so names would be circular.
from cell_explorer_api.services import users

logger = logging.getLogger(__name__)


async def optional_auth(request: Request) -> User | None:
    """Return the resolved User if signed in, None if anonymous or disabled."""
    try:
        return await session_user(request)
    except users.AccountDisabled:
        request_context.note_denial("account disabled")
        return None


async def session_user(request: Request) -> User | None:
    """Like optional_auth, but raises AccountDisabled rather than passing a disabled user off as anonymous."""
    settings = request.app.state.settings

    if not settings.auth_enabled:
        return None

    access_token = request.cookies.get("cce_access")
    if not access_token:
        return None

    try:
        from cell_explorer_api.auth.oidc import OidcClient

        oidc: OidcClient = request.app.state.oidc
        token_user = oidc.decode_token(access_token)
    except Exception:
        logger.debug("Optional auth: token decode failed, treating as anonymous")
        return None

    user = await users.resolve_person(request.app.state.db_engine, settings, token_user)
    request_context.note_user(str(user.id) if user.id else None)
    return user
