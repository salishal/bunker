"""Рассылка событий Socket.IO.

Состояние комнаты отправляется каждому участнику персонально (в его комнату
room_user:<code>:<user_id>) — так закрытые характеристики не утекают чужим.
Общие события (старт/финиш/закрытие) уходят в комнату room:<code>.
"""
from database import get_db
from extensions import socketio
from services.errors import ServiceError
from services.room_service import get_room_user_ids
from services.state_service import build_room_state


def broadcast_room_state(room_code: str) -> None:
    with get_db() as conn:
        row = conn.execute("SELECT id FROM rooms WHERE code = ?", (room_code,)).fetchone()
        if row is None:
            return
        user_ids = get_room_user_ids(conn, row["id"])
    for uid in user_ids:
        try:
            state = build_room_state(room_code, uid)
        except ServiceError:
            continue
        socketio.emit("room_state", state, to=f"room_user:{room_code}:{uid}")


def emit_room_event(room_code: str, event: str, payload: dict) -> None:
    socketio.emit(event, payload, to=f"room:{room_code}")


def emit_state_to_user(room_code: str, user_id: int, state: dict = None) -> None:
    """Отправляет состояние только конкретному пользователю (во все его вкладки)."""
    if state is None:
        try:
            state = build_room_state(room_code, user_id)
        except ServiceError:
            return
    socketio.emit("room_state", state, to=f"room_user:{room_code}:{user_id}")


def emit_event_to_user(room_code: str, user_id: int, event: str, payload: dict) -> None:
    socketio.emit(event, payload, to=f"room_user:{room_code}:{user_id}")
