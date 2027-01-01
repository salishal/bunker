"""JSON API игровых действий. Все проверки прав и состояний выполняются на сервере."""
from flask import Blueprint, jsonify, request, session, url_for

from realtime import (
    broadcast_room_state,
    emit_room_event,
    emit_state_to_user,
)
from services import (
    auth_service,
    game_service,
    modifier_service,
    questionnaire_service,
    room_service,
    state_service,
)
from services.access import normalize_code
from services.errors import ServiceError

bp = Blueprint("api", __name__, url_prefix="/api/rooms")


@bp.errorhandler(ServiceError)
def handle_service_error(exc: ServiceError):
    return jsonify({"error": exc.message, "code": exc.code}), exc.status


def _current_user_id() -> int:
    user_id = session.get("user_id")
    if not user_id or auth_service.get_user(user_id) is None:
        raise ServiceError("Требуется вход.", 401, "unauthorized")
    return user_id


def _json_body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@bp.get("/<room_code>/state")
def get_state(room_code):
    user_id = _current_user_id()
    return jsonify(state_service.build_room_state(room_code, user_id))


@bp.post("/<room_code>/start")
def start_game(room_code):
    user_id = _current_user_id()
    room = game_service.start_game(room_code, user_id)
    code = room["code"]
    broadcast_room_state(code)
    emit_room_event(code, "game_started", {"room_code": code})
    return jsonify(
        {
            "ok": True,
            "redirect": url_for("pages.game_page", room_code=code),
            "state": state_service.build_room_state(code, user_id),
        }
    )


@bp.post("/<room_code>/reveal")
def reveal_trait(room_code):
    user_id = _current_user_id()
    data = _json_body()
    # Идентификатор игрока берётся только из сессии; поля из тела запроса игнорируются.
    result = game_service.reveal_trait(room_code, user_id, data.get("trait"))
    code = normalize_code(room_code)
    if result["changed"]:
        broadcast_room_state(code)
        emit_room_event(
            code,
            "trait_revealed",
            {
                "room_code": code,
                "participant_id": result["participant_id"],
                "trait": result["trait"],
                "value": result["value"],
            },
        )
    return jsonify(
        {
            "ok": True,
            "changed": result["changed"],
            "state": state_service.build_room_state(code, user_id),
        }
    )


@bp.post("/<room_code>/eliminate")
def eliminate_participant(room_code):
    user_id = _current_user_id()
    data = _json_body()
    result = game_service.eliminate_participant(
        room_code, user_id, data.get("participant_id")
    )
    code = normalize_code(room_code)
    broadcast_room_state(code)
    emit_room_event(
        code,
        "player_eliminated",
        {"room_code": code, **result},
    )
    return jsonify(
        {
            "ok": True,
            "eliminated": result,
            "state": state_service.build_room_state(code, user_id),
        }
    )


@bp.post("/<room_code>/traits/edit")
def edit_trait(room_code):
    user_id = _current_user_id()
    data = _json_body()
    result = game_service.edit_trait(
        room_code,
        user_id,
        data.get("participant_id"),
        data.get("trait"),
        data.get("value"),
    )
    code = normalize_code(room_code)
    if result["changed"]:
        broadcast_room_state(code)
        # Событие не содержит значение: оно может быть скрытым. Новое значение
        # каждый участник получит в своём персональном room_state по правилам видимости.
        emit_room_event(
            code,
            "trait_edited",
            {
                "room_code": code,
                "participant_id": result["participant_id"],
                "trait": result["trait"],
            },
        )
    return jsonify(
        {
            "ok": True,
            "changed": result["changed"],
            "state": state_service.build_room_state(code, user_id),
        }
    )


@bp.post("/<room_code>/modifiers/<int:modifier_id>/press")
def press_modifier(room_code, modifier_id):
    user_id = _current_user_id()
    data = _json_body()
    result = modifier_service.press_modifier(
        room_code,
        user_id,
        modifier_id,
        data.get("target_participant_id"),
        data.get("trait"),
    )
    code = normalize_code(room_code)
    state = state_service.build_room_state(code, user_id)
    if result["changed"]:
        if result.get("broadcast_state"):
            # Эффект меняет характеристики (возможно, другого игрока) — рассылаем
            # каждому участнику его актуальное состояние с учётом правил видимости.
            broadcast_room_state(code)
        else:
            # Для обычных модификаторов состояние с флагом «использован» нужно только владельцу.
            emit_state_to_user(code, user_id, state)
        event_payload = {
            "room_code": code,
            "participant_id": result["participant_id"],
            "participant_name": result["participant_name"],
            "modifier_id": result["modifier_id"],
            "slot": result["slot"],
            "modifier_name": result["text"],
            "description": result["description"],
            "effect": result["effect"],
        }
        if result.get("target_name"):
            event_payload["target_participant_id"] = result["target_participant_id"]
            event_payload["target_name"] = result["target_name"]
        if result.get("trait_name"):
            event_payload["trait"] = result.get("trait")
            event_payload["trait_name"] = result["trait_name"]
        emit_room_event(code, "modifier_pressed", event_payload)
    return jsonify(
        {
            "ok": True,
            "changed": result["changed"],
            "modifier": {
                "id": result["modifier_id"],
                "participant_id": result["participant_id"],
                "participant_name": result["participant_name"],
                "slot": result["slot"],
                "name": result["text"],
                "text": result["text"],
                "description": result["description"],
                "effect": result["effect"],
                "target_participant_id": result.get("target_participant_id"),
                "target_name": result.get("target_name"),
                "trait": result.get("trait"),
                "trait_name": result.get("trait_name"),
                "used": True,
            },
            "state": state,
        }
    )


@bp.post("/<room_code>/finish")
def finish_game(room_code):
    user_id = _current_user_id()
    room = game_service.finish_game(room_code, user_id)
    code = room["code"]
    broadcast_room_state(code)
    emit_room_event(code, "game_finished", {"room_code": code})
    return jsonify(
        {
            "ok": True,
            "redirect": url_for("pages.results_page", room_code=code),
            "state": state_service.build_room_state(code, user_id),
        }
    )


@bp.post("/<room_code>/leave")
def leave_room(room_code):
    user_id = _current_user_id()
    result = room_service.leave_room(room_code, user_id)
    code = result["room_code"]
    if result["closed"]:
        emit_room_event(code, "room_closed", {"room_code": code, "reason": "host_closed"})
    else:
        broadcast_room_state(code)
        emit_room_event(
            code,
            "player_left",
            {"room_code": code, "participant_id": result["participant_id"]},
        )
    return jsonify({"ok": True, "closed": result["closed"], "redirect": url_for("pages.main_page")})


@bp.post("/<room_code>/answers")
def set_answer(room_code):
    user_id = _current_user_id()
    data = _json_body()
    result = questionnaire_service.set_answer(
        room_code, user_id, data.get("question_index"), data.get("answer")
    )
    code = result["room_code"]
    broadcast_room_state(code)
    emit_room_event(
        code,
        "answers_updated",
        {
            "room_code": code,
            "question_index": result["question_index"],
            "answer": result["answer"],
        },
    )
    return jsonify({"ok": True, "state": state_service.build_room_state(code, user_id)})


@bp.post("/<room_code>/calculate")
def calculate_result(room_code):
    user_id = _current_user_id()
    result = questionnaire_service.calculate_result(room_code, user_id)
    code = normalize_code(room_code)
    broadcast_room_state(code)
    emit_room_event(code, "result_calculated", {"room_code": code, "result": result})
    return jsonify(
        {
            "ok": True,
            "result": result,
            "state": state_service.build_room_state(code, user_id),
        }
    )
