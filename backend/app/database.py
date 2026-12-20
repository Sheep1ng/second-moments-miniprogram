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
        cursor.execute("PRAGMA busy_timeout=5000")
        is_memory_database = (
            DATABASE_URL in {"sqlite:", "sqlite://"}
            or ":memory:" in DATABASE_URL
        )
        if not is_memory_database:
            cursor.execute("PRAGMA journal_mode=WAL")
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
        is_partial = bool(index[4]) if len(index) > 4 else False
        if not is_unique or is_partial:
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
                    account_type VARCHAR(16) NOT NULL DEFAULT 'human'
                        CHECK (account_type IN ('human', 'ai')),
                    ai_enabled BOOLEAN NOT NULL DEFAULT 1,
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
                    account_type,
                    ai_enabled,
                    created_at
                )
                SELECT
                    id,
                    phone,
                    nickname,
                    nickname_normalized,
                    avatar_url,
                    'human',
                    1,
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


def _migrate_sqlite_users_ai_fields() -> None:
    """Add account type and AI preference columns to an existing SQLite DB."""
    if engine.dialect.name != "sqlite":
        return

    with engine.begin() as connection:
        table_exists = connection.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users'"
        ).first()
        if table_exists is None:
            return

        columns = {
            str(row[1])
            for row in connection.exec_driver_sql(
                "PRAGMA table_info('users')"
            ).fetchall()
        }
        additions = (
            (
                "account_type",
                "ALTER TABLE users ADD COLUMN account_type VARCHAR(16) "
                "NOT NULL DEFAULT 'human' "
                "CHECK (account_type IN ('human', 'ai'))",
            ),
            (
                "ai_enabled",
                "ALTER TABLE users ADD COLUMN ai_enabled BOOLEAN "
                "NOT NULL DEFAULT 1",
            ),
        )
        for column_name, statement in additions:
            if column_name not in columns:
                connection.exec_driver_sql(statement)


def _migrate_sqlite_comments_phase2() -> None:
    """Add comment threading and AI metadata columns to an existing SQLite DB."""
    if engine.dialect.name != "sqlite":
        return

    with engine.begin() as connection:
        table_exists = connection.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'comments'"
        ).first()
        if table_exists is None:
            return

        columns = {
            str(row[1])
            for row in connection.exec_driver_sql(
                "PRAGMA table_info('comments')"
            ).fetchall()
        }
        additions = (
            (
                "parent_comment_id",
                "ALTER TABLE comments ADD COLUMN parent_comment_id INTEGER "
                "REFERENCES comments (id) ON DELETE CASCADE",
            ),
            (
                "group_key",
                "ALTER TABLE comments ADD COLUMN group_key VARCHAR(255)",
            ),
            (
                "part_index",
                "ALTER TABLE comments ADD COLUMN part_index INTEGER NOT NULL DEFAULT 0",
            ),
            (
                "reply_to_user_id",
                "ALTER TABLE comments ADD COLUMN reply_to_user_id INTEGER "
                "REFERENCES users (id) ON DELETE SET NULL",
            ),
            (
                "source",
                "ALTER TABLE comments ADD COLUMN source VARCHAR(16) NOT NULL "
                "DEFAULT 'human' CHECK (source IN ('human', 'ai'))",
            ),
            (
                "is_read",
                "ALTER TABLE comments ADD COLUMN is_read BOOLEAN NOT NULL DEFAULT 0",
            ),
        )
        for column_name, statement in additions:
            if column_name not in columns:
                connection.exec_driver_sql(statement)

        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_comments_parent_comment_id "
            "ON comments (parent_comment_id)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_comments_reply_to_user_id "
            "ON comments (reply_to_user_id)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_comments_group_key "
            "ON comments (group_key)"
        )


def _migrate_sqlite_ai_nickname_index() -> None:
    """Allow display-name reuse across posts while keeping a lookup index."""
    if engine.dialect.name != "sqlite":
        return

    with engine.begin() as connection:
        table_exists = connection.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users'"
        ).first()
        if table_exists is None:
            return
        connection.exec_driver_sql(
            "DROP INDEX IF EXISTS uq_users_ai_nickname_normalized"
        )
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS "
            "ix_users_ai_nickname_normalized "
            "ON users (nickname_normalized) "
            "WHERE account_type = 'ai'"
        )


def _migrate_sqlite_ai_engagement_planning_fields() -> None:
    """Add optional model-planning fields to existing engagement jobs."""
    if engine.dialect.name != "sqlite":
        return

    with engine.begin() as connection:
        table_exists = connection.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'ai_engagement_jobs'"
        ).first()
        if table_exists is None:
            return
        columns = {
            str(row[1])
            for row in connection.exec_driver_sql(
                "PRAGMA table_info('ai_engagement_jobs')"
            ).fetchall()
        }
        additions = (
            ("content_brief", "ALTER TABLE ai_engagement_jobs ADD COLUMN content_brief TEXT"),
            (
                "audience_role",
                "ALTER TABLE ai_engagement_jobs ADD COLUMN audience_role VARCHAR(16)",
            ),
            (
                "comment_group_key",
                "ALTER TABLE ai_engagement_jobs ADD COLUMN comment_group_key VARCHAR(255)",
            ),
            (
                "part_index",
                "ALTER TABLE ai_engagement_jobs ADD COLUMN part_index INTEGER NOT NULL DEFAULT 0",
            ),
            (
                "part_count",
                "ALTER TABLE ai_engagement_jobs ADD COLUMN part_count INTEGER NOT NULL DEFAULT 1",
            ),
        )
        for column_name, statement in additions:
            if column_name not in columns:
                connection.exec_driver_sql(statement)
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS "
            "ix_ai_engagement_jobs_comment_group_key "
            "ON ai_engagement_jobs (comment_group_key)"
        )


def init_db() -> None:
    from . import models  # noqa: F401
    from .ai_residents import seed_ai_residents
    from .storage_cleanup import backfill_generated_persona_sources

    _migrate_sqlite_users_nickname_uniqueness()
    _migrate_sqlite_users_ai_fields()
    _migrate_sqlite_comments_phase2()
    _migrate_sqlite_ai_engagement_planning_fields()
    Base.metadata.create_all(bind=engine)
    _migrate_sqlite_ai_nickname_index()

    with Session(bind=engine) as db:
        seed_ai_residents(db)
        backfill_generated_persona_sources(db)
        db.commit()
