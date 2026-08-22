"""Database engine, sessions and transaction helpers.

Two session flavours exist because the system has two different correctness
needs. Ordinary reads and writes use `session_scope`. Anything that must not
interleave with a concurrent worker — executing a plan, appending to the hash
chain — uses `serializable_scope`, which runs at PostgreSQL's SERIALIZABLE
isolation level and retries on serialization failure.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.db.models import Base
from app.logging_setup import log_error, log_event

# The statement timeout is passed as a libpq connection option rather than run
# as SQL from a `connect` event handler. An earlier version did the latter and
# left every freshly pooled connection in an open transaction, which made it
# impossible to set SERIALIZABLE isolation on it — psycopg refuses to toggle
# autocommit mid-transaction. Setting it here means the connection arrives
# already configured and idle.
_connect_args: dict[str, str] = {}
if settings.database_url.startswith("postgresql"):
    _connect_args["options"] = "-c statement_timeout=30000"

# pool_pre_ping avoids handing out a connection the database closed while the
# process sat idle between incidents.
engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
    future=True,
    connect_args=_connect_args,
)

# A second view of the same connection pool that hands out SERIALIZABLE
# connections. Declaring the isolation level on the engine lets SQLAlchemy
# apply it as the connection is checked out, before any transaction begins.
serializable_engine = engine.execution_options(isolation_level="SERIALIZABLE")

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, future=True)
SerializableSession = sessionmaker(
    bind=serializable_engine, expire_on_commit=False, future=True
)


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional scope for ordinary work; commits on success, rolls back on error."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def serializable_scope(max_retries: int = 3) -> Iterator[Session]:
    """Transactional scope at SERIALIZABLE isolation, retrying on conflict.

    PostgreSQL aborts one of two transactions that would otherwise produce a
    non-serialisable result (error 40001). That is the desired behaviour for
    plan execution: the loser retries and sees the winner's committed state,
    so the same plan cannot be executed twice by two workers.

    Args:
        max_retries: attempts before the conflict is raised to the caller.
    """
    attempt = 0
    while True:
        session = SerializableSession()
        try:
            yield session
            session.commit()
            return
        except (OperationalError, DBAPIError) as exc:
            session.rollback()
            code = getattr(getattr(exc, "orig", None), "sqlstate", None) or ""
            is_serialization_failure = code == "40001"
            attempt += 1
            if not is_serialization_failure or attempt > max_retries:
                raise
            # Brief backoff so the retry does not immediately re-collide.
            time.sleep(0.05 * attempt)
            log_event(
                "system",
                "db",
                "serialization conflict, retrying transaction",
                data={"attempt": attempt, "max_retries": max_retries},
                level="warning",
            )
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


def init_database(drop_first: bool = False) -> None:
    """Create the schema, optionally dropping it first.

    Called at API startup. Idempotent, so a restart against an existing
    database is a no-op rather than an error.
    """
    if drop_first:
        log_event("system", "db", "dropping existing schema")
        Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    log_event(
        "system",
        "db",
        "schema ready",
        data={"tables": len(Base.metadata.tables)},
    )


def check_database() -> tuple[bool, str]:
    """Report whether PostgreSQL is reachable, for the health endpoint."""
    try:
        with engine.connect() as connection:
            version = connection.execute(text("SELECT version()")).scalar_one()
        return True, str(version).split(",")[0]
    except Exception as exc:
        log_error("db", "PostgreSQL unreachable", exc)
        return False, str(exc)[:200]
