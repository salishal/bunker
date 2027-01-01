"""Сервис модификаторов: нажатие модификатора и особые эффекты.

Все проверки и изменения выполняются на сервере в одной транзакции:
- steal_item    — украсть предмет у выбранного игрока;
- random_health — заменить здоровье выбранного игрока случайным значением;
- heal_self     — вылечить себя («Абсолютно здоров»);
- swap_trait    — поменяться выбранной характеристикой с выбранным игроком;
- swap_health   — поменяться здоровьем с выбранным игроком.
"""
import random

from database import get_db
from game_content import (
    CHARACTERISTICS,
    EMPTY_INVENTORY,
    HEAL_HEALTH_VALUE,
    HEAL_SELF_EFFECT,
    HEALTH_TRAIT_KEY,
    INVENTORY_TRAIT_KEY,
    RANDOM_HEALTH_EFFECT,
    STEAL_ITEM_EFFECT,
    SWAP_HEALTH_EFFECT,
    SWAP_TRAIT_EFFECT,
    TRAIT_LABELS,
)
from services.access import get_room, normalize_code, require_participant
from services.common import now_iso
from services.errors import ServiceError

TRAIT_CHANGING_EFFECTS = {
    STEAL_ITEM_EFFECT,
    RANDOM_HEALTH_EFFECT,
    HEAL_SELF_EFFECT,
    SWAP_TRAIT_EFFECT,
    SWAP_HEALTH_EFFECT,
}


def _inventory_is_empty(value) -> bool:
    if value is None:
        return True
    text = str(value).strip()
    return not text or text.casefold() == EMPTY_INVENTORY.casefold()


def _health_values() -> list:
    raw = CHARACTERISTICS.get(HEALTH_TRAIT_KEY)
    if not isinstance(raw, (list, tuple)):
        raise ServiceError(
            "В game_content.py не настроен список здоровья.", 500, "content_error"
        )
    values = list(dict.fromkeys(str(v).strip() for v in raw if str(v).strip()))
    if not values:
        raise ServiceError(
            "В game_content.py не заполнен список здоровья.", 500, "content_error"
        )
    return values


def _trait_row(conn, participant_id: int, trait_key: str):
    row = conn.execute(
        "SELECT * FROM character_traits WHERE participant_id = ? AND trait_key = ?",
        (participant_id, trait_key),
    ).fetchone()
    if row is None:
        label = TRAIT_LABELS.get(trait_key, trait_key)
        raise ServiceError(
            f"Характеристика «{label}» не найдена у участника.",
            404,
            "trait_not_found",
        )
    return row


def _get_target(
    conn,
    room,
    actor,
    target_participant_id,
    *,
    allow_self: bool,
    self_message: str = "Нельзя выбрать самого себя.",
):
    if isinstance(target_participant_id, bool) or not isinstance(target_participant_id, int):
        raise ServiceError("Выберите игрока.", 400, "target_required")
    target = conn.execute(
        """
        SELECT p.*, u.name AS user_name
        FROM participants p JOIN users u ON u.id = p.user_id
        WHERE p.id = ? AND p.room_id = ?
        """,
        (target_participant_id, room["id"]),
    ).fetchone()
    if target is None:
        raise ServiceError(
            "Выбранный игрок не найден в этой комнате.", 404, "participant_not_found"
        )
    if not allow_self and target["id"] == actor["id"]:
        raise ServiceError(self_message, 400, "cannot_target_self")
    if target["status"] != "ACTIVE":
        raise ServiceError(
            "Нельзя выбрать исключённого игрока.", 400, "target_not_active"
        )
    return target


def _modifier_result(changed: bool, participant, modifier, **extra) -> dict:
    result = {
        "changed": changed,
        "participant_id": participant["id"],
        "participant_name": modifier["user_name"],
        "modifier_id": modifier["id"],
        "slot": modifier["slot"],
        "text": modifier["text"],
        "description": modifier["description"],
        "effect": modifier["effect"] or "",
        "target_participant_id": None,
        "target_name": None,
        "trait": None,
        "trait_name": None,
        "broadcast_state": False,
    }
    result.update(extra)
    return result


