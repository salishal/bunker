"""Обработчики Socket.IO: подписка на комнату и получение актуального состояния."""
from flask import session
from flask_socketio import emit, join_room

from extensions import socketio
from services import auth_service
from services.errors import ServiceError
from services.state_service import build_room_state


@socketio.on("connect")
def handle_connect(auth=None):
    user_id = session.get("user_id")
    if not user_id:
        return False
    if auth_service.get_user(user_id) is None:
        return False
    return True


@socketio.on("disconnect")
def handle_disconnect(reason=None):
    # Клиент при переподключении заново отправит subscribe_room и получит актуальное состояние.
    return None


@socketio.on("subscribe_room")
def handle_subscribe_room(data=None):
    user_id = session.get("user_id")
    if not user_id:
        emit("error", {"message": "Требуется вход.", "code": "unauthorized"})
        return
    if not isinstance(data, dict):
        emit("error", {"message": "Некорректный запрос.", "code": "bad_request"})
        return
    room_code = data.get("room_code")
    try:
        state = build_room_state(room_code, user_id)
    except ServiceError as exc:
        emit("error", {"message": exc.message, "code": exc.code})
        return

    actual_code = state["room"]["code"]
    # Подписка только после проверки, что пользователь — участник этой комнаты.
    join_room(f"room:{actual_code}")
    join_room(f"room_user:{actual_code}:{user_id}")
    emit("room_state", state)
