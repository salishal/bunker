"""Формирование состояния комнаты для конкретного пользователя.

Главное правило безопасности: чужие нераскрытые характеристики никогда не
попадают в сериализованное состояние (value = None). Собственные значения
(включая ещё не открытые) видит только владелец персонажа.
"""
from datetime import datetime

from flask import current_app

from database import get_db
from game_content import CHARACTERISTICS, FINAL_QUESTIONS, TRAIT_LABELS, TRAIT_ORDER
from services.access import normalize_code
from services.errors import ServiceError
from services.questionnaire_service import FAILURE_MESSAGE, SUCCESS_MESSAGE


def format_date_ru(value):
    if not value:
        return ""
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        return str(value)


def _trait_meta_keys(conn, room_id: int, room_status: str) -> list:
    """Порядок столбцов: сначала TRAIT_ORDER, затем остальные ключи конфигурации и БД."""
    config_keys = list(CHARACTERISTICS.keys()) if isinstance(CHARACTERISTICS, dict) else []
    db_keys = []
    if room_status in ("PLAYING", "FINISHED"):
        rows = conn.execute(
            """
            SELECT DISTINCT ct.trait_key FROM character_traits ct
            JOIN participants p ON p.id = ct.participant_id
            WHERE p.room_id = ?
            """,
            (room_id,),
        ).fetchall()
        db_keys = [row["trait_key"] for row in rows]

    available = set(config_keys) | set(db_keys)
    ordered = []
    preferred = TRAIT_ORDER if isinstance(TRAIT_ORDER, (list, tuple)) else []
    for key in preferred:
        if key in available and key not in ordered:
            ordered.append(key)
    for key in config_keys:
        if key not in ordered:
            ordered.append(key)
    for key in db_keys:
        if key not in ordered:
            ordered.append(key)
    return ordered


