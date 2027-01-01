"""Сервис пользователей: вход по имени (существующая упрощённая система) и переименование."""
import sqlite3

from flask import current_app

from database import get_db
from services.common import now_iso
from services.errors import ServiceError


def normalize_name(raw) -> str:
    if not isinstance(raw, str):
        raise ServiceError("Некорректное имя.", 400, "invalid_name")
    name = raw.strip()
    max_len = current_app.config["MAX_NAME_LENGTH"]
    if not name:
        raise ServiceError("Имя не может быть пустым.", 400, "invalid_name")
    if len(name) > max_len:
        raise ServiceError(f"Имя не должно быть длиннее {max_len} символов.", 400, "invalid_name")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise ServiceError("Имя содержит недопустимые символы.", 400, "invalid_name")
    return name


def _public_user(row) -> dict:
    return {"id": row["id"], "name": row["name"]}


def get_user(user_id):
    if not user_id:
        return None
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _public_user(row) if row else None


def login_or_register(raw_name) -> dict:
    """Вход по имени: если пользователь с таким именем уже есть — входим в него, иначе создаём."""
    name = normalize_name(raw_name)
    name_key = name.casefold()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE name_key = ?", (name_key,)).fetchone()
        if row:
            return _public_user(row)
        try:
            cur = conn.execute(
                "INSERT INTO users (name, name_key, created_at) VALUES (?, ?, ?)",
                (name, name_key, now_iso()),
            )
            return {"id": cur.lastrowid, "name": name}
        except sqlite3.IntegrityError:
            # Параллельный вход с тем же именем — берём уже созданную запись.
            row = conn.execute("SELECT * FROM users WHERE name_key = ?", (name_key,)).fetchone()
            if row:
                return _public_user(row)
            raise


def rename_user(user_id: int, raw_name) -> dict:
    name = normalize_name(raw_name)
    name_key = name.casefold()
    with get_db() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None:
            raise ServiceError("Требуется вход.", 401, "unauthorized")
        conflict = conn.execute(
            "SELECT id FROM users WHERE name_key = ? AND id <> ?", (name_key, user_id)
        ).fetchone()
        if conflict:
            raise ServiceError("Это имя уже занято. Выберите другое.", 409, "name_taken")
        if user["name"] != name:
            conn.execute(
                "UPDATE users SET name = ?, name_key = ? WHERE id = ?",
                (name, name_key, user_id),
            )
        return {"id": user_id, "name": name}
