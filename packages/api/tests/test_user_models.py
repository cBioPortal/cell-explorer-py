"""Users, user roles and user audit tables."""

import pytest
import pytest_asyncio
from sqlalchemy.exc import IntegrityError
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db import create_engine
from cell_explorer_api.db.user_models import Role, UserAccount, UserAudit, UserRole


@pytest_asyncio.fixture()
async def session():
    """Async SQLite session with foreign_keys=ON (cascade needs it)."""
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
    await engine.dispose()


def _user(issuer="https://idp.test", sub="abc") -> UserAccount:
    return UserAccount(issuer=issuer, provider_sub=sub)


async def test_user_unique_per_issuer_and_sub(session):
    session.add(_user())
    await session.commit()
    session.add(_user(issuer="https://other.test"))
    await session.commit()
    session.add(_user())
    with pytest.raises(IntegrityError):
        await session.commit()


async def test_role_unique_per_user(session):
    u = _user()
    session.add(u)
    await session.commit()
    session.add(UserRole(user_id=u.id, role="r"))
    await session.commit()
    session.add(UserRole(user_id=u.id, role="r"))
    with pytest.raises(IntegrityError):
        await session.commit()


async def test_roles_deleted_with_user(session):
    u = _user()
    session.add(u)
    await session.commit()
    session.add(UserRole(user_id=u.id, role="r"))
    await session.commit()
    await session.delete(u)
    await session.commit()
    assert (await session.exec(select(UserRole))).all() == []


async def test_audit_defaults(session):
    u = _user()
    session.add(u)
    await session.commit()
    a = UserAudit(action="grant_role", target_user_id=u.id)
    session.add(a)
    await session.commit()
    await session.refresh(a)
    assert a.detail == {}
    assert a.at is not None


async def test_user_kind_defaults_to_person_and_allows_service(session):
    person = _user()
    session.add(person)
    await session.commit()
    assert person.kind == "person"

    session.add(UserAccount(kind="service", issuer=None, provider_sub=None, name="ci-bot"))
    await session.commit()

    session.add(UserAccount(kind="robot", name="bad"))
    with pytest.raises(IntegrityError):
        await session.commit()


async def test_role_row_round_trips(session):
    session.add(Role(name="lab-crc", description="CRC lab"))
    await session.commit()
    role = (await session.exec(select(Role).where(Role.name == "lab-crc"))).one()
    assert role.description == "CRC lab"
    assert role.created_at is not None
    assert role.created_by is None
    assert role.provider_seen_at is None
    assert role.provider_last_seen_at is None
    assert role.created_in_app is False
