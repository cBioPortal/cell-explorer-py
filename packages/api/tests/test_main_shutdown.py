"""The log queue drains even when startup fails."""

from unittest.mock import AsyncMock, patch

import pytest

from cell_explorer_api import logging_setup
from cell_explorer_api.config import Settings
from cell_explorer_api.main import create_app


@pytest.mark.asyncio
async def test_listener_stopped_when_startup_raises(tmp_path):
    settings = Settings(
        app_data_dir=tmp_path,
        database_url="sqlite+aiosqlite://",
        oidc_issuer="http://idp.invalid/realms/x",
        oidc_client_id="c",
        oidc_client_secret="s",
    )
    app = create_app(settings)

    with patch("cell_explorer_api.auth.oidc.OidcClient.discover", AsyncMock(side_effect=RuntimeError("startup failed"))):
        with pytest.raises(RuntimeError, match="startup failed"):
            async with app.router.lifespan_context(app):
                pass
    assert getattr(logging_setup._listener, "_thread", None) is None
