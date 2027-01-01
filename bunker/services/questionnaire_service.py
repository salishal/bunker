"""Финальный опросник и расчёт результата выживания бункера."""
from flask import current_app

from database import get_db
from game_content import FINAL_QUESTIONS
from services.access import get_room, normalize_code, require_host
from services.common import now_iso
from services.errors import ServiceError

SUCCESS_MESSAGE = "Бункер смог пережить катастрофу. Выжившие успешно продержались до установленной даты."
FAILURE_MESSAGE = "Бункер не смог пережить катастрофу. Условия оказались недостаточными для выживания."


def set_answer(raw_code: str, user_id: int, question_index, answer) -> dict:
    if isinstance(question_index, bool) or not isinstance(question_index, int):
        raise ServiceError("Некорректный номер вопроса.", 400, "invalid_question")
    if question_index < 0 or question_index >= len(FINAL_QUESTIONS):
        raise ServiceError("Вопрос не найден.", 400, "invalid_question")
    if answer not in ("yes", "no"):
        raise ServiceError("Ответ должен быть 'yes' или 'no'.", 400, "invalid_answer")
    code = normalize_code(raw_code)
    with get_db() as conn:
        room = get_room(conn, code)
        require_host(room, user_id)
        if room["status"] != "FINISHED":
            raise ServiceError(
                "Опросник доступен только после завершения игры.", 409, "not_finished"
            )
        if room["calculated_at"]:
            raise ServiceError(
                "Результат уже рассчитан, изменять ответы нельзя.", 409, "already_calculated"
            )
        conn.execute(
            """
            INSERT INTO questionnaire_answers (room_id, question_index, answer, updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(room_id, question_index) DO UPDATE SET
                answer = excluded.answer,
                updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
            """,
            (room["id"], question_index, answer, user_id, now_iso()),
        )
        return {"question_index": question_index, "answer": answer, "room_code": room["code"]}


def calculate_result(raw_code: str, user_id: int) -> dict:
    code = normalize_code(raw_code)
    with get_db() as conn:
        room = get_room(conn, code)
        require_host(room, user_id)
        if room["status"] != "FINISHED":
            raise ServiceError(
                "Расчёт доступен только после завершения игры.", 409, "not_finished"
            )
        if room["calculated_at"]:
            return _result_dict(room, already_calculated=True)

        rows = conn.execute(
            "SELECT question_index, answer FROM questionnaire_answers WHERE room_id = ?",
            (room["id"],),
        ).fetchall()
        answers = {row["question_index"]: row["answer"] for row in rows}
        total = len(FINAL_QUESTIONS)
        missing = [i for i in range(total) if answers.get(i) not in ("yes", "no")]
        if missing:
            raise ServiceError(
                f"Ответьте на все вопросы. Осталось без ответа: {len(missing)}.",
                400,
                "incomplete_answers",
            )
        positive = sum(1 for i in range(total) if answers.get(i) == "yes")
        negative = total - positive
        threshold = int(current_app.config["PASS_SCORE_THRESHOLD"])
        success = positive >= threshold
        calculated_at = now_iso()
        conn.execute(
            """
            UPDATE rooms
            SET result_positive = ?, result_negative = ?, result_success = ?, calculated_at = ?
            WHERE id = ?
            """,
            (positive, negative, 1 if success else 0, calculated_at, room["id"]),
        )
        updated = conn.execute("SELECT * FROM rooms WHERE id = ?", (room["id"],)).fetchone()
        return _result_dict(updated)


def _result_dict(room, already_calculated: bool = False) -> dict:
    success = bool(room["result_success"])
    return {
        "success": success,
        "positive": room["result_positive"],
        "negative": room["result_negative"],
        "message": SUCCESS_MESSAGE if success else FAILURE_MESSAGE,
        "calculated_at": room["calculated_at"],
        "threshold": int(current_app.config["PASS_SCORE_THRESHOLD"]),
        "max_score": len(FINAL_QUESTIONS),
        "already_calculated": already_calculated,
    }
