"""Whether a stored user can open each dataset and use chat, and why.

``allowed`` always comes from the real gates in ``services.access``; this
module only explains the outcome.
"""

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.auth.models import User
from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import Dataset
from cell_explorer_api.db.user_models import UserAccount
from cell_explorer_api.services.access import compute_chat_permission, user_can_access
from cell_explorer_api.services.users import effective_user

DISABLED = "denied: user disabled"


def _sources(user: User, role: str) -> str:
    sources = user.role_sources.get(role, [])
    return "+".join(s for s in ("provider", "app") if s in sources)


def needs_roles(dataset: Dataset) -> str:
    """The roles that open a private dataset, as 'needs one of [...]' (admin only when none are set)."""
    return f"needs one of [{', '.join(sorted(dataset.required_roles) or ['admin'])}]"


def dataset_reason(dataset: Dataset, user: User | None, *, allowed: bool) -> str:
    """Why ``allowed`` came out as it did; ``user`` is None for a disabled user."""
    if dataset.is_public:
        return "public"
    if user is None:
        reason = DISABLED
    elif not allowed:
        reason = f"denied: {needs_roles(dataset)}"
    elif "admin" in user.roles:
        reason = f"admin ({_sources(user, 'admin')})"
    else:
        role = min(set(user.roles) & set(dataset.required_roles))
        reason = f"role {role} ({_sources(user, role)})"
    if not dataset.mcp_enabled:
        reason += "; not over MCP"
    return reason


async def build_access_report(db: AsyncSession, settings: Settings, app_user: UserAccount) -> dict:
    """The user's roles, then per dataset and for chat whether they get in and why."""
    effective = await effective_user(db, app_user)
    disabled = app_user.disabled_at is not None
    subject = None if disabled else effective

    datasets = []
    for dataset in (await db.exec(select(Dataset).order_by(Dataset.name))).all():
        allowed = user_can_access(dataset, user=subject)
        datasets.append({
            "slug": dataset.slug,
            "name": dataset.name,
            "allowed": allowed,
            "reason": dataset_reason(dataset, subject, allowed=allowed),
        })

    if disabled:
        chat = {"allowed": False, "reason": DISABLED}
    else:
        permission = compute_chat_permission(effective, required_role=settings.chat_required_role)
        chat = {"allowed": permission.can_chat, "reason": permission.reason}

    return {
        "user": {
            "id": app_user.id,
            "status": "disabled" if disabled else "active",
            "roles": effective.roles,
            "role_sources": effective.role_sources,
            "provider_roles_seen_at": app_user.provider_roles_seen_at,
        },
        "datasets": datasets,
        "chat": chat,
    }
