from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session, declarative_base, sessionmaker

from app.core.settings import get_settings

logger = logging.getLogger(__name__)


Base = declarative_base()


def _get_database_url() -> str:
    """获取数据库连接 URL，优先使用 DATABASE_URL（PostgreSQL），默认 SQLite"""
    # 优先使用环境变量 DATABASE_URL（PostgreSQL）
    database_url = os.getenv("DATABASE_URL")
    if database_url:
        return database_url

    # 默认使用 SQLite
    settings = get_settings()
    settings.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{settings.sqlite_path.as_posix()}"


engine = create_engine(_get_database_url(), future=True, echo=False)
SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
    future=True,
)


@contextmanager
def session_scope() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db() -> None:
    from app import models  # noqa: F401  # Ensure models are imported before create_all

    Base.metadata.create_all(bind=engine)
    ensure_migrations()


def ensure_migrations() -> None:
    """幂等迁移：给已有表补加批量入库相关字段。
    
    每次启动执行，重复执行不报错。
    """
    inspector = inspect(engine)

    _ensure_columns(
        inspector,
        table_name="documents",
        columns=[
            ("batch_id", "varchar(64) not null default ''"),
            ("source_root", "text not null default ''"),
            ("relative_path", "text not null default ''"),
            ("category_path", "text not null default ''"),
        ],
    )

    _ensure_columns(
        inspector,
        table_name="ingest_jobs",
        columns=[
            ("batch_id", "varchar(64)"),
            ("source_root", "text not null default ''"),
            ("relative_path", "text not null default ''"),
            ("category_path", "text not null default ''"),
        ],
    )

    # 给 batch_id 补索引
    _ensure_index(inspector, table_name="ingest_jobs", column="batch_id")


def _ensure_columns(inspector, table_name: str, columns: list[tuple[str, str]]) -> None:
    """补加表中缺失的列。"""
    if table_name not in inspector.get_table_names():
        return

    existing = {col["name"] for col in inspector.get_columns(table_name)}
    for col_name, col_def in columns:
        if col_name not in existing:
            logger.info("Adding column %s to %s", col_name, table_name)
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}"))


def _ensure_index(inspector, table_name: str, column: str) -> None:
    """补加缺失的索引。"""
    if table_name not in inspector.get_table_names():
        return

    idx_name = f"ix_{table_name}_{column}"
    existing_indices = {i["name"] for i in inspector.get_indexes(table_name)}
    if idx_name not in existing_indices:
        logger.info("Adding index %s on %s.%s", idx_name, table_name, column)
        with engine.begin() as conn:
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table_name} ({column})"))
