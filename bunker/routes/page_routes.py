"""Страничные маршруты: главная, создание комнаты, приглашение, лобби, игра, результаты."""
from flask import Blueprint, redirect, render_template, request, session, url_for

from realtime import broadcast_room_state
from services import auth_service, room_service
from services.errors import ServiceError
from services.state_service import build_room_state

bp = Blueprint("pages", __name__)


def _current_user():
    user_id = session.get("user_id")
    return auth_service.get_user(user_id) if user_id else None


def _auth_required():
    return render_template("auth_required.html", next_path=request.path), 401


def _error_page(message: str, status: int, title: str = "Ошибка"):
    return render_template("error.html", title=title, message=message), status


def _room_status_or_none(raw_code):
    try:
        room = room_service.get_room_by_code(raw_code)
        return dict(room)
    except ServiceError:
        return None


@bp.get("/")
def main_page():
    user = _current_user()
    active_room = None
    active_room_url = None
    if user:
        room = room_service.get_active_room_for_user(user["id"])
        if room:
            active_room = {
                "code": room["code"],
                "name": room["name"],
                "status": room["status"],
            }
            if room["status"] == "WAITING":
                active_room_url = url_for("pages.lobby_page", room_code=room["code"])
            else:
                active_room_url = url_for("pages.game_page", room_code=room["code"])
    return render_template("main.html", active_room=active_room, active_room_url=active_room_url)


@bp.get("/create")
def create_room():
    user = _current_user()
    if not user:
        return _auth_required()
    room, _created = room_service.create_or_get_room(user["id"])
    if room["status"] == "WAITING":
        return redirect(url_for("pages.lobby_page", room_code=room["code"]))
    if room["status"] == "PLAYING":
        return redirect(url_for("pages.game_page", room_code=room["code"]))
    return redirect(url_for("pages.results_page", room_code=room["code"]))


@bp.get("/join/<room_code>")
def join_room(room_code):
    user = _current_user()
    if not user:
        return _auth_required()
    try:
        room, joined = room_service.join_room_by_code(room_code, user["id"])
    except ServiceError as exc:
        return _error_page(exc.message, exc.status, "Не удалось подключиться")
    code = room["code"]
    if joined:
        broadcast_room_state(code)
    if room["status"] == "WAITING":
        return redirect(url_for("pages.lobby_page", room_code=code))
    if room["status"] == "PLAYING":
        return redirect(url_for("pages.game_page", room_code=code))
    return redirect(url_for("pages.results_page", room_code=code))


@bp.get("/lobby/<room_code>")
def lobby_page(room_code):
    user = _current_user()
    if not user:
        return _auth_required()
    try:
        state = build_room_state(room_code, user["id"])
    except ServiceError as exc:
        room = _room_status_or_none(room_code)
        if exc.code == "not_participant" and room and room["status"] == "WAITING":
            return redirect(url_for("pages.join_room", room_code=room["code"]))
        return _error_page(exc.message, exc.status, "Комната недоступна")

    code = state["room"]["code"]
    status = state["room"]["status"]
    if status == "PLAYING":
        return redirect(url_for("pages.game_page", room_code=code))
    if status == "FINISHED":
        return redirect(url_for("pages.results_page", room_code=code))

    invite_url = url_for("pages.join_room", room_code=code, _external=True)
    return render_template("lobby.html", initial_state=state, invite_url=invite_url)


@bp.get("/game/<room_code>")
def game_page(room_code):
    user = _current_user()
    if not user:
        return _auth_required()
    try:
        state = build_room_state(room_code, user["id"])
    except ServiceError as exc:
        room = _room_status_or_none(room_code)
        if exc.code == "not_participant" and room and room["status"] == "WAITING":
            return redirect(url_for("pages.join_room", room_code=room["code"]))
        return _error_page(exc.message, exc.status, "Игра недоступна")

    code = state["room"]["code"]
    status = state["room"]["status"]
    if status == "WAITING":
        return redirect(url_for("pages.lobby_page", room_code=code))
    if status == "FINISHED":
        return redirect(url_for("pages.results_page", room_code=code))
    return render_template("game.html", initial_state=state)


@bp.get("/results/<room_code>")
def results_page(room_code):
    user = _current_user()
    if not user:
        return _auth_required()
    try:
        state = build_room_state(room_code, user["id"])
    except ServiceError as exc:
        return _error_page(exc.message, exc.status, "Результаты недоступны")

    code = state["room"]["code"]
    status = state["room"]["status"]
    if status == "WAITING":
        return redirect(url_for("pages.lobby_page", room_code=code))
    if status == "PLAYING":
        return redirect(url_for("pages.game_page", room_code=code))
    return render_template("results.html", initial_state=state)
