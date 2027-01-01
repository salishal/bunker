"""Конфигурация приложения.

Секретный ключ не хранится в исходном коде: он берётся из переменной окружения
BUNKER_SECRET_KEY (или SECRET_KEY), а при её отсутствии генерируется один раз
и сохраняется в файл data/.secret_key, чтобы сессии переживали перезапуск.
"""
import os
import secrets
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("BUNKER_DATA_DIR", str(BASE_DIR / "data")))


def _load_or_create_secret_key() -> str:
    env_key = os.environ.get("BUNKER_SECRET_KEY") or os.environ.get("SECRET_KEY")
    if env_key:
        return env_key

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    key_file = DATA_DIR / ".secret_key"
    if key_file.exists():
        key = key_file.read_text(encoding="utf-8").strip()
        if key:
            return key

    key = secrets.token_hex(32)
    key_file.write_text(key, encoding="utf-8")
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    return key


class Config:
    SECRET_KEY = _load_or_create_secret_key()

    # Хранилище данных (SQLite-файл). Можно переопределить через переменную окружения.
    DATABASE_PATH = os.environ.get("BUNKER_DATABASE_PATH", str(DATA_DIR / "bunker.db"))

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    PERMANENT_SESSION_LIFETIME = timedelta(days=30)

    # --- Игровые настройки ---
    MAX_NAME_LENGTH = 20
    ROOM_CODE_LENGTH = 6
    # Минимальное число участников (включая ведущего) для старта игры.
    MIN_PLAYERS_TO_START = int(os.environ.get("BUNKER_MIN_PLAYERS", "2"))

    # Диапазон генерации даты окончания выживания (в годах от даты начала игры).
    SURVIVAL_MIN_YEARS = 5
    SURVIVAL_MAX_YEARS = 30

    # Порог успешного прохождения финального опросника (из 7 вопросов).
    PASS_SCORE_THRESHOLD = int(os.environ.get("BUNKER_PASS_SCORE", "5"))

    # Если участников меньше этого числа, значения характеристик (кроме
    # телосложения) не должны повторяться у разных игроков.
    UNIQUE_TRAITS_BELOW_PLAYERS = int(os.environ.get("BUNKER_UNIQUE_TRAITS_BELOW", "6"))
