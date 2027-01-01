"""Сервис игровых комнат: создание, вход по приглашению, выход из лобби."""
import secrets

from flask import current_app

from database import get_db
from services.access import (
    find_participant,
    get_room,
    normalize_code,
    require_participant,
)
from services.common import now_iso
from services.errors import ServiceError

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _generate_code(conn) -> str:
    length = current_app.config["ROOM_CODE_LENGTH"]
    for _ in range(100):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))
        exists = conn.execute("SELECT 1 FROM rooms WHERE code = ?", (code,)).fetchone()
        if not exists:
            return code
    raise ServiceError("Не удалось создать уникальный код комнаты. Попробуйте ещё раз.", 500)


def find_active_room(conn, user_id: int):
    """Активная комната пользователя (ожидание или идущая игра), если есть."""
    return conn.execute(
        """
        SELECT r.* FROM rooms r
        JOIN participants p ON p.room_id = r.id
        WHERE p.user_id = ? AND r.status IN ('WAITING', 'PLAYING')
        ORDER BY r.id DESC LIMIT 1
        """,
        (user_id,),
    ).fetchone()


def get_active_room_for_user(user_id: int):
    with get_db() as conn:
        return find_active_room(conn, user_id)


def get_room_by_code(raw_code: str):
    with get_db() as conn:
        return get_room(conn, raw_code)


def create_or_get_room(user_id: int):
    """Создаёт комнату, где пользователь становится ведущим и участником.

    Если у пользователя уже есть активная комната, возвращает её — это защищает
    от случайного создания дублей при обновлении страницы /create.
    """
    with get_db() as conn:
        existing = find_active_room(conn, user_id)
        if existing is not None:
            return existing, False

        code = _generate_code(conn)
        name = f"Бункер #{code}"
        now = now_iso()
        cur = conn.execute(
            """
            INSERT INTO rooms (code, name, host_id, status, created_at)
            VALUES (?, ?, ?, 'WAITING', ?)
            """,
            (code, name, user_id, now),
        )
        room_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO participants (room_id, user_id, role, status, joined_at)
            VALUES (?, ?, 'HOST', 'ACTIVE', ?)
            """,
            (room_id, user_id, now),
        )
        room = conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
        return room, True


def join_room_by_code(raw_code: str, user_id: int):
    """Вступление в комнату по коду приглашения.

    Возвращает (room, joined). Повторный вход того же пользователя не создаёт
    дубль и просто возвращает комнату. В идущую/завершённую игру новых
    участников не пускаем (кроме уже вступивших ранее).
    """
    code = normalize_code(raw_code)
    with get_db() as conn:
        room = get_room(conn, code)
        participant = find_participant(conn, room["id"], user_id)
        if participant is not None:
            return room, False
        if room["status"] == "FINISHED":
            raise ServiceError(
                "Игра уже завершена. Подключиться к ней в качестве нового участника нельзя.",
                403,
                "room_finished",
            )
        if room["status"] != "WAITING":
            raise ServiceError(
                "Игра уже началась. Подключиться можно только к комнате ожидания.",
                403,
                "room_playing",
            )
        conn.execute(
            """
            INSERT INTO participants (room_id, user_id, role, status, joined_at)
            VALUES (?, ?, 'PLAYER', 'ACTIVE', ?)
            """,
            (room["id"], user_id, now_iso()),
        )
        return room, True


def leave_room(raw_code: str, user_id: int) -> dict:
    """Выход из комнаты ожидания. Если уходит ведущий — комната закрывается."""
    code = normalize_code(raw_code)
    with get_db() as conn:
        room = get_room(conn, code)
        participant = require_participant(conn, room, user_id)
        if room["status"] != "WAITING":
            raise ServiceError(
                "Покинуть комнату можно только до начала игры.", 409, "room_not_waiting"
            )
        if participant["role"] == "HOST" or room["host_id"] == user_id:
            conn.execute("DELETE FROM rooms WHERE id = ?", (room["id"],))
            return {"closed": True, "room_code": room["code"]}
        conn.execute("DELETE FROM participants WHERE id = ?", (participant["id"],))
        return {"closed": False, "room_code": room["code"], "participant_id": participant["id"]}


def get_active_room_codes_for_user(user_id: int) -> list:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT r.code FROM rooms r
            JOIN participants p ON p.room_id = r.id
            WHERE p.user_id = ? AND r.status IN ('WAITING', 'PLAYING', 'FINISHED')
            """,
            (user_id,),
        ).fetchall()
        return [row["code"] for row in rows]


def get_room_user_ids(conn, room_id: int) -> list:
    rows = conn.execute(
        "SELECT user_id FROM participants WHERE room_id = ? ORDER BY id", (room_id,)
    ).fetchall()
    return [row["user_id"] for row in rows]
