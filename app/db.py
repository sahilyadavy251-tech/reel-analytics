"""Engine + session helpers."""
from __future__ import annotations

import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from urllib.parse import urlsplit

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from .config import settings
from .logging_setup import get_logger
from .models import Base

log = get_logger(__name__)

_url = settings.database_url


def _sqlite_path(url: str) -> str | None:
    """Filesystem path behind a sqlite URL, or None for in-memory databases."""
    if not url.startswith("sqlite"):
        return None
    # sqlite:///./data/x.db  -> ./data/x.db   (three slashes = relative path)
    raw = url.split("://", 1)[-1]
    raw = raw.split("?", 1)[0]
    path = raw[1:] if raw.startswith("/") and raw.count("/") > 1 else raw
    if path in {"", ":memory:"}:
        return None
    return path


if _url.startswith("sqlite"):
    _path = _sqlite_path(_url)
    if _path:
        Path(_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        _url,
        connect_args={"check_same_thread": False, "timeout": 15},
        future=True,
        pool_pre_ping=True,
    )
else:
    engine = create_engine(
        _url,
        future=True,
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_size=5,
        max_overflow=5,
    )

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, future=True)


def init_db(retries: int = 5) -> None:
    """Create tables, retrying briefly: a managed Postgres may still be waking up."""
    last: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            Base.metadata.create_all(engine)
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return
        except Exception as exc:  # noqa: BLE001 - retried below, then re-raised
            last = exc
            wait = min(2 ** attempt, 15)
            log.warning("Database not ready (attempt %s/%s): %s - retrying in %ss",
                        attempt, retries, exc, wait)
            time.sleep(wait)
    raise RuntimeError(f"Could not reach the database: {last}") from last


def healthcheck() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception as exc:  # noqa: BLE001 - reported, never raised
        log.error("Database healthcheck failed: %s", exc)
        return False


@contextmanager
def session_scope() -> Iterator[Session]:
    """Session that always closes, rolls back on error, commits on success."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