def build_room_state(raw_code: str, viewer_id: int) -> dict:
    code = normalize_code(raw_code)
    with get_db() as conn:
        room = conn.execute("SELECT * FROM rooms WHERE code = ?", (code,)).fetchone()
        if room is None:
            raise ServiceError("Комната не найдена.", 404, "room_not_found")

        viewer = conn.execute(
            """
            SELECT p.*, u.name AS user_name
            FROM participants p JOIN users u ON u.id = p.user_id
            WHERE p.room_id = ? AND p.user_id = ?
            """,
            (room["id"], viewer_id),
        ).fetchone()
        if viewer is None:
            raise ServiceError("Вы не являетесь участником этой комнаты.", 403, "not_participant")

        participant_rows = conn.execute(
            """
            SELECT p.*, u.name AS user_name
            FROM participants p JOIN users u ON u.id = p.user_id
            WHERE p.room_id = ?
            ORDER BY p.id
            """,
            (room["id"],),
        ).fetchall()

        trait_keys = _trait_meta_keys(conn, room["id"], room["status"])
        traits_meta = [
            {"key": key, "label": TRAIT_LABELS.get(key, key)} for key in trait_keys
        ]

        participants = []
        remaining_count = 0
        game_started = room["status"] in ("PLAYING", "FINISHED")
        is_host_viewer = viewer_id == room["host_id"]
        # Списки допустимых значений нужны только ведущему для редактирования таблицы.
        trait_options = {}
        if is_host_viewer and room["status"] == "PLAYING":
            for key in trait_keys:
                pool = CHARACTERISTICS.get(key)
                if isinstance(pool, (list, tuple)):
                    trait_options[key] = [str(v) for v in pool if str(v).strip()]
        for p in participant_rows:
            is_self = p["id"] == viewer["id"]
            if p["status"] == "ACTIVE":
                remaining_count += 1

            traits = {}
            if game_started:
                trows = conn.execute(
                    "SELECT trait_key, value, is_revealed FROM character_traits WHERE participant_id = ?",
                    (p["id"],),
                ).fetchall()
                tmap = {row["trait_key"]: row for row in trows}
                for key in trait_keys:
                    tr = tmap.get(key)
                    if tr is None:
                        traits[key] = {"revealed": False, "value": None}
                        continue
                    revealed = bool(tr["is_revealed"])
                    if revealed or is_self:
                        traits[key] = {"revealed": revealed, "value": tr["value"]}
                    else:
                        # Чужое закрытое значение не передаётся клиенту вообще.
                        traits[key] = {"revealed": False, "value": None}

            # Модификаторы передаются только их владельцу.
            modifiers = []
            if is_self and game_started:
                mrows = conn.execute(
                    """
                    SELECT id, slot, text, description, effect, is_used, used_at
                    FROM character_modifiers
                    WHERE participant_id = ?
                    ORDER BY slot, id
                    """,
                    (p["id"],),
                ).fetchall()
                modifiers = [
                    {
                        "id": row["id"],
                        "slot": row["slot"],
                        "text": row["text"],
                        "description": row["description"],
                        "effect": row["effect"] or "",
                        "used": bool(row["is_used"]),
                        "used_at": row["used_at"],
                    }
                    for row in mrows
                ]

            participants.append(
                {
                    "id": p["id"],
                    "name": p["user_name"],
                    "is_host": p["user_id"] == room["host_id"],
                    "role": p["role"],
                    "status": p["status"],
                    "joined_at": p["joined_at"],
                    "eliminated_at": p["eliminated_at"],
                    "traits": traits,
                    "modifiers": modifiers,
                }
            )

        questionnaire = None
        if room["status"] == "FINISHED":
            threshold = int(current_app.config["PASS_SCORE_THRESHOLD"])
            total = len(FINAL_QUESTIONS)
            answer_rows = conn.execute(
                "SELECT question_index, answer FROM questionnaire_answers WHERE room_id = ?",
                (room["id"],),
            ).fetchall()
            answers = {row["question_index"]: row["answer"] for row in answer_rows}
            questions = [
                {"index": idx, "text": text, "answer": answers.get(idx)}
                for idx, text in enumerate(FINAL_QUESTIONS)
            ]
            result = None
            if room["calculated_at"] is not None:
                success = bool(room["result_success"])
                result = {
                    "success": success,
                    "positive": room["result_positive"],
                    "negative": room["result_negative"],
                    "message": SUCCESS_MESSAGE if success else FAILURE_MESSAGE,
                    "calculated_at": room["calculated_at"],
                    "threshold": threshold,
                    "max_score": total,
                }
            questionnaire = {
                "questions": questions,
                "answers_count": sum(
                    1 for q in questions if q["answer"] in ("yes", "no")
                ),
                "total": total,
                "all_answered": all(q["answer"] in ("yes", "no") for q in questions),
                "is_host": is_host_viewer,
                "can_edit": is_host_viewer and result is None,
                "result": result,
                "threshold": threshold,
                "max_score": total,
            }

        return {
            "room": {
                "code": room["code"],
                "name": room["name"],
                "status": room["status"],
                "scenario": room["scenario"],
                "survival_date": room["survival_date"],
                "survival_date_display": format_date_ru(room["survival_date"]),
                "created_at": room["created_at"],
                "started_at": room["started_at"],
                "finished_at": room["finished_at"],
                "participants_count": len(participants),
                "remaining_count": remaining_count,
            },
            "me": {
                "user_id": viewer_id,
                "participant_id": viewer["id"],
                "name": viewer["user_name"],
                "is_host": viewer_id == room["host_id"],
                "role": viewer["role"],
                "status": viewer["status"],
            },
            "participants": participants,
            "traits_meta": traits_meta,
            "trait_options": trait_options,
            "questionnaire": questionnaire,
            "config": {
                "min_players_to_start": int(current_app.config["MIN_PLAYERS_TO_START"]),
                "pass_score_threshold": int(current_app.config["PASS_SCORE_THRESHOLD"]),
                "max_name_length": int(current_app.config["MAX_NAME_LENGTH"]),
            },
        }
