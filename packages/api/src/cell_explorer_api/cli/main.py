"""cell-explorer-chat CLI entry point."""

import os
import urllib.parse
import webbrowser
from datetime import datetime, timezone, timedelta
from typing import Any

import typer

import cell_explorer_api.logging_setup  # noqa: F401  (side effect: configures structlog -> stdlib, so CLI warnings go to stderr)
from cell_explorer_api.cli.callback_server import CallbackTimeout, start_callback_server
from cell_explorer_api.cli.config import (
    AuthConfig,
    delete_auth_config,
    save_auth_config,
)

app = typer.Typer(add_completion=False, help="Cell Explorer CLI.")


@app.callback()
def _main() -> None:
    """Cell Explorer CLI."""


def _api_url() -> str:
    return os.environ.get("CELL_EXPLORER_API_URL", "http://localhost:8000")


def _decode_username(access_token: str) -> str:
    """Best-effort extract username from the JWT access token (no signature check).

    Authoritative validation happens inside the agent loop when the user is
    constructed from the Settings/OidcClient. Here we only want a display
    value for the login banner.
    """
    import jwt as _jwt

    try:
        claims = _jwt.decode(access_token, options={"verify_signature": False})
    except Exception:
        return "(unknown user)"
    return (
        claims.get("preferred_username")
        or claims.get("email")
        or claims.get("sub")
        or "(unknown user)"
    )


@app.command()
def login() -> None:
    """Open a browser, authenticate via Keycloak, and save auth.json."""
    api = _api_url()
    port, wait = start_callback_server(path="/callback", timeout_s=300)
    redirect_uri = f"http://localhost:{port}/callback"
    login_url = (
        f"{api}/api/auth/cli-login?"
        + urllib.parse.urlencode({"redirect_uri": redirect_uri})
    )

    typer.echo("Opening browser for login...")
    typer.echo(f"If it doesn't open automatically: {login_url}")
    webbrowser.open(login_url)

    try:
        tokens: dict[str, Any] = wait()
    except CallbackTimeout as exc:
        typer.echo(f"error: login timed out ({exc})", err=True)
        raise typer.Exit(code=1)

    now = datetime.now(timezone.utc)
    cfg = AuthConfig(
        api_url=api,
        access_token=tokens["access_token"],
        refresh_token=tokens["refresh_token"],
        access_expires_at=now + timedelta(seconds=int(tokens.get("expires_in", 300))),
        refresh_expires_at=now + timedelta(seconds=int(tokens.get("refresh_expires_in", 30 * 86400))),
        username=_decode_username(tokens["access_token"]),
    )
    save_auth_config(cfg)
    typer.echo(f"✓ Logged in as {cfg.username}")


@app.command()
def logout() -> None:
    """Delete local auth.json (idempotent)."""
    delete_auth_config()
    typer.echo("✓ Logged out.")


import asyncio
from dataclasses import dataclass

from sqlmodel import select
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession as SQLModelAsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import Dataset, Datasource
from cell_explorer_api.services.access import user_can_access
from cell_explorer_api.services.users import AccountDisabled, resolve_person
from cell_explorer_api.cli.config import load_auth_config
from cell_explorer_api.cli.errors import NotLoggedInError, SessionExpiredError
from cell_explorer_api.cli.tokens import ensure_fresh_access_token

ERR_NOT_LOGGED_IN = 6
ERR_SESSION_EXPIRED = 6
ERR_ACCOUNT_DISABLED = 3  # same as access denied


@dataclass
class _User:
    username: str
    roles: list[str]


async def _load_user_from_auth(settings: Settings) -> _User:
    """Load auth.json, refresh if needed, decode the access token, return _User.

    Roles are the effective ones from the users table. Raises AccountDisabled.
    """
    from cell_explorer_api.auth.oidc import OidcClient

    cfg = load_auth_config()
    oidc = OidcClient(settings)
    await oidc.discover()
    await oidc.fetch_jwks()
    cfg = await ensure_fresh_access_token(cfg, oidc)
    engine = create_async_engine(settings.effective_database_url, echo=False)
    try:
        user_obj = await resolve_person(engine, settings, oidc.decode_token(cfg.access_token))
    finally:
        await engine.dispose()
    # The auth.models.User has sub/name/email/roles but no `username` field.
    # Compute a display value from whichever fields are populated.
    display = user_obj.email or user_obj.name or user_obj.sub
    return _User(username=display, roles=list(user_obj.roles))


