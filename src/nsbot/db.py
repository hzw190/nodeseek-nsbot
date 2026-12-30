"""数据库连接与会话管理。"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .models import Base

def create_db_engine(db_path: Path) -> Engine:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{db_path.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 15},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _conn_record):  # pragma: no cover - 简单 pragma
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()

    return engine


_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS ix_posts_status_eligible ON posts (status, eligible_at)",
    "CREATE INDEX IF NOT EXISTS ix_posts_status_discovered ON posts (status, discovered_at)",
    "CREATE INDEX IF NOT EXISTS ix_post_snapshots_captured_at ON post_snapshots (captured_at)",
    "CREATE INDEX IF NOT EXISTS ix_drafts_status_created ON drafts (status, created_at)",
    "CREATE INDEX IF NOT EXISTS ix_drafts_status_updated ON drafts (status, updated_at)",
    "CREATE INDEX IF NOT EXISTS ix_drafts_post_status ON drafts (post_id, status)",
    "CREATE INDEX IF NOT EXISTS ix_feedback_created_at ON feedback (created_at)",
    "CREATE INDEX IF NOT EXISTS ix_published_replies_published_at ON published_replies (published_at)",
)


def init_db(engine: Engine) -> None:
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for statement in _INDEX_SQL:
            conn.exec_driver_sql(statement)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
