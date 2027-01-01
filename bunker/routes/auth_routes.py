"""Маршруты входа/выхода/переименования (расширение существующей системы по имени)."""
from flask import Blueprint, jsonify, request, session

from realtime import broadcast_room_state
from services import auth_service, room_service
from services.errors import ServiceError

bp = Blueprint("auth_api", __name__, url_prefix="/api/auth")


@bp.errorhandler(ServiceError)
def handle_service_error(exc: ServiceError):
    return jsonify({"error": exc.message, "code": exc.code}), exc.status


@bp.post("/login")
def login():
    data = request.get_json(silent=True)
    name = data.get("name") if isinstance(data, dict) else None
    user = auth_service.login_or_register(name)
    session.permanent = True
    session["user_id"] = user["id"]
    return jsonify({"user": user})


@bp.get("/me")
def me():
    user_id = session.get("user_id")
    user = auth_service.get_user(user_id) if user_id else None
    return jsonify({"user": user})


@bp.post("/name")
def rename():
    user_id = session.get("user_id")
    if not user_id or auth_service.get_user(user_id) is None:
        raise ServiceError("Требуется вход.", 401, "unauthorized")
    data = request.get_json(silent=True)
    name = data.get("name") if isinstance(data, dict) else None
    user = auth_service.rename_user(user_id, name)
    # Обновляем имя во всех комнатах, где пользователь уже участвует.
    for code in room_service.get_active_room_codes_for_user(user_id):
        broadcast_room_state(code)
    return jsonify({"user": user})


@bp.post("/logout")
def logout():
    session.clear()
    return jsonify({"ok": True})
