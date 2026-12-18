"""FastAPI application factory."""

import hashlib
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
import structlog

from cell_explorer_api.branding import load_bundle
from cell_explorer_api.config import Settings, validate_static_dir
from cell_explorer_api.logging_setup import CONSOLE_HANDLER_NAME, configure_logging, start_listener, stop_listener  # noqa: F401
from cell_explorer_api.routes import router
from cell_explorer_api.shell import render_index_html, render_webmanifest

log = structlog.get_logger(__name__)

# Brand assets are operator content that only changes on restart, but they are
# reachable at a stable URL across restarts, so they get a short revalidation
# window rather than the immutable treatment hashed /assets/* filenames get.
BRAND_ASSET_CACHE_CONTROL = "public, max-age=300"

# Built frontend files under /assets/ have content-hashed names: a changed file
# always gets a new name, so a hit can be kept for good.
HASHED_ASSET_CACHE_CONTROL = "public, max-age=31536000, immutable"


class HashedAssets(StaticFiles):
    """The built frontend's /assets/ files, with explicit caching.

    Without a Cache-Control of our own, the CDN adds its default browser TTL
    to every response, 404s included. Mid-rollout, a page from a new pod can
    ask an old pod for a file only the new build has; a cached 404 then leaves
    that browser on a blank page for hours. So a miss is never stored, and a
    hit is kept for good.
    """

    async def get_response(self, path, scope):
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code == 404:
                return PlainTextResponse(
                    "Not Found", status_code=404, headers={"Cache-Control": "no-store"}
                )
            raise
        if response.status_code in (200, 304):
            response.headers["Cache-Control"] = HASHED_ASSET_CACHE_CONTROL
        return response


def _resolve_static_file(static_dir: Path, path: str) -> Path | None:
    """Map a request path to a real file under static_dir, or None.

    Returns None for empty paths, directories, missing files, and anything
    that resolves outside static_dir (traversal).
    """
    if not path:
        return None
    try:
        root = static_dir.resolve()
        candidate = (root / path).resolve()
    except (OSError, ValueError):
        return None
    if not candidate.is_relative_to(root):
        return None
    return candidate if candidate.is_file() else None


def _etag(body: str) -> str:
    """A strong validator for a body that is fixed for the process lifetime."""
    return '"' + hashlib.sha256(body.encode("utf-8")).hexdigest()[:32] + '"'


def _not_modified(request: Request, etag: str) -> bool:
    """True when the client already holds this exact body.

    `Cache-Control: no-cache` means revalidate, not don't-store: with a
    validator the revalidation can answer 304 instead of resending the shell.
    """
    header = request.headers.get("if-none-match")
    if not header:
        return False
    return any(
        candidate == "*" or candidate.removeprefix("W/") == etag
        for candidate in (part.strip() for part in header.split(","))
    )


