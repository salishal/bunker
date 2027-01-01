"""Работа с базой данных SQLite: подключение, схема, инициализация."""
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from flask import current_app

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    host_id INTEGER NOT NULL REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'WAITING',
    scenario TEXT,
    survival_date TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    result_positive INTEGER,
    result_negative INTEGER,
    result_success INTEGER,
    calculated_at TEXT
);

CREATE TABLE IF NOT EXISTS participants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    role TEXT NOT NULL DEFAULT 'PLAYER',
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    joined_at TEXT NOT NULL,
    eliminated_at TEXT,
    UNIQUE(room_id, user_id)
);

CREATE TABLE IF NOT EXISTS character_traits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    participant_id INTEGER NOT NULL REFERENCES participants(id) ON DELETE CASCADE,
    trait_key TEXT NOT NULL,
    value TEXT NOT NULL,
    is_revealed INTEGER NOT NULL DEFAULT 0,
    revealed_at TEXT,
    UNIQUE(participant_id, trait_key)
);

CREATE TABLE IF NOT EXISTS character_modifiers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    participant_id INTEGER NOT NULL REFERENCES participants(id) ON DELETE CASCADE,
    slot INTEGER NOT NULL,
    text TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    effect TEXT NOT NULL DEFAULT '',
    is_used INTEGER NOT NULL DEFAULT 0,
    used_at TEXT,
    UNIQUE(participant_id, slot)
);

CREATE TABLE IF NOT EXISTS questionnaire_answers (
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    question_index INTEGER NOT NULL,
    answer TEXT NOT NULL,
    updated_by INTEGER REFERENCES users(id),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (room_id, question_index)
);

CREATE INDEX IF NOT EXISTS idx_participants_room ON participants(room_id);
CREATE INDEX IF NOT EXISTS idx_participants_user ON participants(user_id);
CREATE INDEX IF NOT EXISTS idx_traits_participant ON character_traits(participant_id);
CREATE INDEX IF NOT EXISTS idx_modifiers_participant ON character_modifiers(participant_id);
"""


def _connect(db_path: str) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def get_db():
    """Соединение с БД на время операции с автоматическим commit/rollback."""
    db_path = current_app.config["DATABASE_PATH"]
    conn = _connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db(db_path: str) -> None:
    """Создаёт файл БД и таблицы, если их ещё нет, и применяет простые миграции."""
    conn = _connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        # Миграции для БД, созданных до появления описаний и эффектов модификаторов.
        _ensure_column(conn, "character_modifiers", "description", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "character_modifiers", "effect", "TEXT NOT NULL DEFAULT ''")
        conn.commit()
    finally:
        conn.close()
