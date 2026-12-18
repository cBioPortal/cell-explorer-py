"""Shared factory for constructing a ready-to-run ChatAgent.

Used by the CLI today; will be reused by the future /api/chat HTTP route
(Plan 2).
"""

from datetime import datetime

from cell_explorer_agent.prompt import DatasetContext
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from cell_explorer_agent import ChatAgent, build_dataset_context
from cell_explorer_agent.config import AgentConfig
from cell_explorer_agent.llm.anthropic import AnthropicLLMClient
from cell_explorer_agent.llm.base import LLMClient
from cell_explorer_agent.tools import build_v1_catalog
import structlog

from cell_explorer_api import request_context
from cell_explorer_api.auth.models import User
from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import Dataset, DatasetStore, DatasetStoreMetadata, Datasource
from cell_explorer_api.services.access import user_can_access
from cell_explorer_api.services.access_report import needs_roles
from cell_explorer_api.services.descriptors import effective_descriptors
from cell_explorer_api.services.dataset_stores import ACTIVE_STORE_JOIN, store_fetch_url
from cell_explorer_api.services.credentials import (
    CredentialError,
    credential_to_headers,
    mint_credentials,
)
from cell_explorer_api.services.zarr_adapter import (
    AnnDataZarrAccess,
    StrataZarrAccess,
)

log = structlog.get_logger(__name__)

# Heavy imports deferred to call time (via module-level import that can be patched in tests)
from zarr_access import AnnDataStore, StrataStore, ZarrStore


# In-process cache of DatasetContext keyed by (slug, updated_at). The Dataset
# row's updated_at bumps unconditionally on every admin PUT (see
# routes/admin.py update_dataset, line ~234), so this self-invalidates for any
# DB-sourced DatasetContext field — including prompt_addendum — without an
# explicit hook: admin edits change the key, subsequent requests miss the
# cache and rebuild. Process restart clears the cache (uvicorn --reload covers
# dev). Stale entries accumulate on edits but the leak is bounded by edit
# frequency and dataset count.
#
# A metadata refresh changes the stored descriptors without bumping
# updated_at, so the key also carries the store id and the effective
# x_value_type (the only descriptor that reaches the context).
#
# See issue #101.
_dataset_ctx_cache: dict[tuple, DatasetContext] = {}


async def _build_dataset_context_cached(
    adapter: AnnDataZarrAccess,
    *,
    dataset: Dataset,
    store_id: object = None,
    x_value_type: str = "unknown",
) -> DatasetContext:
    """Cached wrapper around build_dataset_context.

    Cached by (slug, updated_at). build_dataset_context reads every obs
    column from the zarr store (categorical codes + categories arrays for
    each), which is the dominant cost of /context cold-start. Caching the
    DatasetContext means subsequent requests for the same Dataset row pay
    only the cost of opening the zarr store, not the per-column reads.
    """
    key = (dataset.slug, dataset.updated_at, store_id, x_value_type)
    if key not in _dataset_ctx_cache:
        _dataset_ctx_cache[key] = await build_dataset_context(
            adapter,
            slug=dataset.slug,
            name=dataset.name,
            description=dataset.description or "",
            prompt_addendum=dataset.prompt_addendum,
            x_value_type=x_value_type,
        )
    return _dataset_ctx_cache[key]


class ChatSessionError(Exception):
    """Base for errors raised during chat-agent construction."""


class DatasetNotFoundError(ChatSessionError):
    pass


class AccessDeniedError(ChatSessionError):
    pass


class CredentialMintError(ChatSessionError):
    pass


class ZarrUnreachableError(ChatSessionError):
    pass


class ChatDisabledError(ChatSessionError):
    """Raised when chat is not enabled for the requested dataset."""


async def _resolve_chat_target(
    dataset_slug: str, db: AsyncSession
) -> tuple[Dataset, DatasetStore, Datasource]:
    """The dataset with its active store and that store's datasource."""
    stmt = (
        select(Dataset, DatasetStore, Datasource)
        .join(DatasetStore, ACTIVE_STORE_JOIN)
        .join(Datasource, Datasource.id == DatasetStore.datasource_id)
        .where(Dataset.slug == dataset_slug)
    )
    row = (await db.exec(stmt)).first()
    if row is None:
        raise DatasetNotFoundError(f"dataset {dataset_slug!r} not found")
    return row