def _list_datasets_sync() -> list[dict]:
    """Return raw dataset rows as dicts (lists all, including ones the user can't access)."""
    settings = Settings()
    engine = create_async_engine(settings.effective_database_url, echo=False)

    async def _run():
        async with SQLModelAsyncSession(engine) as session:
            stmt = select(Dataset, Datasource).join(Datasource)
            result = await session.exec(stmt)
            rows = result.all()
            return [
                {
                    "slug": d.slug,
                    "name": d.name,
                    "is_public": d.is_public,
                    "required_roles": list(d.required_roles or []),
                }
                for d, _ in rows
            ]

    try:
        return asyncio.run(_run())
    finally:
        asyncio.run(engine.dispose())


def _load_user_sync() -> _User:
    settings = Settings()
    return asyncio.run(_load_user_from_auth(settings))


@app.command()
def datasets() -> None:
    """List datasets the authenticated user can access."""
    try:
        user = _load_user_sync()
    except NotLoggedInError:
        typer.echo("error: not logged in. Run 'cell-explorer-chat login'.")
        raise typer.Exit(code=ERR_NOT_LOGGED_IN)
    except SessionExpiredError:
        typer.echo("error: session expired. Run 'cell-explorer-chat login' again.")
        raise typer.Exit(code=ERR_SESSION_EXPIRED)
    except AccountDisabled:
        typer.echo("error: Your account has been disabled.")
        raise typer.Exit(code=ERR_ACCOUNT_DISABLED)

    rows = _list_datasets_sync()

    # Filter via the shared access helper
    class _DS:
        def __init__(self, row):
            self.is_public = row["is_public"]
            self.required_roles = row["required_roles"]
            self.mcp_enabled = False  # CLI users are never MCP callers

    visible = [row for row in rows if user_can_access(_DS(row), user=user)]

    if not visible:
        typer.echo("(no accessible datasets)")
        return

    typer.echo(f"{'slug':<12} {'name':<30} {'access'}")
    for row in visible:
        access = "public" if row["is_public"] else f"requires: {', '.join(row['required_roles'])}"
        typer.echo(f"{row['slug']:<12} {row['name']:<30} {access}")


import sys

from cell_explorer_agent.events import Done, Error, TextDelta
from cell_explorer_agent.messages import UserMessage

from cell_explorer_api.services.chat_session import (
    AccessDeniedError,
    ChatSessionError,
    CredentialMintError,
    DatasetNotFoundError,
    ZarrUnreachableError,
    make_chat_agent,
)
from cell_explorer_api.cli.render import render_event_line

ERR_DATASET_NOT_FOUND = 2
ERR_ACCESS_DENIED = 3
ERR_CREDENTIAL_MINT = 4
ERR_ZARR_UNREACHABLE = 5


async def _build_agent_async(user: "_User", slug: str):
    """Construct a ChatAgent inside the caller's event loop.

    Both ``ask`` and ``repl`` call this from a single ``asyncio.Runner`` so
    the zarr store's aiohttp session — created here at agent construction —
    stays usable for subsequent tool calls in the same loop. Using
    ``asyncio.run`` here would close the loop on return and break every
    later HTTPS read.
    """
    from sqlalchemy.orm import sessionmaker

    settings = Settings()
    engine = create_async_engine(settings.effective_database_url, echo=False)
    try:
        session_factory = sessionmaker(
            bind=engine,
            class_=SQLModelAsyncSession,
            expire_on_commit=False,
        )
        async with session_factory() as session:
            return await make_chat_agent(
                user=user, dataset_slug=slug, db=session, settings=settings,
            )
    finally:
        # Drop the DB engine; the agent's zarr store has its own aiohttp
        # session that must stay alive for subsequent tool calls.
        await engine.dispose()


def _exit_for_chat_session_error(exc: ChatSessionError) -> None:
    if isinstance(exc, DatasetNotFoundError):
        typer.echo(f"error: {exc}. Run 'cell-explorer-chat datasets'.")
        raise typer.Exit(code=ERR_DATASET_NOT_FOUND)
    if isinstance(exc, AccessDeniedError):
        typer.echo(f"error: {exc}")
        raise typer.Exit(code=ERR_ACCESS_DENIED)
    if isinstance(exc, CredentialMintError):
        typer.echo(f"error: could not mint credentials: {exc}")
        raise typer.Exit(code=ERR_CREDENTIAL_MINT)
    if isinstance(exc, ZarrUnreachableError):
        typer.echo(f"error: could not reach zarr store: {exc}")
        raise typer.Exit(code=ERR_ZARR_UNREACHABLE)
    typer.echo(f"error: {exc}")
    raise typer.Exit(code=1)


async def _run_agent_turn(agent, messages, *, verbose: bool) -> int:
    """Iterate agent events, render each, return exit code (0 normal, 1 on Error)."""
    exit_code = 0
    async for event in agent.run(messages=messages):
        line = render_event_line(event, verbose=verbose)
        if line:
            if isinstance(event, TextDelta):
                sys.stdout.write(line)
                sys.stdout.flush()
            else:
                sys.stdout.write("\n")
                sys.stdout.write(line)
                sys.stdout.write("\n")
        if isinstance(event, Error):
            exit_code = 1
    # Ensure newline after final text stream
    sys.stdout.write("\n")
    sys.stdout.flush()
    return exit_code