async def _log_startup(settings: Settings, engine) -> None:
    """One line saying how this process is configured. Flags and hosts only, no secrets.

    Best effort: a failure here is logged, never allowed to stop the app.
    Resolving the log source may probe the Kubernetes API (a few seconds at
    most); it is bounded here too.
    """
    import asyncio
    from importlib.metadata import PackageNotFoundError, version
    from urllib.parse import urlparse

    from cell_explorer_api.services.log_sources import resolve_source

    try:
        try:
            app_version = version("cell-explorer-api")
        except PackageNotFoundError:
            app_version = "unknown"
        issuer = settings.resolved_issuer
        try:
            source, source_note = await asyncio.wait_for(resolve_source(settings), 5.0)
            source_name = source.name if source is not None else "off"
        except Exception as exc:  # noqa: BLE001 — the startup line must still be written
            source_name, source_note = "unknown", f"log source not resolved: {type(exc).__name__}"
        note_field = {"log_source_note": source_note} if source_note else {}
        log.info(
            "startup",
            version=app_version,
            auth_enabled=settings.auth_enabled,
            auth_provider=settings.auth_provider,
            issuer_host=urlparse(issuer).hostname if issuer else None,
            db_dialect=engine.dialect.name,
            chat_enabled=settings.chat_enabled,
            mcp_public_url_set=settings.public_url is not None,
            log_source=source_name,
            **note_field,
        )
    except Exception as exc:  # noqa: BLE001 — a log line must not stop startup
        log.warning("startup.summary_failed", error=str(exc))


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application.

    Args:
        settings: Application settings. If None, reads from environment variables.
    """
    if settings is None:
        settings = Settings()

    settings.app_data_dir.mkdir(parents=True, exist_ok=True)
    configure_logging(settings)

    app = FastAPI(
        title="Cell Explorer API",
        swagger_ui_parameters={"persistAuthorization": True},
    )
    app.state.settings = settings
    brand_bundle = load_bundle(settings.brand_dir)
    app.state.brand = brand_bundle.brand

    # CORS middleware
    if settings.cors_origin_list:
        from starlette.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
            allow_headers=["Content-Type", "Authorization"],
        )

    # Token refresh middleware — when require_auth refreshes an expired access
    # token, it stores new tokens on request.state. This middleware injects
    # Set-Cookie headers on the response so the browser receives the rotated
    # pair, regardless of which endpoint triggered the refresh. Implemented as
    # pure ASGI middleware (not BaseHTTPMiddleware) so it works correctly with
    # StreamingResponse — the chat /turns endpoint depends on this.
    from cell_explorer_api.auth.middleware import TokenRefreshMiddleware

    app.add_middleware(TokenRefreshMiddleware)

    # add_middleware() would place this inside Starlette's ServerErrorMiddleware,
    # so an unhandled 500 would bypass it. Wrap the built stack to be truly
    # outermost: every response, including that 500, gets the ID header.
    from cell_explorer_api.request_log import RequestLogMiddleware

    _build_stack = app.build_middleware_stack
    app.build_middleware_stack = lambda: RequestLogMiddleware(_build_stack())

    # Database engine
    from cell_explorer_api.db import create_engine

    app.state.db_engine = create_engine(settings.effective_database_url)

    # Auth — routes always registered (return 501 when disabled); OIDC client only when configured
    if settings.auth_enabled:
        from cell_explorer_api.auth.oidc import OidcClient

        oidc = OidcClient(settings)
        app.state.oidc = oidc

    # Unified lifespan: always dispose db engine; fetch JWKS only when auth enabled
    @asynccontextmanager
    async def lifespan(app):
        start_listener()
        try:
            await _log_startup(settings, app.state.db_engine)
            if settings.auth_enabled:
                await app.state.oidc.discover()
                await app.state.oidc.fetch_jwks()
            yield
            # Flush any queued Langfuse traces before tearing down. The flush
            # is a best-effort call that swallows errors; never raises.
            from cell_explorer_agent.telemetry import langfuse_client
            langfuse_client.flush()
            await app.state.db_engine.dispose()
        finally:
            stop_listener()

    app.router.lifespan_context = lifespan

    from cell_explorer_api.routes import (
        create_admin_bindings_router,
        create_admin_fields_router,
        create_admin_filters_router,
        create_admin_logs_router,
        create_admin_ontology_router,
        create_admin_reference_router,
        create_admin_router,
        create_admin_users_router,
        create_admin_value_map_router,
        create_admin_stores_router,
        create_auth_router,
    )

    app.include_router(create_auth_router(), prefix="/api")
    app.include_router(create_admin_router(), prefix="/api")
    app.include_router(create_admin_filters_router(), prefix="/api")
    app.include_router(create_admin_fields_router(), prefix="/api")
    app.include_router(create_admin_bindings_router(), prefix="/api")
    app.include_router(create_admin_value_map_router(), prefix="/api")
    app.include_router(create_admin_users_router(), prefix="/api")
    app.include_router(create_admin_logs_router(), prefix="/api")
    app.include_router(create_admin_stores_router(), prefix="/api")
    app.include_router(create_admin_reference_router(), prefix="/api")
    app.include_router(create_admin_ontology_router(), prefix="/api")

    # MCP sign-in OAuth server: only with auth on and PUBLIC_URL set.
    if settings.oauth_enabled:
        from cell_explorer_api.routes.oauth import mount_oauth

        mount_oauth(app, settings)

    # 1. API routes (highest precedence)
    app.include_router(router)

    # 1b. Operator-supplied brand assets. Registered before the SPA catch-all so
    # /brand/* resolves to the bundle rather than falling through to index.html.
    #
    # Only the filenames brand.json actually resolved onto are served. BRAND_DIR
    # is as often as not an operator's working directory, and a blanket mount
    # would publish whatever else is sitting in it — a stray .env, a key, a
    # draft asset — none of which the extension allowlist constrains, because
    # that allowlist governs what brand.json may *reference*, not what the
    # directory *contains*. The bundle decides; BRAND_DIR is never re-stat'd
    # here, so the mount decision cannot diverge from the load decision (and
    # cannot raise EACCES where the load warned).
    if brand_bundle.directory is not None:
        brand_root = brand_bundle.directory
        brand_assets = brand_bundle.asset_filenames

        # HEAD as well as GET: the StaticFiles mount this replaced answered both,
        # and CDNs and health checks issue HEAD even though browsers fetch images
        # with GET. FastAPI's @app.get does not add it the way a bare Starlette
        # route does.
        @app.api_route(
            "/brand/{filename:path}", methods=["GET", "HEAD"], include_in_schema=False
        )
        async def brand_asset(filename: str):
            if filename not in brand_assets:
                return JSONResponse(status_code=404, content={"detail": "Not found"})
            # Resolved even though the name is a validated bare filename: it may
            # still be a symlink pointing out of the bundle.
            file = _resolve_static_file(brand_root, filename)
            if file is None:
                return JSONResponse(status_code=404, content={"detail": "Not found"})
            return FileResponse(
                str(file), headers={"Cache-Control": BRAND_ASSET_CACHE_CONTROL}
            )

    # 2 & 3. Static serving (if configured)
    if settings.static_dir is not None:
        validated = validate_static_dir(settings.static_dir)

        if validated is not None:
            index_html = validated / "index.html"

            # Mount static assets (e.g. /assets/main.js)
            assets_dir = validated / "assets"
            if assets_dir.is_dir():
                app.mount(
                    "/assets",
                    HashedAssets(directory=str(assets_dir)),
                    name="assets",
                )

            # The shell carries brand values the browser needs before any
            # JavaScript runs, so it is templated once here rather than per
            # request — the brand cannot change without a restart.
            # Reading the shell is new work at startup — the old FileResponse
            # never decoded it. An unreadable or undecodable file degrades to
            # exactly the previous behavior rather than stopping the app.
            brand = app.state.brand
            index_path = index_html.resolve()
            try:
                index_body = render_index_html(
                    index_html.read_text(encoding="utf-8"), brand
                )
            except (OSError, ValueError) as exc:
                log.warning(
                    "static.index_unreadable", path=str(index_html), error=str(exc)
                )
                index_body = None

            manifest_path = validated / "site.webmanifest"
            manifest_body = None
            if manifest_path.is_file():
                try:
                    manifest_body = render_webmanifest(
                        manifest_path.read_text(encoding="utf-8"), brand
                    )
                except (OSError, ValueError) as exc:
                    log.warning(
                        "static.manifest_unreadable",
                        path=str(manifest_path),
                        error=str(exc),
                    )

            # Both bodies are fixed for the process lifetime, so their
            # validators are computed once here rather than per request.
            index_headers = {"Cache-Control": "no-cache"}
            if index_body is not None:
                index_headers["ETag"] = _etag(index_body)
            manifest_headers = {"Cache-Control": "no-cache"}
            if manifest_body is not None:
                manifest_headers["ETag"] = _etag(manifest_body)

            # SPA catch-all: serve the templated shell and webmanifest, real
            # files from the static root (Vite copies public/ there — favicons),
            # else index.html.
            @app.get("/{path:path}")
            async def spa_catchall(request: Request, path: str):
                if path.startswith("api/"):
                    return JSONResponse(status_code=404, content={"detail": "Not found"})
                if path == "site.webmanifest" and manifest_body is not None:
                    if _not_modified(request, manifest_headers["ETag"]):
                        return Response(status_code=304, headers=manifest_headers)
                    return Response(
                        manifest_body,
                        media_type="application/manifest+json",
                        headers=manifest_headers,
                    )
                file = _resolve_static_file(validated, path)
                if file is not None and file != index_path:
                    return FileResponse(str(file))
                # Discovery clients must see a 404, not the SPA shell, for
                # well-known paths nothing serves.
                if path.startswith(".well-known/"):
                    return JSONResponse(status_code=404, content={"detail": "Not found"})
                if index_body is None:
                    return FileResponse(str(index_html))
                if _not_modified(request, index_headers["ETag"]):
                    return Response(status_code=304, headers=index_headers)
                return HTMLResponse(index_body, headers=index_headers)
        else:
            # STATIC_DIR was set but invalid
            @app.get("/{path:path}")
            async def frontend_not_found(request: Request):
                return JSONResponse(
                    status_code=503,
                    content={
                        "detail": "Frontend not found. Set STATIC_DIR to the path of the built frontend."
                    },
                )

    return app


app = create_app()