async def assert_chat_access(
    *,
    user: User,
    dataset_slug: str,
    db: AsyncSession,
) -> Dataset:
    """Run the chat gating cascade WITHOUT building an agent.

    Performs dataset lookup, dataset-access check, and per-dataset chat
    opt-in check — the same first three checks `make_chat_agent` does —
    but stops short of minting credentials and opening the zarr store.

    Used by the cheap endpoints (/threads, /threads/{id}, DELETE) that
    need the same authorization but don't need a working LLM session.

    Returns the resolved Dataset for use as an FK target.
    """
    dataset, _store, _datasource = await _gated_chat_target(
        user=user, dataset_slug=dataset_slug, db=db
    )
    return dataset


async def _gated_chat_target(
    *, user: User, dataset_slug: str, db: AsyncSession
) -> tuple[Dataset, DatasetStore, Datasource]:
    dataset, store, datasource = await _resolve_chat_target(dataset_slug, db)
    request_context.note_dataset(dataset.slug)
    if not user_can_access(dataset, user=user):
        request_context.note_denial(f"private: {needs_roles(dataset)}")
        roles = ", ".join(dataset.required_roles) if dataset.required_roles else "(none)"
        raise AccessDeniedError(
            f"insufficient permissions for {dataset_slug!r}; required roles: {roles}"
        )

    if not dataset.chat_enabled:
        raise ChatDisabledError(
            f"chat is not enabled for dataset {dataset_slug!r}"
        )

    return dataset, store, datasource


async def make_chat_agent(
    *,
    user: User,
    dataset_slug: str,
    db: AsyncSession,
    settings: Settings,
    agent_config: AgentConfig | None = None,
    llm: LLMClient | None = None,
) -> ChatAgent:
    """Build a ChatAgent with real auth + credentials for the given dataset."""
    agent_config = agent_config or AgentConfig()

    # 1, 2, 2.5: dataset lookup + access check + chat-enabled gate
    dataset, store, datasource = await _gated_chat_target(
        user=user, dataset_slug=dataset_slug, db=db
    )

    # 3. Mint credentials (private only) and compute URL + headers.
    # Server-side fetches must use fetch_base_url (internal_base_url || base_url)
    # because the API and the client may have different network views of the
    # datasource (docker-compose: container-network hostname vs host-port URL).
    # The credential token (if any) is signed for the store path, not the URL,
    # so the same token works regardless of which URL fetches it.
    if dataset.is_public:
        url = store_fetch_url(datasource, store)
        headers: dict[str, str] = {}
    else:
        try:
            credential = mint_credentials(datasource, store.path)
            headers = credential_to_headers(credential)
        except CredentialError as exc:
            raise CredentialMintError(str(exc)) from exc
        url = store_fetch_url(datasource, store)

    # 4. Open the zarr stack
    try:
        zarr_store = await ZarrStore.open(url, headers=headers)
        anndata = await AnnDataStore.open(zarr_store)
        strata_store = await StrataStore.open(zarr_store)
    except Exception as exc:
        log.warning(
            "dataset.open_failed",
            ds=dataset.slug, path=store.path, error=f"{type(exc).__name__}: {exc}"[:500],
        )
        raise ZarrUnreachableError(str(exc)) from exc

    meta = await db.get(DatasetStoreMetadata, store.id)
    descriptors = effective_descriptors(
        meta.descriptors if meta else None, store.descriptor_overrides or {}
    )
    adapter = AnnDataZarrAccess(
        anndata,
        zarr_store=zarr_store,
        gene_symbol_column=descriptors["gene_symbol_column"],
    )
    strata_adapter = StrataZarrAccess(strata_store)

    # 5. Build DatasetContext + tool catalog (ctx is cached per slug, updated_at, store, value type)
    ctx = await _build_dataset_context_cached(
        adapter,
        dataset=dataset,
        store_id=store.id,
        x_value_type=descriptors["x_value_type"],
    )
    # Only register the strata-powered tool if the dataset has coarse tables.
    # Empty -> pass None so the LLM only sees the X-scan compare_groups.
    strata_for_catalog = strata_adapter if strata_adapter.coarse_slugs() else None
    catalog = build_v1_catalog(adapter, config=agent_config, strata=strata_for_catalog)

    # 6. Construct LLMClient if not provided
    if llm is None:
        llm = AnthropicLLMClient(
            transport=agent_config.llm_transport,
            bedrock_region=agent_config.bedrock_region,
        )

    # 7. Return the wired agent
    return ChatAgent(llm=llm, catalog=catalog, dataset_ctx=ctx, config=agent_config)
