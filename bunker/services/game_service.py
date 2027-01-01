"""Игровые действия: старт игры, генерация персонажей, раскрытие, исключение, финиш."""
import random
from datetime import date, timedelta

from flask import current_app

from database import get_db
from game_content import (
    CHARACTERISTICS,
    MODIFIER_OPTIONS,
    MODIFIERS_PER_PLAYER,
    SCENARIOS,
    TRAIT_LABELS,
    TRAITS_ALLOWED_TO_REPEAT,
)
from services.access import get_room, normalize_code, require_host, require_participant
from services.common import now_iso
from services.errors import ServiceError
from services.modifier_service import press_modifier  # noqa: F401  (реэкспорт для совместимости)


def _validate_content() -> list:
    """Проверяет, что пулы характеристик заполнены, и возвращает список (key, values)."""
    if not isinstance(CHARACTERISTICS, dict) or not CHARACTERISTICS:
        raise ServiceError("В game_content.py не настроены характеристики.", 500, "content_error")
    pools = []
    empty = []
    for key, values in CHARACTERISTICS.items():
        if not isinstance(values, (list, tuple)) or len(values) == 0:
            empty.append(str(key))
            continue
        cleaned = [str(v) for v in values if str(v).strip()]
        if not cleaned:
            empty.append(str(key))
            continue
        pools.append((str(key), cleaned))
    if empty:
        raise ServiceError(
            "Не заполнены варианты характеристик: " + ", ".join(empty), 500, "content_error"
        )
    if not isinstance(SCENARIOS, (list, tuple)) or not [s for s in SCENARIOS if str(s).strip()]:
        raise ServiceError("В game_content.py не настроены сценарии.", 500, "content_error")
    return pools


def _modifier_settings():
    """Настройки модификаторов из game_content.py: количество и пары «название + описание»."""
    count = MODIFIERS_PER_PLAYER
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        raise ServiceError(
            "Некорректно настроено количество модификаторов в game_content.py.",
            500,
            "content_error",
        )
    if not isinstance(MODIFIER_OPTIONS, (list, tuple)):
        raise ServiceError(
            "Некорректно настроены модификаторы в game_content.py.",
            500,
            "content_error",
        )
    cleaned_options = []
    seen = set()
    for item in MODIFIER_OPTIONS:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        description = str(item.get("description", "")).strip()
        if not name or not description:
            continue
        key = (name, description)
        if key in seen:
            continue
        seen.add(key)
        effect = str(item.get("effect", "") or "").strip()
        cleaned_options.append(
            {"name": name, "description": description, "effect": effect}
        )
    if not cleaned_options:
        raise ServiceError(
            "В game_content.py не заполнены модификаторы (название и описание).",
            500,
            "content_error",
        )
    return count, cleaned_options


def sync_modifier_names() -> None:
    """Подставляет названия и эффекты уже сохранённым модификаторам по их описанию."""
    try:
        _, options = _modifier_settings()
    except ServiceError:
        return
    by_description = {item["description"]: item for item in options}
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, text, description, effect FROM character_modifiers"
        ).fetchall()
        for row in rows:
            option = by_description.get(row["description"])
            if not option:
                continue
            new_name = option["name"]
            new_effect = option.get("effect", "")
            if row["text"] != new_name or (row["effect"] or "") != new_effect:
                conn.execute(
                    "UPDATE character_modifiers SET text = ?, effect = ? WHERE id = ?",
                    (new_name, new_effect, row["id"]),
                )


def _generate_survival_date() -> date:
    min_years = int(current_app.config["SURVIVAL_MIN_YEARS"])
    max_years = int(current_app.config["SURVIVAL_MAX_YEARS"])
    if max_years < min_years:
        min_years, max_years = max_years, min_years
    days = random.randint(min_years * 365, max_years * 365)
    return date.today() + timedelta(days=days)


def _assignments_are_unique(participants, pools, values_by_participant) -> bool:
    """Дополнительная проверка: нет повторов значений между игроками."""
    for trait_key, _values in pools:
        if trait_key in TRAITS_ALLOWED_TO_REPEAT:
            continue
        seen = set()
        for participant in participants:
            value = values_by_participant[participant["id"]][trait_key]
            if value in seen:
                return False
            seen.add(value)
    return True


