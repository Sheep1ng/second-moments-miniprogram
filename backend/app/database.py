from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BACKEND_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

DATABASE_URL = os.getenv(
    "COMMUNITY_DATABASE_URL",
    f"sqlite:///{(DATA_DIR / 'community.db').as_posix()}",
)

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args)


if DATABASE_URL.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


class Base(DeclarativeBase):
    pass


SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    expire_on_commit=False,
)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _sqlite_users_needs_nickname_migration(connection) -> bool:
    users_table = connection.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users'"
    ).first()
    if users_table is None:
        return False

    indexes = connection.exec_driver_sql("PRAGMA index_list('users')").fetchall()
    for index in indexes:
        # PRAGMA index_list columns: seq, name, unique, origin, partial.
        index_name = str(index[1])
        is_unique = bool(index[2])
        if not is_unique:
            continue
        escaped_name = index_name.replace('"', '""')
        columns = [
            row[2]
            for row in connection.exec_driver_sql(
                f'PRAGMA index_info("{escaped_name}")'
            ).fetchall()
        ]
        if columns in (["nickname"], ["nickname_normalized"]):
            return True
    return False


def _migrate_sqlite_users_nickname_uniqueness() -> None:
    """Rebuild legacy SQLite users tables that still enforce unique nicknames."""
    if engine.dialect.name != "sqlite":
        return

    with engine.connect() as connection:
        if not _sqlite_users_needs_nickname_migration(connection):
            return

    raw_connection = engine.raw_connection()
    try:
        cursor = raw_connection.cursor()
        cursor.execute("PRAGMA foreign_keys")
        foreign_keys_enabled = bool(cursor.fetchone()[0])
        cursor.execute("PRAGMA foreign_keys=OFF")
        try:
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("DROP TABLE IF EXISTS users_new")
            cursor.execute(
                """
                CREATE TABLE users_new (
                    id INTEGER NOT NULL,
                    phone VARCHAR(255) NOT NULL,
                    nickname VARCHAR(16) NOT NULL,
                    nickname_normalized VARCHAR(255) NOT NULL,
                    avatar_url VARCHAR(255) NOT NULL
                        DEFAULT '/assets/icons/default-avatar.png',
                    created_at BIGINT NOT NULL,
                    PRIMARY KEY (id)
                )
                """
            )
            cursor.execute(
                """
                INSERT INTO users_new (
                    id,
                    phone,
                    nickname,
                    nickname_normalized,
                    avatar_url,
                    created_at
                )
                SELECT
                    id,
                    phone,
                    nickname,
                    nickname_normalized,
                    avatar_url,
                    created_at
                FROM users
                """
            )
            cursor.execute("DROP TABLE users")
            cursor.execute("ALTER TABLE users_new RENAME TO users")
            cursor.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_phone ON users (phone)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS ix_users_nickname_normalized "
                "ON users (nickname_normalized)"
            )
            raw_connection.commit()
        except Exception:
            raw_connection.rollback()
            raise
        finally:
            cursor.execute(
                f"PRAGMA foreign_keys={'ON' if foreign_keys_enabled else 'OFF'}"
            )
            cursor.close()
    finally:
        raw_connection.close()


def init_db() -> None:
    from . import models  # noqa: F401

    _migrate_sqlite_users_nickname_uniqueness()
    Base.metadata.create_all(bind=engine)