def _target_info(target) -> dict:
    return {
        "target_participant_id": target["id"],
        "target_name": target["user_name"],
    }


def _apply_steal_item(conn, room, participant, target_participant_id) -> dict:
    target = _get_target(
        conn,
        room,
        participant,
        target_participant_id,
        allow_self=False,
        self_message="Нельзя украсть предмет у самого себя.",
    )
    victim_trait = _trait_row(conn, target["id"], INVENTORY_TRAIT_KEY)
    if _inventory_is_empty(victim_trait["value"]):
        raise ServiceError(
            "У выбранного игрока нет предмета для кражи.", 400, "target_has_no_item"
        )
    thief_trait = _trait_row(conn, participant["id"], INVENTORY_TRAIT_KEY)

    stolen_value = str(victim_trait["value"]).strip()
    if _inventory_is_empty(thief_trait["value"]):
        new_thief_inventory = stolen_value
    else:
        # Украденный предмет не заменяет текущий инвентарь, а добавляется к нему.
        new_thief_inventory = f"{str(thief_trait['value']).strip()}, {stolen_value}"

    conn.execute(
        "UPDATE character_traits SET value = ? WHERE id = ?",
        (new_thief_inventory, thief_trait["id"]),
    )
    conn.execute(
        "UPDATE character_traits SET value = ? WHERE id = ?",
        (EMPTY_INVENTORY, victim_trait["id"]),
    )
    return _target_info(target)


def _apply_random_health(conn, room, participant, target_participant_id) -> dict:
    target = _get_target(
        conn, room, participant, target_participant_id, allow_self=True
    )
    health_trait = _trait_row(conn, target["id"], HEALTH_TRAIT_KEY)
    pool = _health_values()
    alternatives = [value for value in pool if value != health_trait["value"]]
    new_value = random.choice(alternatives or pool)
    conn.execute(
        "UPDATE character_traits SET value = ? WHERE id = ?",
        (new_value, health_trait["id"]),
    )
    return {
        **_target_info(target),
        "trait": HEALTH_TRAIT_KEY,
        "trait_name": TRAIT_LABELS.get(HEALTH_TRAIT_KEY, HEALTH_TRAIT_KEY),
    }


def _apply_heal_self(conn, participant) -> dict:
    health_trait = _trait_row(conn, participant["id"], HEALTH_TRAIT_KEY)
    conn.execute(
        "UPDATE character_traits SET value = ? WHERE id = ?",
        (HEAL_HEALTH_VALUE, health_trait["id"]),
    )
    return {
        "trait": HEALTH_TRAIT_KEY,
        "trait_name": TRAIT_LABELS.get(HEALTH_TRAIT_KEY, HEALTH_TRAIT_KEY),
    }


def _apply_swap_health(conn, room, participant, target_participant_id) -> dict:
    target = _get_target(
        conn,
        room,
        participant,
        target_participant_id,
        allow_self=False,
        self_message="Нельзя меняться здоровьем с самим собой.",
    )
    actor_trait = _trait_row(conn, participant["id"], HEALTH_TRAIT_KEY)
    target_trait = _trait_row(conn, target["id"], HEALTH_TRAIT_KEY)
    conn.execute(
        "UPDATE character_traits SET value = ? WHERE id = ?",
        (target_trait["value"], actor_trait["id"]),
    )
    conn.execute(
        "UPDATE character_traits SET value = ? WHERE id = ?",
        (actor_trait["value"], target_trait["id"]),
    )
    return {
        **_target_info(target),
        "trait": HEALTH_TRAIT_KEY,
        "trait_name": TRAIT_LABELS.get(HEALTH_TRAIT_KEY, HEALTH_TRAIT_KEY),
    }