def _generate_trait_assignments(participants, pools, unique_mode: bool) -> list:
    """Генерирует значения характеристик для участников.

    При unique_mode=True (участников меньше 6) значения всех характеристик,
    кроме разрешённых к повтору (телосложение), не повторяются у разных игроков.
    Перед возвратом результат проходит дополнительную проверку.
    """
    participant_count = len(participants)
    for _attempt in range(25):
        values_by_participant = {participant["id"]: {} for participant in participants}
        for trait_key, values in pools:
            if unique_mode and trait_key not in TRAITS_ALLOWED_TO_REPEAT:
                unique_values = list(dict.fromkeys(values))
                if len(unique_values) < participant_count:
                    label = TRAIT_LABELS.get(trait_key, trait_key)
                    raise ServiceError(
                        f"Для характеристики «{label}» нужно минимум {participant_count} "
                        f"уникальных значений, а в списке их {len(unique_values)}. "
                        "Дополните список или уменьшите число участников.",
                        400,
                        "not_enough_unique_values",
                    )
                chosen_values = random.sample(unique_values, participant_count)
                for index, participant in enumerate(participants):
                    values_by_participant[participant["id"]][trait_key] = chosen_values[index]
            else:
                for participant in participants:
                    values_by_participant[participant["id"]][trait_key] = random.choice(values)

        if unique_mode and not _assignments_are_unique(participants, pools, values_by_participant):
            continue

        rows = []
        for participant in participants:
            for trait_key, _values in pools:
                rows.append(
                    (
                        participant["id"],
                        trait_key,
                        values_by_participant[participant["id"]][trait_key],
                    )
                )
        return rows
    raise ServiceError(
        "Не удалось сгенерировать таблицу без повторений. Попробуйте ещё раз.",
        500,
        "generation_failed",
    )


def ensure_missing_traits() -> None:
    """Добавляет участникам начатых игр характеристики, появившиеся в конфигурации позже.

    Существующие значения характеристик не изменяются — только добавляются
    отсутствующие ключи (например, новый столбец «Телосложение»).
    """
    if not isinstance(CHARACTERISTICS, dict):
        return
    pools = {}
    for key, values in CHARACTERISTICS.items():
        if not isinstance(values, (list, tuple)):
            continue
        cleaned = [str(v) for v in values if str(v).strip()]
        if cleaned:
            pools[str(key)] = cleaned
    if not pools:
        return
    with get_db() as conn:
        participants = conn.execute(
            """
            SELECT p.id AS participant_id
            FROM participants p
            JOIN rooms r ON r.id = p.room_id
            WHERE r.status IN ('PLAYING', 'FINISHED')
            """
        ).fetchall()
        existing = conn.execute(
            """
            SELECT p.id AS participant_id, ct.trait_key
            FROM participants p
            JOIN rooms r ON r.id = p.room_id
            JOIN character_traits ct ON ct.participant_id = p.id
            WHERE r.status IN ('PLAYING', 'FINISHED')
            """
        ).fetchall()
        present = {}
        for row in existing:
            present.setdefault(row["participant_id"], set()).add(row["trait_key"])
        inserts = []
        for participant in participants:
            have = present.get(participant["participant_id"], set())
            for key, values in pools.items():
                if key not in have:
                    inserts.append(
                        (participant["participant_id"], key, random.choice(values))
                    )
        if inserts:
            conn.executemany(
                """
                INSERT OR IGNORE INTO character_traits
                    (participant_id, trait_key, value, is_revealed)
                VALUES (?, ?, ?, 0)
                """,
                inserts,
            )


