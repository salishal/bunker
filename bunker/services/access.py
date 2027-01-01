"""Проверка кодов комнат, доступов и ролей. Все проверки выполняются на сервере."""
import sqlite3

from services.errors import ServiceError


def normalize_code(raw) -> str:
    if not isinstance(raw, str):
        raise ServiceError("Некорректный код комнаты.", 400, "invalid_code")
    code = raw.strip().upper()
    if not code or len(code) > 32 or not code.isalnum():
        raise ServiceError("Некорректный код комнаты.", 400, "invalid_code")
    return code


def get_room(conn: sqlite3.Connection, raw_code):
    code = normalize_code(raw_code)
    room = conn.execute("SELECT * FROM rooms WHERE code = ?", (code,)).fetchone()
    if room is None:
        raise ServiceError("Комната не найдена.", 404, "room_not_found")
    return room


def find_participant(conn: sqlite3.Connection, room_id: int, user_id: int):
    return conn.execute(
        "SELECT * FROM participants WHERE room_id = ? AND user_id = ?",
        (room_id, user_id),
    ).fetchone()


def require_participant(conn: sqlite3.Connection, room, user_id: int):
    participant = find_participant(conn, room["id"], user_id)
    if participant is None:
        raise ServiceError("Вы не являетесь участником этой комнаты.", 403, "not_participant")
    return participant


def require_host(room, user_id: int):
    if room["host_id"] != user_id:
        raise ServiceError("Действие доступно только ведущему игры.", 403, "host_only")