@app.command()
def ask(
    dataset: str = typer.Argument(..., help="Dataset slug."),
    question: str = typer.Argument(..., help="Question to ask."),
    verbose: bool = typer.Option(False, "-v", "--verbose"),
) -> None:
    """Stream a single answer for one question about one dataset, then exit."""
    try:
        user = _load_user_sync()
    except NotLoggedInError:
        typer.echo("error: not logged in. Run 'cell-explorer-chat login'.")
        raise typer.Exit(code=ERR_NOT_LOGGED_IN)
    except SessionExpiredError:
        typer.echo("error: session expired. Run 'cell-explorer-chat login' again.")
        raise typer.Exit(code=ERR_SESSION_EXPIRED)
    except AccountDisabled:
        typer.echo("error: Your account has been disabled.")
        raise typer.Exit(code=ERR_ACCOUNT_DISABLED)

    # Single Runner keeps one event loop alive for both agent construction
    # and the agent's tool calls. asyncio.run() per step would close the loop
    # between them and break the zarr store's aiohttp session.
    with asyncio.Runner() as runner:
        try:
            agent = runner.run(_build_agent_async(user, dataset))
        except ChatSessionError as exc:
            _exit_for_chat_session_error(exc)

        messages = [UserMessage(content=question)]
        exit_code = runner.run(_run_agent_turn(agent, messages, verbose=verbose))
        raise typer.Exit(code=exit_code)


@app.command()
def repl(
    dataset: str = typer.Argument(..., help="Dataset slug."),
    verbose: bool = typer.Option(False, "-v", "--verbose"),
) -> None:
    """Interactive multi-turn chat REPL for one dataset.

    Uses a single asyncio.Runner for the whole session so the zarr store's
    aiohttp session (bound to the loop at construction time) remains usable
    across all turns. Using asyncio.run() per turn would close the loop after
    the first turn and break subsequent tool calls.
    """
    try:
        user = _load_user_sync()
    except NotLoggedInError:
        typer.echo("error: not logged in. Run 'cell-explorer-chat login'.")
        raise typer.Exit(code=ERR_NOT_LOGGED_IN)
    except SessionExpiredError:
        typer.echo("error: session expired. Run 'cell-explorer-chat login' again.")
        raise typer.Exit(code=ERR_SESSION_EXPIRED)
    except AccountDisabled:
        typer.echo("error: Your account has been disabled.")
        raise typer.Exit(code=ERR_ACCOUNT_DISABLED)

    from cell_explorer_agent.messages import AssistantMessage

    async def _run_turn(agent, history: list) -> str:
        assistant_text_parts: list[str] = []
        async for event in agent.run(messages=history):
            s = render_event_line(event, verbose=verbose)
            if s:
                if isinstance(event, TextDelta):
                    sys.stdout.write(s)
                    sys.stdout.flush()
                else:
                    sys.stdout.write("\n")
                    sys.stdout.write(s)
                    sys.stdout.write("\n")
            if isinstance(event, TextDelta):
                assistant_text_parts.append(event.text)
        sys.stdout.write("\n\n")
        sys.stdout.flush()
        return "".join(assistant_text_parts)

    with asyncio.Runner() as runner:
        try:
            agent = runner.run(_build_agent_async(user, dataset))
        except ChatSessionError as exc:
            _exit_for_chat_session_error(exc)

        ctx = agent.dataset_ctx
        typer.echo(
            f"Dataset {ctx.slug} — {ctx.n_obs} cells × {ctx.n_var} genes "
            f"— as {getattr(user, 'username', 'unknown')}"
        )
        typer.echo("(type /help for commands, /exit to quit)")
        typer.echo("")

        history: list = []

        while True:
            try:
                line = input("> ").strip()
            except EOFError:
                typer.echo("")
                return
            except KeyboardInterrupt:
                typer.echo("^C")
                continue

            if not line:
                continue

            if line.startswith("/"):
                cmd = line[1:].lower()
                if cmd in ("exit", "quit", "q"):
                    return
                if cmd == "clear":
                    history = []
                    typer.echo("(history cleared)")
                    continue
                if cmd == "help":
                    typer.echo("Commands: /help  /clear  /exit (aliases: /quit /q)")
                    continue
                typer.echo(f"unknown command: /{cmd}")
                continue

            history.append(UserMessage(content=line))
            try:
                assistant_text = runner.run(_run_turn(agent, history))
            except KeyboardInterrupt:
                typer.echo("\n^C")
                continue
            history.append(AssistantMessage(text=assistant_text))


if __name__ == "__main__":
    app()
