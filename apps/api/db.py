from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from apps.api.config import get_settings


class Base(DeclarativeBase):
    """SQLAlchemy 2 宣告式基底類別。"""


def build_engine(database_url: str | None = None):
    url = make_url(database_url or get_settings().database_url)
    sqlite = url.get_backend_name() == "sqlite"
    in_memory = sqlite and url.database in (None, "", ":memory:")
    connect_args = {"check_same_thread": False} if sqlite else {}
    configured_engine = create_engine(
        url,
        pool_pre_ping=True,
        poolclass=StaticPool if in_memory else None,
        future=True,
        connect_args=connect_args,
    )
    if sqlite:
        @event.listens_for(configured_engine, "connect")
        def configure_sqlite(dbapi_connection, _connection_record):
            dbapi_connection.execute("PRAGMA foreign_keys = ON")
    return configured_engine



engine = build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """FastAPI 資料庫 Session 依賴注入。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
