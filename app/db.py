from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from app.config import settings

connect_args = (
    {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
)
engine = create_engine(settings.database_url, connect_args=connect_args, future=True)

if settings.database_url.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


# Safe additive columns introduced across milestones so existing SQLite DBs upgrade smoothly.
_ADDITIVE_COLUMNS = [
    ("ai_decisions", "regime", "VARCHAR(32)"),
    ("orders", "target_price", "FLOAT"),
    ("positions", "target_price", "FLOAT"),
    ("trades", "exit_reason", "VARCHAR(64)"),
]


def _apply_additive_migrations(target_engine) -> None:
    insp = inspect(target_engine)
    tables = set(insp.get_table_names())
    with target_engine.begin() as conn:
        for table, column, col_type in _ADDITIVE_COLUMNS:
            if table not in tables:
                continue
            existing = {c["name"] for c in insp.get_columns(table)}
            if column not in existing:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}"))


def init_db() -> None:
    from app import models  # noqa: F401
    Base.metadata.create_all(bind=engine)
    _apply_additive_migrations(engine)
