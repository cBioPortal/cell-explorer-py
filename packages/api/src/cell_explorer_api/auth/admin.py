"""Admin authentication dependency."""

import logging
import uuid
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from cell_explorer_api import request_context
# A module import: services.users imports auth.models, so names would be circular.
from cell_explorer_api.services import users

logger = logging.getLogger(__name__)

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AdminActor:
    """Who is acting as admin: a stored user, or the API key (user_id None)."""

    user_id: uuid.UUID | None
    label: str


async def require_admin(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AdminActor:
    """Validate admin access via API key or a signed-in user with the admin role.

    Raises 501 if admin is not configured, 403 if not authorized (including a disabled account).
    """
    settings = request.app.state.settings

    if not settings.admin_enabled:
        raise HTTPException(status_code=501, detail="Admin API is not configured")

    # Try bearer token from Authorization header (API key)
    if credentials and credentials.credentials == settings.admin_api_key:
        request_context.note_user("ADMIN_API_KEY")
        return AdminActor(user_id=None, label="ADMIN_API_KEY")

    # Try a signed-in user whose effective roles include admin
    if settings.auth_enabled:
        access_token = request.cookies.get("cce_access")
        if access_token:
            token_user = None
            try:
                from cell_explorer_api.auth.oidc import OidcClient

                oidc: OidcClient = request.app.state.oidc
                token_user = oidc.decode_token(access_token)
            except Exception:
                logger.debug("Admin auth: token decode failed")
            if token_user is not None:
                try:
                    user = await users.resolve_person(request.app.state.db_engine, settings, token_user)
                except users.AccountDisabled:
                    user = None
                    request_context.note_denial("account disabled")
                if user is not None:
                    request_context.note_user(str(user.id))
                if user is not None and "admin" in user.roles:
                    return AdminActor(user_id=user.id, label=user.email or user.sub)

    request_context.note_denial("admin required")
    raise HTTPException(status_code=403, detail="Admin access required")