def _apply_swap_trait(
    conn, room, participant, target_participant_id, trait_key
) -> dict:
    target = _get_target(
        conn,
        room,
        participant,
        target_participant_id,
        allow_self=False,
        self_message="Нельзя меняться характеристикой с самим собой.",
    )
    if not isinstance(trait_key, str) or not trait_key.strip():
        raise ServiceError(
            "Выберите характеристику для обмена.", 400, "trait_required"
        )
    trait_key = trait_key.strip()
    if trait_key not in CHARACTERISTICS:
        raise ServiceError("Неизвестная характеристика.", 400, "invalid_trait")

    actor_trait = _trait_row(conn, participant["id"], trait_key)
    target_trait = _trait_row(conn, target["id"], trait_key)
    conn.execute(
        "UPDATE character_traits SET value = ? WHERE id = ?",
        (target_trait["value"], actor_trait["id"]),
    )
    conn.execute(
        "UPDATE character_traits SET value = ? WHERE id = ?",
        (actor_trait["value"], target_trait["id"]),
    )
    return {
        **_target_info(target),
        "trait": trait_key,
        "trait_name": TRAIT_LABELS.get(trait_key, trait_key),
    }


def press_modifier(
    raw_code: str,
    user_id: int,
    modifier_id,
    target_participant_id=None,
    trait_key=None,
) -> dict:
    """Одноразовое нажатие собственного модификатора игроком."""
    if isinstance(modifier_id, bool) or not isinstance(modifier_id, int):
        raise ServiceError("Некорректный идентификатор модификатора.", 400, "invalid_modifier")
    code = normalize_code(raw_code)
    with get_db() as conn:
        room = get_room(conn, code)
        if room["status"] != "PLAYING":
            raise ServiceError(
                "Модификаторы доступны только во время игры.", 409, "not_playing"
            )
        participant = require_participant(conn, room, user_id)
        if participant["status"] != "ACTIVE":
            raise ServiceError(
                "Исключённый участник не может использовать модификаторы.", 403, "eliminated"
            )
        modifier = conn.execute(
            """
            SELECT m.*, p.user_id, u.name AS user_name
            FROM character_modifiers m
            JOIN participants p ON p.id = m.participant_id
            JOIN users u ON u.id = p.user_id
            WHERE m.id = ? AND p.room_id = ?
            """,
            (modifier_id, room["id"]),
        ).fetchone()
        if modifier is None:
            raise ServiceError("Модификатор не найден в этой комнате.", 404, "modifier_not_found")
        if modifier["user_id"] != user_id:
            raise ServiceError(
                "Нажимать можно только собственные модификаторы.", 403, "not_modifier_owner"
            )
        if modifier["is_used"]:
            return _modifier_result(False, participant, modifier)

        effect = modifier["effect"] or ""
        extra = {}
        if effect == STEAL_ITEM_EFFECT:
            extra = _apply_steal_item(conn, room, participant, target_participant_id)
        elif effect == RANDOM_HEALTH_EFFECT:
            extra = _apply_random_health(conn, room, participant, target_participant_id)
        elif effect == HEAL_SELF_EFFECT:
            extra = _apply_heal_self(conn, participant)
        elif effect == SWAP_HEALTH_EFFECT:
            extra = _apply_swap_health(conn, room, participant, target_participant_id)
        elif effect == SWAP_TRAIT_EFFECT:
            extra = _apply_swap_trait(
                conn, room, participant, target_participant_id, trait_key
            )

        conn.execute(
            "UPDATE character_modifiers SET is_used = 1, used_at = ? WHERE id = ? AND is_used = 0",
            (now_iso(), modifier["id"]),
        )
        extra["broadcast_state"] = effect in TRAIT_CHANGING_EFFECTS
        return _modifier_result(True, participant, modifier, **extra)
