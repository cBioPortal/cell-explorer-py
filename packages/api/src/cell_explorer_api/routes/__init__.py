"""API route modules."""

from fastapi import APIRouter

from cell_explorer_api.routes.chat import router as chat_router
from cell_explorer_api.routes.collections import router as collections_router
from cell_explorer_api.routes.datasets import router as datasets_router
from cell_explorer_api.routes.filters import router as filters_router
from cell_explorer_api.routes.health import router as health_router
from cell_explorer_api.routes.info import router as info_router

router = APIRouter(prefix="/api")
router.include_router(health_router)
router.include_router(info_router)
router.include_router(datasets_router)
router.include_router(collections_router)
router.include_router(filters_router)
router.include_router(chat_router)


def create_auth_router() -> APIRouter:
    """Import and return the auth router. Separated to allow conditional registration."""
    from cell_explorer_api.routes.auth import router as auth_router
    return auth_router


def create_admin_router() -> APIRouter:
    """Import and return the admin router."""
    from cell_explorer_api.routes.admin import router as admin_router
    return admin_router


def create_admin_filters_router() -> APIRouter:
    """Import and return the admin filter-settings router."""
    from cell_explorer_api.routes.filters import admin_router
    return admin_router


def create_admin_fields_router() -> APIRouter:
    """Import and return the admin fields router."""
    from cell_explorer_api.routes.fields import admin_router
    return admin_router


def create_admin_bindings_router() -> APIRouter:
    """Import and return the admin field-bindings router."""
    from cell_explorer_api.routes.admin_bindings import router as admin_bindings_router
    return admin_bindings_router


def create_admin_value_map_router() -> APIRouter:
    """Import and return the admin value map router."""
    from cell_explorer_api.routes.admin_value_map import router as admin_value_map_router
    return admin_value_map_router


def create_admin_users_router() -> APIRouter:
    """Import and return the admin users router."""
    from cell_explorer_api.routes.admin_users import router as admin_users_router
    return admin_users_router


def create_admin_logs_router() -> APIRouter:
    """Import and return the admin logs router."""
    from cell_explorer_api.routes.admin_logs import router as admin_logs_router
    return admin_logs_router


def create_admin_stores_router() -> APIRouter:
    """Import and return the admin dataset-stores router."""
    from cell_explorer_api.routes.admin_stores import router as admin_stores_router
    return admin_stores_router


def create_admin_reference_router() -> APIRouter:
    """Import and return the admin reference-data router."""
    from cell_explorer_api.routes.admin_reference import router as admin_reference_router
    return admin_reference_router


def create_admin_ontology_router() -> APIRouter:
    """Import and return the admin ontology (term search) router."""
    from cell_explorer_api.routes.admin_ontology import router as admin_ontology_router
    return admin_ontology_router
