"""Engine/session factory with per-request RLS context.

Row-Level Security is the authorization backstop: even a buggy query cannot
read another agent's customers, because the policy filters on
current_setting('app.user_id') which we set per transaction.
"""
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import get_settings

_owner_engine: Engine | None = None
_app_engine: Engine | None = None


def get_engine() -> Engine:
    """Owner engine: migrations + auth bootstrap only. Never for user requests."""
    global _owner_engine
    if _owner_engine is None:
        _owner_engine = create_engine(get_settings().database_url, pool_pre_ping=True)
    return _owner_engine


def reset_engine() -> None:
    """Test hook: drop cached engines (e.g. after pointing at a new DB)."""
    global _owner_engine, _app_engine
    for engine in (_owner_engine, _app_engine):
        if engine is not None:
            engine.dispose()
    _owner_engine = None
    _app_engine = None


@contextmanager
def rls_session(user_id: UUID, role: str) -> Iterator[Session]:
    """Request session on the NON-owner role, RLS forced. SET LOCAL scopes
    identity to this transaction only; missing context fails closed (zero rows)."""
    global _app_engine
    if _app_engine is None:
        _app_engine = create_engine(get_settings().app_database_url, pool_pre_ping=True)
    factory = sessionmaker(bind=_app_engine, expire_on_commit=False)
    with factory() as session, session.begin():
        session.execute(
            text("SELECT set_config('app.user_id', :uid, true), set_config('app.role', :role, true)"),
            {"uid": str(user_id), "role": role},
        )
        yield session