def start_game(raw_code: str, user_id: int) -> dict:
    code = normalize_code(raw_code)
    pools = _validate_content()
    modifier_count, modifier_options = _modifier_settings()
    with get_db() as conn:
        room = get_room(conn, code)
        require_host(room, user_id)
        if room["status"] == "PLAYING":
            raise ServiceError("Игра уже начата.", 409, "already_started")
        if room["status"] == "FINISHED":
            raise ServiceError("Игра уже завершена.", 409, "already_finished")

        participants = conn.execute(
            "SELECT * FROM participants WHERE room_id = ? AND status = 'ACTIVE' ORDER BY id",
            (room["id"],),
        ).fetchall()
        min_players = int(current_app.config["MIN_PLAYERS_TO_START"])
        if len(participants) < min_players:
            raise ServiceError(
                f"Для начала игры нужно минимум {min_players} участника(ов). "
                f"Сейчас в комнате: {len(participants)}.",
                400,
                "not_enough_players",
            )

        # Защита от повторной генерации: при старте характеристик ещё быть не должно.
        existing = conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM character_traits ct
            JOIN participants p ON p.id = ct.participant_id
            WHERE p.room_id = ?
            """,
            (room["id"],),
        ).fetchone()["cnt"]
        if existing:
            raise ServiceError("Характеристики для этой игры уже сгенерированы.", 409, "already_generated")
        existing_modifiers = conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM character_modifiers cm
            JOIN participants p ON p.id = cm.participant_id
            WHERE p.room_id = ?
            """,
            (room["id"],),
        ).fetchone()["cnt"]
        if existing_modifiers:
            raise ServiceError("Модификаторы для этой игры уже сгенерированы.", 409, "already_generated")

        survival_date = _generate_survival_date()
        survival_iso = survival_date.isoformat()
        survival_ru = survival_date.strftime("%d.%m.%Y")
        scenario_template = random.choice([s for s in SCENARIOS if str(s).strip()])
        scenario_text = str(scenario_template).replace("{date}", survival_ru)

        unique_below = int(current_app.config["UNIQUE_TRAITS_BELOW_PLAYERS"])
        unique_mode = len(participants) < unique_below
        rows = _generate_trait_assignments(participants, pools, unique_mode)
        conn.executemany(
            "INSERT INTO character_traits (participant_id, trait_key, value, is_revealed) VALUES (?, ?, ?, 0)",
            rows,
        )
        modifier_rows = []
        for participant in participants:
            if modifier_count <= len(modifier_options):
                chosen_options = random.sample(modifier_options, modifier_count)
            else:
                chosen_options = list(modifier_options)
                chosen_options += [
                    random.choice(modifier_options)
                    for _ in range(modifier_count - len(modifier_options))
                ]
                random.shuffle(chosen_options)
            for slot in range(modifier_count):
                option = chosen_options[slot]
                modifier_rows.append(
                    (
                        participant["id"],
                        slot,
                        option["name"],
                        option["description"],
                        option.get("effect", ""),
                    )
                )
        conn.executemany(
            """
            INSERT INTO character_modifiers
                (participant_id, slot, text, description, effect, is_used)
            VALUES (?, ?, ?, ?, ?, 0)
            """,
            modifier_rows,
        )
        conn.execute(
            """
            UPDATE rooms
            SET status = 'PLAYING', scenario = ?, survival_date = ?, started_at = ?
            WHERE id = ?
            """,
            (scenario_text, survival_iso, now_iso(), room["id"]),
        )
        return dict(conn.execute("SELECT * FROM rooms WHERE id = ?", (room["id"],)).fetchone())


def reveal_trait(raw_code: str, user_id: int, trait_key) -> dict:
    if not isinstance(trait_key, str) or trait_key not in CHARACTERISTICS:
        raise ServiceError("Неизвестная характеристика.", 400, "invalid_trait")
    code = normalize_code(raw_code)
    with get_db() as conn:
        room = get_room(conn, code)
        if room["status"] != "PLAYING":
            raise ServiceError(
                "Открывать характеристики можно только во время игры.", 409, "not_playing"
            )
        participant = require_participant(conn, room, user_id)
        if participant["status"] != "ACTIVE":
            raise ServiceError(
                "Исключённый участник не может открывать характеристики.", 403, "eliminated"
            )
        # Характеристика ищется строго у персонажа текущего пользователя.
        trait = conn.execute(
            "SELECT * FROM character_traits WHERE participant_id = ? AND trait_key = ?",
            (participant["id"], trait_key),
        ).fetchone()
        if trait is None:
            raise ServiceError("Характеристика персонажа не найдена.", 404, "trait_not_found")
        if trait["is_revealed"]:
            return {
                "changed": False,
                "participant_id": participant["id"],
                "trait": trait_key,
                "value": trait["value"],
            }
        conn.execute(
            "UPDATE character_traits SET is_revealed = 1, revealed_at = ? WHERE id = ? AND is_revealed = 0",
            (now_iso(), trait["id"]),
        )
        return {
            "changed": True,
            "participant_id": participant["id"],
            "trait": trait_key,
            "value": trait["value"],
        }


