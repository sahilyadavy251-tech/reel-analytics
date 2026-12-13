"""Engine + session helpers."""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .config import settings
from .models import Base

_url = settings.database_url

if _url.startswith("sqlite"):
    _path = _url.split("///", 1)[-1]
    if _path and _path != ":memory:":
        Path(_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(_url, connect_args={"check_same_thread": False}, future=True)
else:
    engine = create_engine(_url, future=True, pool_pre_ping=True)

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, future=True)


def init_db() -> None:
    Base.metadata.create_all(engine)