def eliminate_participant(raw_code: str, user_id: int, target_participant_id) -> dict:
    if isinstance(target_participant_id, bool) or not isinstance(target_participant_id, int):
        raise ServiceError("Некорректный идентификатор участника.", 400, "invalid_participant")
    code = normalize_code(raw_code)
    with get_db() as conn:
        room = get_room(conn, code)
        require_host(room, user_id)
        if room["status"] != "PLAYING":
            raise ServiceError(
                "Исключать участников можно только во время игры.", 409, "not_playing"
            )
        target = conn.execute(
            "SELECT * FROM participants WHERE id = ? AND room_id = ?",
            (target_participant_id, room["id"]),
        ).fetchone()
        if target is None:
            raise ServiceError("Участник не найден в этой комнате.", 404, "participant_not_found")
        if target["user_id"] == room["host_id"] or target["role"] == "HOST":
            raise ServiceError("Ведущий не может исключить самого себя.", 400, "cannot_eliminate_host")
        if target["status"] == "ELIMINATED":
            raise ServiceError("Этот участник уже исключён.", 409, "already_eliminated")
        conn.execute(
            "UPDATE participants SET status = 'ELIMINATED', eliminated_at = ? WHERE id = ?",
            (now_iso(), target["id"]),
        )
        target_user = conn.execute(
            "SELECT name FROM users WHERE id = ?", (target["user_id"],)
        ).fetchone()
        return {
            "participant_id": target["id"],
            "name": target_user["name"] if target_user else "",
            "status": "ELIMINATED",
        }


def finish_game(raw_code: str, user_id: int) -> dict:
    code = normalize_code(raw_code)
    with get_db() as conn:
        room = get_room(conn, code)
        require_host(room, user_id)
        if room["status"] == "FINISHED":
            return dict(room)
        if room["status"] != "PLAYING":
            raise ServiceError("Игра ещё не начата.", 409, "not_playing")
        conn.execute(
            "UPDATE rooms SET status = 'FINISHED', finished_at = ? WHERE id = ?",
            (now_iso(), room["id"]),
        )
        return dict(conn.execute("SELECT * FROM rooms WHERE id = ?", (room["id"],)).fetchone())


def edit_trait(raw_code: str, user_id: int, target_participant_id, trait_key, value) -> dict:
    """Ведущий меняет характеристику участника на значение из настроенного массива."""
    if isinstance(target_participant_id, bool) or not isinstance(target_participant_id, int):
        raise ServiceError("Некорректный идентификатор участника.", 400, "invalid_participant")
    if not isinstance(trait_key, str) or trait_key not in CHARACTERISTICS:
        raise ServiceError("Неизвестная характеристика.", 400, "invalid_trait")
    pool = CHARACTERISTICS.get(trait_key)
    if not isinstance(pool, (list, tuple)) or not pool:
        raise ServiceError("Для этой характеристики не настроен список значений.", 500, "content_error")
    allowed_values = [str(item) for item in pool if str(item).strip()]
    if not isinstance(value, str) or value not in allowed_values:
        raise ServiceError(
            "Значение отсутствует в списке допустимых значений характеристики.",
            400,
            "invalid_value",
        )
    code = normalize_code(raw_code)
    with get_db() as conn:
        room = get_room(conn, code)
        require_host(room, user_id)
        if room["status"] != "PLAYING":
            raise ServiceError(
                "Менять характеристики можно только во время игры.", 409, "not_playing"
            )
        target = conn.execute(
            "SELECT * FROM participants WHERE id = ? AND room_id = ?",
            (target_participant_id, room["id"]),
        ).fetchone()
        if target is None:
            raise ServiceError("Участник не найден в этой комнате.", 404, "participant_not_found")
        trait = conn.execute(
            "SELECT * FROM character_traits WHERE participant_id = ? AND trait_key = ?",
            (target["id"], trait_key),
        ).fetchone()
        if trait is None:
            raise ServiceError("Характеристика персонажа не найдена.", 404, "trait_not_found")
        if trait["value"] == value:
            return {
                "changed": False,
                "participant_id": target["id"],
                "trait": trait_key,
                "value": value,
            }
        # Флаг is_revealed не меняется: скрытая характеристика остаётся скрытой для других.
        conn.execute(
            "UPDATE character_traits SET value = ? WHERE id = ?",
            (value, trait["id"]),
        )
        return {
            "changed": True,
            "participant_id": target["id"],
            "trait": trait_key,
            "value": value,
        }
