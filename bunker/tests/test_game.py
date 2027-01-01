"""Интеграционные тесты игры «Бункер»: HTTP API, сессии, Socket.IO, безопасность."""
import json
import os
import re
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta

_TMP_ROOT = tempfile.mkdtemp(prefix="bunker_tests_")
os.environ["BUNKER_DATA_DIR"] = _TMP_ROOT
os.environ["BUNKER_SECRET_KEY"] = "unit-test-secret-key"
os.environ["BUNKER_MIN_PLAYERS"] = "2"
os.environ["BUNKER_DATABASE_PATH"] = os.path.join(_TMP_ROOT, "import.db")

from app import app, create_app  # noqa: E402
from config import Config  # noqa: E402
from database import init_db  # noqa: E402
from extensions import socketio  # noqa: E402
from game_content import (  # noqa: E402
    CHARACTERISTICS,
    EMPTY_INVENTORY,
    FINAL_QUESTIONS,
    HEAL_HEALTH_VALUE,
    HEAL_SELF_EFFECT,
    HEALTH_TRAIT_KEY,
    INVENTORY_TRAIT_KEY,
    MODIFIER_OPTIONS,
    RANDOM_HEALTH_EFFECT,
    SCENARIOS,
    STEAL_ITEM_EFFECT,
    SWAP_HEALTH_EFFECT,
    SWAP_TRAIT_EFFECT,
    TRAIT_LABELS,
    TRAITS_ALLOWED_TO_REPEAT,
)
from services import game_service  # noqa: E402


def extract_state(html: str) -> dict:
    match = re.search(
        r'<script id="initial-state" type="application/json">(.*?)</script>',
        html,
        re.S,
    )
    if not match:
        raise AssertionError("initial-state не найден в HTML")
    return json.loads(match.group(1))


class BunkerTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bunker_case_")
        self.db_path = os.path.join(self._tmp.name, "test.db")
        app.config["DATABASE_PATH"] = self.db_path
        app.config["TESTING"] = True
        init_db(self.db_path)
        self.sockets = []

    def tearDown(self):
        for sio in self.sockets:
            try:
                if sio.is_connected():
                    sio.disconnect()
            except Exception:
                pass
        self._tmp.cleanup()

    # ---------- вспомогательные методы ----------
    def make_user(self, name):
        client = app.test_client()
        resp = client.post("/api/auth/login", json={"name": name})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        return client, resp.get_json()["user"]

    def create_room(self, client):
        resp = client.get("/create")
        self.assertEqual(resp.status_code, 302)
        location = resp.headers["Location"]
        code = location.rstrip("/").split("/")[-1]
        return code, location

    def join_room(self, client, code):
        resp = client.get(f"/join/{code}")
        self.assertEqual(resp.status_code, 302, resp.get_data(as_text=True))
        return resp

    def connect_socket(self, client):
        sio = socketio.test_client(app, flask_test_client=client)
        self.assertTrue(sio.is_connected())
        self.sockets.append(sio)
        return sio

    def subscribe(self, sio, code):
        sio.emit("subscribe_room", {"room_code": code})
        events = sio.get_received()
        states = [ev for ev in events if ev.get("name") == "room_state"]
        self.assertTrue(states, f"room_state не получен: {events}")
        return states[-1]["args"][0]

    def event_names(self, sio):
        return [ev.get("name") for ev in sio.get_received()]

    def received_payloads(self, sio, name):
        events = sio.get_received()
        result = []
        for ev in events:
            if ev.get("name") == name:
                args = ev.get("args") or []
                result.append(args[0] if args else None)
        return result

    def setup_started_game(self, names=("Host", "Guest")):
        clients = {}
        users = {}
        for name in names:
            clients[name], users[name] = self.make_user(name)
        host = clients[names[0]]
        code, _ = self.create_room(host)
        for name in names[1:]:
            self.join_room(clients[name], code)
        resp = host.post(f"/api/rooms/{code}/start")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        return code, clients, users

    # ---------- тесты ----------
    def test_01_auth_by_name_and_rename(self):
        client, user = self.make_user("Алиса")
        self.assertEqual(user["name"], "Алиса")
        # Повторный вход с тем же именем возвращает того же пользователя (существующая логика).
        client2, user2 = self.make_user("алиса")
        self.assertEqual(user["id"], user2["id"])
        self.assertEqual(client2.get("/api/auth/me").get_json()["user"]["id"], user["id"])

        resp = client.post("/api/auth/name", json={"name": "  Боб  "})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["user"]["name"], "Боб")
        self.assertEqual(client.get("/api/auth/me").get_json()["user"]["name"], "Боб")

        other, _ = self.make_user("Алиса")
        conflict = other.post("/api/auth/name", json={"name": "Боб"})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.get_json()["code"], "name_taken")

        empty = client.post("/api/auth/login", json={"name": "   "})
        self.assertEqual(empty.status_code, 400)
        too_long = client.post("/api/auth/login", json={"name": "x" * 21})
        self.assertEqual(too_long.status_code, 400)

        logout = client.post("/api/auth/logout")
        self.assertEqual(logout.status_code, 200)
        self.assertIsNone(client.get("/api/auth/me").get_json()["user"])

    def test_02_protected_pages_require_auth(self):
        client = app.test_client()
        for path in ("/create", "/join/ABCDEF", "/lobby/ABCDEF", "/game/ABCDEF", "/results/ABCDEF"):
            resp = client.get(path)
            self.assertEqual(resp.status_code, 401, path)
            self.assertIn(b"data-auth-required", resp.data)
        self.assertEqual(client.get("/api/rooms/ABCDEF/state").status_code, 401)
        resp = client.post("/api/rooms/ABCDEF/start")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(client.get("/").status_code, 200)

    def test_03_create_room_lobby_join_realtime(self):
        host_client, host_user = self.make_user("Хозяин")
        guest_client, guest_user = self.make_user("Гость")

        main_page = host_client.get("/")
        self.assertEqual(main_page.status_code, 200)
        self.assertIn("Создать игру".encode("utf-8"), main_page.data)

        code, location = self.create_room(host_client)
        self.assertEqual(location, f"/lobby/{code}")
        self.assertEqual(len(code), 6)
        # Повторный заход на /create не создаёт вторую комнату.
        code_again, location_again = self.create_room(host_client)
        self.assertEqual(code, code_again)
        self.assertEqual(location, location_again)

        lobby = host_client.get(location)
        self.assertEqual(lobby.status_code, 200)
        self.assertIn(f"/join/{code}".encode(), lobby.data)
        self.assertIn("Хозяин".encode("utf-8"), lobby.data)

        host_sio = self.connect_socket(host_client)
        state = self.subscribe(host_sio, code)
        self.assertEqual(state["room"]["status"], "WAITING")
        self.assertEqual(state["room"]["participants_count"], 1)
        self.assertTrue(state["me"]["is_host"])
        self.assertEqual(state["participants"][0]["role"], "HOST")
        self.assertEqual(state["room"]["name"], f"Бункер #{code}")

        # Новый игрок подключается по ссылке-приглашению.
        join_resp = self.join_room(guest_client, code)
        self.assertEqual(join_resp.headers["Location"], f"/lobby/{code}")
        host_events = self.received_payloads(host_sio, "room_state")
        self.assertTrue(host_events)
        self.assertEqual(host_events[-1]["room"]["participants_count"], 2)
        self.assertEqual(
            [p["name"] for p in host_events[-1]["participants"]], ["Хозяин", "Гость"]
        )

        # Повторный вход того же пользователя не создаёт дубль.
        self.join_room(guest_client, code)
        guest_state = guest_client.get(f"/api/rooms/{code}/state").get_json()
        self.assertEqual(guest_state["room"]["participants_count"], 2)
        self.assertFalse(guest_state["me"]["is_host"])

        guest_sio = self.connect_socket(guest_client)
        guest_view = self.subscribe(guest_sio, code)
        self.assertEqual(guest_view["room"]["participants_count"], 2)
        self.assertEqual(host_sio.get_received(), [])

    def test_04_start_game_generation_and_persistence(self):
        code, clients, users = self.setup_started_game()
        host = clients["Host"]
        guest = clients["Guest"]

        state = host.get(f"/api/rooms/{code}/state").get_json()
        room = state["room"]
        self.assertEqual(room["status"], "PLAYING")
        self.assertTrue(room["scenario"])
        self.assertIn(room["survival_date_display"], room["scenario"])
        # Дата в формате ДД.ММ.ГГГГ и в пределах 5–30 лет от сегодняшнего дня.
        survival = datetime.strptime(room["survival_date"], "%Y-%m-%d").date()
        self.assertGreaterEqual(survival, date.today() + timedelta(days=5 * 365 - 1))
        self.assertLessEqual(survival, date.today() + timedelta(days=30 * 365 + 1))
        self.assertRegex(room["survival_date_display"], r"^\d{2}\.\d{2}\.\d{4}$")
        self.assertEqual(
            room["survival_date_display"], survival.strftime("%d.%m.%Y")
        )

        keys = list(CHARACTERISTICS.keys())
        expected_order = [
            "biology",
            "age",
            "build",
            "health",
            "profession",
            "hobby",
            "phobia",
            "facts",
            "additional",
        ]
        self.assertEqual([m["key"] for m in state["traits_meta"]], expected_order)
        self.assertEqual(
            [m["label"] for m in state["traits_meta"]],
            [
                "Пол",
                "Возраст",
                "Телосложение",
                "Здоровье",
                "Профессия",
                "Хобби",
                "Фобия",
                "Факты",
                "Инвентарь",
            ],
        )
        self.assertEqual(set(expected_order), set(keys))
        self.assertEqual(len(state["participants"]), 2)
        for participant in state["participants"]:
            self.assertEqual(set(participant["traits"].keys()), set(keys))
            is_self = participant["id"] == state["me"]["participant_id"]
            for key in keys:
                trait = participant["traits"][key]
                if is_self:
                    self.assertIn(trait["value"], CHARACTERISTICS[key])
                else:
                    self.assertIsNone(trait["value"])
                self.assertFalse(trait["revealed"])

        # Владелец видит свои значения, чужой игрок — нет (value = None).
        host_state = host.get(f"/api/rooms/{code}/state").get_json()
        guest_state = guest.get(f"/api/rooms/{code}/state").get_json()
        host_p = next(p for p in host_state["participants"] if p["name"] == "Host")
        guest_p = next(p for p in host_state["participants"] if p["name"] == "Guest")
        for key in keys:
            self.assertIsNotNone(host_p["traits"][key]["value"])
            self.assertIsNone(guest_p["traits"][key]["value"])
        guest_view_host = next(p for p in guest_state["participants"] if p["name"] == "Host")
        guest_view_guest = next(p for p in guest_state["participants"] if p["name"] == "Guest")
        for key in keys:
            self.assertIsNone(guest_view_host["traits"][key]["value"])
            self.assertIsNotNone(guest_view_guest["traits"][key]["value"])

        def own_traits(state_obj):
            own = next(
                p for p in state_obj["participants"] if p["id"] == state_obj["me"]["participant_id"]
            )
            return {k: t["value"] for k, t in own["traits"].items()}

        # Повторное открытие игры и повторный старт не меняют данные.
        snapshot_1 = {
            "scenario": room["scenario"],
            "date": room["survival_date"],
            "host": own_traits(host_state),
            "guest": own_traits(guest_state),
        }
        host.get(f"/game/{code}")
        guest.get(f"/game/{code}")
        snapshot_2_state = host.get(f"/api/rooms/{code}/state").get_json()
        guest_snapshot_2_state = guest.get(f"/api/rooms/{code}/state").get_json()
        snapshot_2 = {
            "scenario": snapshot_2_state["room"]["scenario"],
            "date": snapshot_2_state["room"]["survival_date"],
            "host": own_traits(snapshot_2_state),
            "guest": own_traits(guest_snapshot_2_state),
        }
        self.assertEqual(snapshot_1, snapshot_2)
        second_start = host.post(f"/api/rooms/{code}/start")
        self.assertEqual(second_start.status_code, 409)
        self.assertEqual(second_start.get_json()["code"], "already_started")

        # Автовозврат в свою комнату с /create.
        again = host.get("/create")
        self.assertEqual(again.status_code, 302)
        self.assertEqual(again.headers["Location"], f"/game/{code}")

        # Покинуть идущую игру нельзя.
        leave = guest.post(f"/api/rooms/{code}/leave")
        self.assertEqual(leave.status_code, 409)

        # Страница игры доступна и содержит сценарий.
        game_page = guest.get(f"/game/{code}")
        self.assertEqual(game_page.status_code, 200)
        self.assertIn(snapshot_1["scenario"].encode("utf-8"), game_page.data)
        html_state = extract_state(game_page.get_data(as_text=True))
        html_host = next(p for p in html_state["participants"] if p["name"] == "Host")
        for key in keys:
            self.assertIsNone(html_host["traits"][key]["value"])

    def test_05_start_requires_host_and_enough_players(self):
        host, _ = self.make_user("Один")
        code, _ = self.create_room(host)
        # Ведущий один — старт запрещён (MIN_PLAYERS_TO_START = 2).
        resp = host.post(f"/api/rooms/{code}/start")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "not_enough_players")

        guest, _ = self.make_user("Второй")
        self.join_room(guest, code)
        # Обычный игрок не может начать игру.
        resp = guest.post(f"/api/rooms/{code}/start")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.get_json()["code"], "host_only")
        state = host.get(f"/api/rooms/{code}/state").get_json()
        self.assertEqual(state["room"]["status"], "WAITING")
        self.assertIsNone(state["room"]["survival_date"])

    def test_06_reveal_security_and_realtime(self):
        code, clients, users = self.setup_started_game()
        host = clients["Host"]
        guest = clients["Guest"]
        host_sio = self.connect_socket(host)
        guest_sio = self.connect_socket(guest)
        host_state = self.subscribe(host_sio, code)
        guest_state = self.subscribe(guest_sio, code)

        host_p = next(p for p in host_state["participants"] if p["name"] == "Host")
        guest_p = next(p for p in host_state["participants"] if p["name"] == "Guest")
        guest_own = next(
            p for p in guest_state["participants"] if p["id"] == guest_state["me"]["participant_id"]
        )
        guest_profession = guest_own["traits"]["profession"]["value"]
        self.assertIsNotNone(guest_profession)
        self.assertIsNone(guest_p["traits"]["profession"]["value"])

        host_sio.get_received()
        guest_sio.get_received()

        # Guest пытается подменить идентификатор игрока — раскрывается только его персонаж.
        resp = guest.post(
            f"/api/rooms/{code}/reveal",
            json={
                "trait": "profession",
                "participant_id": host_p["id"],
                "user_id": users["Host"]["id"],
            },
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        new_state = resp.get_json()["state"]
        self_p = next(p for p in new_state["participants"] if p["name"] == "Guest")
        other_p = next(p for p in new_state["participants"] if p["name"] == "Host")
        self.assertTrue(self_p["traits"]["profession"]["revealed"])
        self.assertFalse(other_p["traits"]["profession"]["revealed"])
        self.assertIsNone(other_p["traits"]["profession"]["value"])

        # Событие раскрытия и обновление у Host: открыта профессия Guest, но не Host.
        host_events = host_sio.get_received()
        names = [ev["name"] for ev in host_events]
        self.assertIn("trait_revealed", names)
        self.assertIn("room_state", names)
        revealed_event = next(ev for ev in host_events if ev["name"] == "trait_revealed")
        self.assertEqual(revealed_event["args"][0]["participant_id"], guest_p["id"])
        self.assertEqual(revealed_event["args"][0]["trait"], "profession")
        self.assertEqual(revealed_event["args"][0]["value"], guest_profession)
        host_after = next(ev for ev in host_events if ev["name"] == "room_state")["args"][0]
        guest_row = next(p for p in host_after["participants"] if p["name"] == "Guest")
        host_row = next(p for p in host_after["participants"] if p["name"] == "Host")
        self.assertEqual(guest_row["traits"]["profession"]["value"], guest_profession)
        self.assertTrue(guest_row["traits"]["profession"]["revealed"])
        self.assertIsNone(guest_row["traits"]["health"]["value"])
        for key in CHARACTERISTICS:
            if key != "profession":
                self.assertIsNone(guest_row["traits"][key]["value"])
        # В состоянии, отправленном самому Host, его собственные значения присутствуют,
        # но флаг revealed остаётся False (для других профессия Host всё ещё закрыта).
        self.assertFalse(host_row["traits"]["profession"]["revealed"])
        self.assertIsNotNone(host_row["traits"]["profession"]["value"])

        # Повторное открытие не меняет состояние и не рассылает trait_revealed.
        host_sio.get_received()
        resp = guest.post(f"/api/rooms/{code}/reveal", json={"trait": "profession"})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()["changed"])
        self.assertNotIn("trait_revealed", [ev["name"] for ev in host_sio.get_received()])

        # Host открывает здоровье — Guest видит его, но не видит профессию Host.
        guest_sio.get_received()
        resp = host.post(f"/api/rooms/{code}/reveal", json={"trait": "health"})
        self.assertEqual(resp.status_code, 200)
        guest_events = guest_sio.get_received()
        guest_after = next(ev for ev in guest_events if ev["name"] == "room_state")["args"][0]
        guest_view_host = next(p for p in guest_after["participants"] if p["name"] == "Host")
        self.assertTrue(guest_view_host["traits"]["health"]["revealed"])
        self.assertIsNotNone(guest_view_host["traits"]["health"]["value"])
        self.assertIsNone(guest_view_host["traits"]["profession"]["value"])
        self.assertFalse(guest_view_host["traits"]["profession"]["revealed"])
        self.assertTrue(guest_view_host["traits"]["health"]["value"] in CHARACTERISTICS["health"])

        # Переподключение (новое Socket.IO-соединение) сразу получает актуальное состояние.
        host_sio2 = self.connect_socket(host)
        reconnected_state = self.subscribe(host_sio2, code)
        reconnected_host = next(
            p for p in reconnected_state["participants"] if p["name"] == "Host"
        )
        self.assertTrue(reconnected_host["traits"]["health"]["revealed"])
        self.assertIsNotNone(reconnected_host["traits"]["health"]["value"])

        # Некорректная характеристика.
        bad = guest.post(f"/api/rooms/{code}/reveal", json={"trait": "unknown_field"})
        self.assertEqual(bad.status_code, 400)

        # Посторонний пользователь не получает состояние и не может подписаться на комнату.
        outsider, _ = self.make_user("Чужой")
        self.assertEqual(outsider.get(f"/api/rooms/{code}/state").status_code, 403)
        out_sio = self.connect_socket(outsider)
        out_sio.emit("subscribe_room", {"room_code": code})
        out_events = out_sio.get_received()
        self.assertFalse(any(ev["name"] == "room_state" for ev in out_events))
        self.assertTrue(any(ev["name"] == "error" for ev in out_events))

    def test_07_reveal_not_allowed_in_waiting(self):
        host, _ = self.make_user("Ведущий")
        code, _ = self.create_room(host)
        resp = host.post(f"/api/rooms/{code}/reveal", json={"trait": "profession"})
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.get_json()["code"], "not_playing")

    def test_08_eliminate_and_eliminated_access(self):
        code, clients, users = self.setup_started_game(("Host", "Guest", "Third"))
        host, guest, third = clients["Host"], clients["Guest"], clients["Third"]
        host_sio = self.connect_socket(host)
        guest_sio = self.connect_socket(guest)
        third_sio = self.connect_socket(third)
        host_state = self.subscribe(host_sio, code)
        self.subscribe(guest_sio, code)
        self.subscribe(third_sio, code)

        ids = {p["name"]: p["id"] for p in host_state["participants"]}

        # Обычный игрок не может исключать.
        resp = guest.post(f"/api/rooms/{code}/eliminate", json={"participant_id": ids["Third"]})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.get_json()["code"], "host_only")

        # Ведущий не может исключить самого себя.
        resp = host.post(f"/api/rooms/{code}/eliminate", json={"participant_id": ids["Host"]})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "cannot_eliminate_host")

        # Host раскрывает профессию до исключения, чтобы проверить видимость позже.
        self.assertEqual(host.post(f"/api/rooms/{code}/reveal", json={"trait": "profession"}).status_code, 200)

        host_sio.get_received()
        guest_sio.get_received()
        third_sio.get_received()

        resp = host.post(f"/api/rooms/{code}/eliminate", json={"participant_id": ids["Guest"]})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        host_events = host_sio.get_received()
        self.assertIn("player_eliminated", [ev["name"] for ev in host_events])
        self.assertIn("room_state", [ev["name"] for ev in host_events])
        guest_events = guest_sio.get_received()
        guest_state_event = next(ev for ev in guest_events if ev["name"] == "room_state")["args"][0]
        self.assertEqual(guest_state_event["me"]["status"], "ELIMINATED")
        self.assertEqual(guest_state_event["room"]["remaining_count"], 2)
        guest_row = next(p for p in guest_state_event["participants"] if p["name"] == "Guest")
        self.assertEqual(guest_row["status"], "ELIMINATED")
        host_row = next(p for p in guest_state_event["participants"] if p["name"] == "Host")
        self.assertTrue(host_row["traits"]["profession"]["revealed"])
        self.assertIsNotNone(host_row["traits"]["profession"]["value"])
        self.assertIsNone(host_row["traits"]["health"]["value"])

        # Повторное исключение запрещено.
        resp = host.post(f"/api/rooms/{code}/eliminate", json={"participant_id": ids["Guest"]})
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.get_json()["code"], "already_eliminated")

        # Исключённый остаётся в комнате и продолжает видеть свою таблицу.
        page = guest.get(f"/game/{code}")
        self.assertEqual(page.status_code, 200)
        html_state = extract_state(page.get_data(as_text=True))
        self.assertEqual(html_state["me"]["status"], "ELIMINATED")
        self_state = guest.get(f"/api/rooms/{code}/state").get_json()
        own = next(p for p in self_state["participants"] if p["name"] == "Guest")
        for key in CHARACTERISTICS:
            self.assertIsNotNone(own["traits"][key]["value"])
        self.assertIn("eliminatedNotice", page.get_data(as_text=True))

        # Исключённый не может открывать новые характеристики.
        resp = guest.post(f"/api/rooms/{code}/reveal", json={"trait": "health"})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.get_json()["code"], "eliminated")

        # Посторонний не может открыть страницу игры.
        outsider, _ = self.make_user("Посторонний")
        self.assertEqual(outsider.get(f"/game/{code}").status_code, 403)

    def test_09_finish_questionnaire_result_and_restrictions(self):
        code, clients, users = self.setup_started_game(("Host", "Guest", "Third"))
        host, guest, third = clients["Host"], clients["Guest"], clients["Third"]
        host_state = host.get(f"/api/rooms/{code}/state").get_json()
        ids = {p["name"]: p["id"] for p in host_state["participants"]}
        # Исключаем Third, чтобы проверить количество оставшихся.
        self.assertEqual(
            host.post(f"/api/rooms/{code}/eliminate", json={"participant_id": ids["Third"]}).status_code,
            200,
        )
        host.post(f"/api/rooms/{code}/reveal", json={"trait": "profession"})

        # Обычный игрок не может завершить игру.
        resp = guest.post(f"/api/rooms/{code}/finish")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(host.get(f"/api/rooms/{code}/state").get_json()["room"]["status"], "PLAYING")

        host_sio = self.connect_socket(host)
        guest_sio = self.connect_socket(guest)
        third_sio = self.connect_socket(third)
        self.subscribe(host_sio, code)
        self.subscribe(guest_sio, code)
        self.subscribe(third_sio, code)
        host_sio.get_received()
        guest_sio.get_received()
        third_sio.get_received()

        # Host завершает игру.
        resp = host.post(f"/api/rooms/{code}/finish")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.get_json()["redirect"], f"/results/{code}")
        host_events = host_sio.get_received()
        self.assertIn("game_finished", [ev["name"] for ev in host_events])
        self.assertIn("room_state", [ev["name"] for ev in host_events])
        guest_finish = guest_sio.get_received()
        self.assertIn("game_finished", [ev["name"] for ev in guest_finish])
        guest_after = next(ev for ev in guest_finish if ev["name"] == "room_state")["args"][0]
        self.assertEqual(guest_after["room"]["status"], "FINISHED")
        self.assertEqual(guest_after["questionnaire"]["total"], 7)
        self.assertEqual(len(guest_after["questionnaire"]["questions"]), len(FINAL_QUESTIONS))
        self.assertFalse(guest_after["questionnaire"]["is_host"])
        self.assertFalse(guest_after["questionnaire"]["can_edit"])
        self.assertIsNone(guest_after["questionnaire"]["result"])

        # Страницы после завершения.
        self.assertEqual(host.get(f"/game/{code}").status_code, 302)
        self.assertTrue(host.get(f"/game/{code}").headers["Location"].endswith(f"/results/{code}"))
        # Исключённый игрок тоже попадает на результаты и видит итог.
        self.assertEqual(third.get(f"/results/{code}").status_code, 200)

        # Новый пользователь не может подключиться к завершённой комнате.
        newcomer, _ = self.make_user("Новичок")
        join_resp = newcomer.get(f"/join/{code}")
        self.assertEqual(join_resp.status_code, 403)
        self.assertIn("завершена".encode("utf-8"), join_resp.data)
        # И не может смотреть результаты.
        self.assertEqual(newcomer.get(f"/results/{code}").status_code, 403)

        # Опросник: только ведущий, только корректные значения.
        resp = guest.post(f"/api/rooms/{code}/answers", json={"question_index": 0, "answer": "yes"})
        self.assertEqual(resp.status_code, 403)
        resp = host.post(f"/api/rooms/{code}/answers", json={"question_index": 7, "answer": "yes"})
        self.assertEqual(resp.status_code, 400)
        resp = host.post(f"/api/rooms/{code}/answers", json={"question_index": 0, "answer": "maybe"})
        self.assertEqual(resp.status_code, 400)
        resp = host.post(f"/api/rooms/{code}/answers", json={"question_index": True, "answer": "yes"})
        self.assertEqual(resp.status_code, 400)

        # Расчёт до заполнения всех вопросов невозможен.
        host.post(f"/api/rooms/{code}/answers", json={"question_index": 0, "answer": "yes"})
        calc = host.post(f"/api/rooms/{code}/calculate")
        self.assertEqual(calc.status_code, 400)
        self.assertEqual(calc.get_json()["code"], "incomplete_answers")

        guest_sio.get_received()
        # Заполняем 5 «ДА» и 2 «НЕТ», затем меняем ответ до расчёта.
        for idx in range(5):
            r = host.post(f"/api/rooms/{code}/answers", json={"question_index": idx, "answer": "yes"})
            self.assertEqual(r.status_code, 200)
        r = host.post(f"/api/rooms/{code}/answers", json={"question_index": 5, "answer": "no"})
        self.assertEqual(r.status_code, 200)
        r = host.post(f"/api/rooms/{code}/answers", json={"question_index": 6, "answer": "no"})
        self.assertEqual(r.status_code, 200)
        r = host.post(f"/api/rooms/{code}/answers", json={"question_index": 6, "answer": "yes"})
        self.assertEqual(r.status_code, 200)
        r = host.post(f"/api/rooms/{code}/answers", json={"question_index": 6, "answer": "no"})
        self.assertEqual(r.status_code, 200)

        guest_events = guest_sio.get_received()
        self.assertIn("answers_updated", [ev["name"] for ev in guest_events])
        guest_latest = next(ev for ev in reversed(guest_events) if ev["name"] == "room_state")["args"][0]
        self.assertTrue(guest_latest["questionnaire"]["all_answered"])
        self.assertEqual(guest_latest["questionnaire"]["answers_count"], 7)
        answers_map = {q["index"]: q["answer"] for q in guest_latest["questionnaire"]["questions"]}
        self.assertEqual(answers_map, {0: "yes", 1: "yes", 2: "yes", 3: "yes", 4: "yes", 5: "no", 6: "no"})

        host_sio.get_received()
        guest_sio.get_received()
        resp = host.post(f"/api/rooms/{code}/calculate")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        result = resp.get_json()["result"]
        self.assertTrue(result["success"])
        self.assertEqual(result["positive"], 5)
        self.assertEqual(result["negative"], 2)
        self.assertIn("Бункер смог пережить катастрофу", result["message"])
        self.assertEqual(result["threshold"], 5)

        # События и итог у остальных участников (включая исключённого).
        guest_events = guest_sio.get_received()
        self.assertIn("result_calculated", [ev["name"] for ev in guest_events])
        guest_result_state = next(ev for ev in guest_events if ev["name"] == "room_state")["args"][0]
        self.assertTrue(guest_result_state["questionnaire"]["result"]["success"])
        self.assertEqual(guest_result_state["questionnaire"]["result"]["positive"], 5)
        self.assertEqual(guest_result_state["room"]["remaining_count"], 2)

        # После расчёта ответы менять нельзя, повторный расчёт не ломает результат.
        locked = host.post(f"/api/rooms/{code}/answers", json={"question_index": 0, "answer": "no"})
        self.assertEqual(locked.status_code, 409)
        self.assertEqual(locked.get_json()["code"], "already_calculated")
        second_calc = host.post(f"/api/rooms/{code}/calculate")
        self.assertEqual(second_calc.status_code, 200)
        self.assertTrue(second_calc.get_json()["result"]["success"])
        self.assertEqual(second_calc.get_json()["result"]["positive"], 5)

        # Страница результатов содержит итог, дату и количество оставшихся.
        page = guest.get(f"/results/{code}")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("УСПЕХ", html)
        self.assertIn("Бункер смог пережить катастрофу", html)
        self.assertIn(host_state["room"]["name"], html)
        page_state = extract_state(html)
        self.assertFalse(page_state["questionnaire"]["can_edit"])
        self.assertEqual(page_state["room"]["remaining_count"], 2)
        self.assertTrue(page_state["questionnaire"]["result"]["success"])
        for q in FINAL_QUESTIONS:
            self.assertIn(q.encode("utf-8"), page.data)
        # После завершения новые характеристики не генерируются.
        final_state = third.get(f"/api/rooms/{code}/state").get_json()
        self.assertEqual(final_state["questionnaire"]["result"]["positive"], 5)
        self.assertEqual(third.get(f"/api/rooms/{code}/state").get_json()["room"]["survival_date"], host_state["room"]["survival_date"])

    def test_10_failure_result_when_below_threshold(self):
        code, clients, users = self.setup_started_game(("Host", "Guest"))
        host = clients["Host"]
        self.assertEqual(host.post(f"/api/rooms/{code}/finish").status_code, 200)
        answers = [("yes", 0), ("yes", 1), ("yes", 2), ("yes", 3), ("no", 4), ("no", 5), ("no", 6)]
        for answer, idx in answers:
            r = host.post(f"/api/rooms/{code}/answers", json={"question_index": idx, "answer": answer})
            self.assertEqual(r.status_code, 200)
        resp = host.post(f"/api/rooms/{code}/calculate")
        self.assertEqual(resp.status_code, 200)
        result = resp.get_json()["result"]
        self.assertFalse(result["success"])
        self.assertEqual(result["positive"], 4)
        self.assertEqual(result["negative"], 3)
        self.assertIn("не смог пережить катастрофу", result["message"])
        page = clients["Guest"].get(f"/results/{code}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("ПРОВАЛ", page.get_data(as_text=True))

    def test_11_leave_lobby_and_room_close(self):
        host, _ = self.make_user("Хозяин")
        guest, _ = self.make_user("Гость")
        code, _ = self.create_room(host)
        self.join_room(guest, code)
        host_sio = self.connect_socket(host)
        guest_sio = self.connect_socket(guest)
        self.subscribe(host_sio, code)
        self.subscribe(guest_sio, code)
        host_sio.get_received()
        guest_sio.get_received()

        # Игрок выходит из лобби — у ведущего обновляется список.
        resp = guest.post(f"/api/rooms/{code}/leave")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()["closed"])
        events = host_sio.get_received()
        latest = next(ev for ev in events if ev["name"] == "room_state")["args"][0]
        self.assertEqual(latest["room"]["participants_count"], 1)
        self.assertEqual(guest.get(f"/api/rooms/{code}/state").status_code, 403)

        # Игрок может вернуться по ссылке-приглашению, пока комната в ожидании.
        self.join_room(guest, code)
        self.assertEqual(host.get(f"/api/rooms/{code}/state").get_json()["room"]["participants_count"], 2)

        # Уход ведущего закрывает комнату для всех.
        guest_sio.get_received()
        resp = host.post(f"/api/rooms/{code}/leave")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["closed"])
        closed = self.received_payloads(guest_sio, "room_closed")
        self.assertTrue(closed)
        self.assertEqual(closed[0]["room_code"], code)
        self.assertEqual(guest.get(f"/api/rooms/{code}/state").status_code, 404)
        self.assertEqual(guest.get(f"/join/{code}").status_code, 404)

    def test_12_two_rooms_isolation(self):
        a1, _ = self.make_user("A1")
        a2, _ = self.make_user("A2")
        b1, _ = self.make_user("B1")
        b2, _ = self.make_user("B2")
        code_a, _ = self.create_room(a1)
        self.join_room(a2, code_a)
        code_b, _ = self.create_room(b1)
        self.join_room(b2, code_b)
        self.assertNotEqual(code_a, code_b)

        a1_sio = self.connect_socket(a1)
        a2_sio = self.connect_socket(a2)
        b1_sio = self.connect_socket(b1)
        b2_sio = self.connect_socket(b2)
        self.subscribe(a1_sio, code_a)
        self.subscribe(a2_sio, code_a)
        self.subscribe(b1_sio, code_b)
        self.subscribe(b2_sio, code_b)
        for sio in (a1_sio, a2_sio, b1_sio, b2_sio):
            sio.get_received()

        # Действия в комнате A не доходят до комнаты B.
        self.assertEqual(a1.post(f"/api/rooms/{code_a}/start").status_code, 200)
        a2_names = [ev["name"] for ev in a2_sio.get_received()]
        self.assertIn("game_started", a2_names)
        self.assertIn("room_state", a2_names)
        self.assertEqual(b1_sio.get_received(), [])
        self.assertEqual(b2_sio.get_received(), [])

        self.assertEqual(a1.post(f"/api/rooms/{code_a}/reveal", json={"trait": "profession"}).status_code, 200)
        self.assertIn("trait_revealed", [ev["name"] for ev in a2_sio.get_received()])
        self.assertEqual(b1_sio.get_received(), [])
        self.assertEqual(b2_sio.get_received(), [])

        # B1 не может читать состояние или подписаться на комнату A.
        self.assertEqual(b1.get(f"/api/rooms/{code_a}/state").status_code, 403)
        b1_sio.emit("subscribe_room", {"room_code": code_a})
        b1_events = b1_sio.get_received()
        self.assertFalse(any(ev["name"] == "room_state" for ev in b1_events))
        self.assertTrue(any(ev["name"] == "error" for ev in b1_events))
        # При этом у B1 не появилось чужих данных в уже отрисованной комнате B.
        b1_state = b1.get(f"/api/rooms/{code_b}/state").get_json()
        self.assertEqual(b1_state["room"]["code"], code_b)
        self.assertEqual(b1_state["room"]["status"], "WAITING")

    def test_13_admin_actions_rejected_for_non_host_and_wrong_states(self):
        code, clients, users = self.setup_started_game()
        host, guest = clients["Host"], clients["Guest"]
        # Завершение и исключение — только ведущий.
        self.assertEqual(guest.post(f"/api/rooms/{code}/finish").status_code, 403)
        self.assertEqual(
            guest.post(f"/api/rooms/{code}/eliminate", json={"participant_id": 1}).status_code,
            403,
        )
        # Исключение до старта невозможно.
        host2, _ = self.make_user("ВторойХост")
        guest2, _ = self.make_user("ВторойГость")
        code2, _ = self.create_room(host2)
        self.join_room(guest2, code2)
        state2 = host2.get(f"/api/rooms/{code2}/state").get_json()
        target = next(p for p in state2["participants"] if p["name"] == "ВторойГость")
        resp = host2.post(f"/api/rooms/{code2}/eliminate", json={"participant_id": target["id"]})
        self.assertEqual(resp.status_code, 409)
        # Опросник недоступен до завершения игры.
        resp = host.post(f"/api/rooms/{code}/answers", json={"question_index": 0, "answer": "yes"})
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(host.post(f"/api/rooms/{code}/calculate").status_code, 409)
        # Некорректный код комнаты.
        self.assertEqual(host.get("/api/rooms/NOPE00/state").status_code, 404)
        # Завершение игры ведущим не затрагивает другую комнату.
        self.assertEqual(host.post(f"/api/rooms/{code}/finish").status_code, 200)
        # Комната завершена: состояние другой комнаты не затронуто.
        self.assertEqual(host2.get(f"/api/rooms/{code2}/state").get_json()["room"]["status"], "WAITING")

    def test_14_modifiers_private_notifications_and_logical_names(self):
        code, clients, users = self.setup_started_game(("Host", "Guest", "Third"))
        host, guest, third = clients["Host"], clients["Guest"], clients["Third"]
        # Для этого теста отключаем особые эффекты (например, кражу), проверяем обычное нажатие.
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE character_modifiers SET effect = ''")
        conn.commit()
        conn.close()
        host_state = host.get(f"/api/rooms/{code}/state").get_json()
        guest_state = guest.get(f"/api/rooms/{code}/state").get_json()
        third_state = third.get(f"/api/rooms/{code}/state").get_json()
        option_pairs = {
            (str(item["name"]).strip(), str(item["description"]).strip())
            for item in MODIFIER_OPTIONS
        }

        def self_participant(state):
            return next(p for p in state["participants"] if p["id"] == state["me"]["participant_id"])

        # Каждый игрок получает в state только свои 2 модификатора: логичное название + описание.
        all_modifier_ids = set()
        for state in (host_state, guest_state, third_state):
            own = self_participant(state)
            modifiers = own["modifiers"]
            self.assertEqual(len(modifiers), 2)
            self.assertEqual([m["slot"] for m in modifiers], [0, 1])
            for modifier in modifiers:
                self.assertIsInstance(modifier["id"], int)
                all_modifier_ids.add(modifier["id"])
                self.assertIn((modifier["text"], modifier["description"]), option_pairs)
                self.assertFalse(modifier["used"])
                # Название больше не является случайной 10-буквенной строкой.
                self.assertFalse(
                    len(modifier["text"]) == 10 and set(modifier["text"]) <= set("АБС")
                )
            # Два модификатора игрока различаются (названия могут совпадать при разных описаниях).
            self.assertEqual(
                len({(m["text"], m["description"]) for m in modifiers}), 2
            )
            self.assertEqual(len({m["description"] for m in modifiers}), 2)
            # Чужие модификаторы не передаются вообще.
            for participant in state["participants"]:
                if participant["id"] != state["me"]["participant_id"]:
                    self.assertEqual(participant["modifiers"], [])
        self.assertEqual(len(all_modifier_ids), 6)

        host_own = self_participant(host_state)["modifiers"]
        guest_own = self_participant(guest_state)["modifiers"]
        host_modifier = host_own[0]
        host_modifier_2 = host_own[1]
        guest_modifier = guest_own[0]
        guest_modifier_2 = guest_own[1]

        # Страница гостя содержит только его модификаторы, в виде таблицы с кнопками «выбрать».
        guest_page_resp = guest.get(f"/game/{code}")
        guest_html = guest_page_resp.get_data(as_text=True)
        page_state = extract_state(guest_html)
        host_row_in_page = next(p for p in page_state["participants"] if p["name"] == "Host")
        guest_row_in_page = next(p for p in page_state["participants"] if p["name"] == "Guest")
        self.assertEqual(host_row_in_page["modifiers"], [])
        self.assertEqual(len(guest_row_in_page["modifiers"]), 2)
        for modifier in guest_own:
            self.assertIn(modifier["text"], guest_html)
            self.assertIn(modifier["description"], guest_html)
        self.assertEqual(guest_html.count(">выбрать</button>"), 2)

        # Обновление и повторный /create не перегенерируют модификаторы.
        host_own_snapshot = [
            (m["id"], m["text"], m["description"], m["used"]) for m in host_own
        ]
        guest.get(f"/game/{code}")
        host.get("/create")
        fresh_state = host.get(f"/api/rooms/{code}/state").get_json()
        fresh_own = [
            (m["id"], m["text"], m["description"], m["used"])
            for m in self_participant(fresh_state)["modifiers"]
        ]
        self.assertEqual(host_own_snapshot, fresh_own)

        ids = {p["name"]: p["id"] for p in host_state["participants"]}

        host_sio = self.connect_socket(host)
        guest_sio = self.connect_socket(guest)
        third_sio = self.connect_socket(third)
        self.subscribe(host_sio, code)
        self.subscribe(guest_sio, code)
        self.subscribe(third_sio, code)
        for sio in (host_sio, guest_sio, third_sio):
            sio.get_received()

        # Нельзя нажимать чужие модификаторы, даже зная их id.
        resp = guest.post(f"/api/rooms/{code}/modifiers/{host_modifier['id']}/press")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.get_json()["code"], "not_modifier_owner")
        resp = host.post(f"/api/rooms/{code}/modifiers/{guest_modifier['id']}/press")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.get_json()["code"], "not_modifier_owner")
        for sio in (host_sio, guest_sio, third_sio):
            self.assertEqual(sio.get_received(), [])

        # Владелец нажимает свой модификатор.
        resp = guest.post(f"/api/rooms/{code}/modifiers/{guest_modifier['id']}/press")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertTrue(body["changed"])
        self.assertTrue(body["modifier"]["used"])
        self.assertEqual(body["modifier"]["name"], guest_modifier["text"])
        self.assertEqual(body["modifier"]["text"], guest_modifier["text"])
        self.assertEqual(body["modifier"]["description"], guest_modifier["description"])
        self.assertEqual(body["modifier"]["participant_name"], "Guest")
        event_state = body["state"]
        guest_row = next(p for p in event_state["participants"] if p["name"] == "Guest")
        self.assertTrue(guest_row["modifiers"][0]["used"])
        self.assertFalse(guest_row["modifiers"][1]["used"])
        self.assertEqual(
            next(p for p in event_state["participants"] if p["name"] == "Host")["modifiers"], []
        )

        # Уведомление о нажатии получают все участники комнаты, но состояние с модификаторами —
        # только владелец. В событии только нажатый модификатор, без второго модификатора гостя.
        for observer_sio in (host_sio, third_sio):
            events = observer_sio.get_received()
            event_names = [ev["name"] for ev in events]
            self.assertIn("modifier_pressed", event_names)
            self.assertNotIn("room_state", event_names)
            pressed = next(ev for ev in events if ev["name"] == "modifier_pressed")["args"][0]
            self.assertEqual(pressed["room_code"], code)
            self.assertEqual(pressed["participant_id"], ids["Guest"])
            self.assertEqual(pressed["participant_name"], "Guest")
            self.assertEqual(pressed["modifier_id"], guest_modifier["id"])
            self.assertEqual(pressed["slot"], 0)
            self.assertEqual(pressed["modifier_name"], guest_modifier["text"])
            self.assertEqual(pressed["description"], guest_modifier["description"])
            dumped = json.dumps(events, ensure_ascii=False)
            self.assertNotIn(guest_modifier_2["text"], dumped)
            self.assertNotIn(guest_modifier_2["description"], dumped)

        guest_events = guest_sio.get_received()
        self.assertIn("modifier_pressed", [ev["name"] for ev in guest_events])
        self.assertIn("room_state", [ev["name"] for ev in guest_events])
        guest_after = next(ev for ev in guest_events if ev["name"] == "room_state")["args"][0]
        self.assertTrue(
            next(p for p in guest_after["participants"] if p["name"] == "Guest")["modifiers"][0]["used"]
        )
        # Чужие модификаторы по-прежнему не попадают в state.
        host_state_after_guest_press = host.get(f"/api/rooms/{code}/state").get_json()
        self.assertEqual(
            next(p for p in host_state_after_guest_press["participants"] if p["name"] == "Guest")["modifiers"],
            [],
        )

        # Повторное нажатие не меняет состояние и не шлёт уведомлений.
        for sio in (host_sio, guest_sio, third_sio):
            sio.get_received()
        resp = guest.post(f"/api/rooms/{code}/modifiers/{guest_modifier['id']}/press")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()["changed"])
        for sio in (host_sio, guest_sio, third_sio):
            self.assertEqual(sio.get_received(), [])

        # Ведущий нажимает свой модификатор: уведомление получают все, room_state — только он.
        resp = host.post(f"/api/rooms/{code}/modifiers/{host_modifier['id']}/press")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["changed"])
        host_events = host_sio.get_received()
        self.assertIn("modifier_pressed", [ev["name"] for ev in host_events])
        self.assertIn("room_state", [ev["name"] for ev in host_events])
        host_pressed = next(ev for ev in host_events if ev["name"] == "modifier_pressed")["args"][0]
        self.assertEqual(host_pressed["participant_name"], "Host")
        self.assertEqual(host_pressed["modifier_name"], host_modifier["text"])
        self.assertEqual(host_pressed["description"], host_modifier["description"])
        for observer_sio in (guest_sio, third_sio):
            events = observer_sio.get_received()
            self.assertIn("modifier_pressed", [ev["name"] for ev in events])
            self.assertNotIn("room_state", [ev["name"] for ev in events])
            payload = next(ev for ev in events if ev["name"] == "modifier_pressed")["args"][0]
            self.assertEqual(payload["participant_name"], "Host")
            self.assertEqual(payload["modifier_name"], host_modifier["text"])

        # Несуществующий модификатор и отсутствие входа.
        self.assertEqual(host.post(f"/api/rooms/{code}/modifiers/999999/press").status_code, 404)
        anon = app.test_client()
        self.assertEqual(
            anon.post(f"/api/rooms/{code}/modifiers/{guest_modifier_2['id']}/press").status_code,
            401,
        )
        # Модификатор из другой комнаты недоступен.
        other_host, _ = self.make_user("ДругойХост")
        other_guest, _ = self.make_user("ДругойГость")
        other_code, _ = self.create_room(other_host)
        self.join_room(other_guest, other_code)
        other_host.post(f"/api/rooms/{other_code}/start")
        other_state = other_host.get(f"/api/rooms/{other_code}/state").get_json()
        other_mod = self_participant(other_state)["modifiers"][0]
        self.assertEqual(
            guest.post(f"/api/rooms/{code}/modifiers/{other_mod['id']}/press").status_code, 404
        )

        # Исключённый игрок не может нажимать свои модификаторы, но свои данные всё ещё видит.
        resp = host.post(f"/api/rooms/{code}/eliminate", json={"participant_id": ids["Guest"]})
        self.assertEqual(resp.status_code, 200)
        for sio in (host_sio, guest_sio, third_sio):
            sio.get_received()
        resp = guest.post(f"/api/rooms/{code}/modifiers/{guest_modifier_2['id']}/press")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.get_json()["code"], "eliminated")
        for sio in (host_sio, guest_sio, third_sio):
            self.assertEqual(sio.get_received(), [])
        guest_state_now = guest.get(f"/api/rooms/{code}/state").get_json()
        guest_row_now = next(p for p in guest_state_now["participants"] if p["name"] == "Guest")
        self.assertEqual(len(guest_row_now["modifiers"]), 2)
        self.assertFalse(guest_row_now["modifiers"][1]["used"])
        host_state_now = host.get(f"/api/rooms/{code}/state").get_json()
        self.assertEqual(
            next(p for p in host_state_now["participants"] if p["name"] == "Guest")["modifiers"],
            [],
        )

        # Уведомление о нажатии ведущего получает и исключённый игрок (только уведомление).
        resp = host.post(f"/api/rooms/{code}/modifiers/{host_modifier_2['id']}/press")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["changed"])
        guest_events = guest_sio.get_received()
        self.assertIn("modifier_pressed", [ev["name"] for ev in guest_events])
        self.assertNotIn("room_state", [ev["name"] for ev in guest_events])
        eliminated_notice = next(
            ev for ev in guest_events if ev["name"] == "modifier_pressed"
        )["args"][0]
        self.assertEqual(eliminated_notice["participant_name"], "Host")
        self.assertEqual(eliminated_notice["modifier_name"], host_modifier_2["text"])
        self.assertEqual(eliminated_notice["description"], host_modifier_2["description"])

        # В завершённой игре модификаторы недоступны; в комнате ожидания тоже.
        self.assertEqual(host.post(f"/api/rooms/{code}/finish").status_code, 200)
        resp = host.post(f"/api/rooms/{code}/modifiers/{host_modifier['id']}/press")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.get_json()["code"], "not_playing")
        wait_host, _ = self.make_user("Ожидающий")
        wait_code, _ = self.create_room(wait_host)
        resp = wait_host.post(f"/api/rooms/{wait_code}/modifiers/1/press")
        self.assertEqual(resp.status_code, 409)

    def test_15_host_edits_traits_from_arrays(self):
        code, clients, users = self.setup_started_game(("Host", "Guest", "Third"))
        host, guest, third = clients["Host"], clients["Guest"], clients["Third"]
        host_state = host.get(f"/api/rooms/{code}/state").get_json()
        guest_state = guest.get(f"/api/rooms/{code}/state").get_json()
        third_state = third.get(f"/api/rooms/{code}/state").get_json()

        health_pool = [str(v) for v in CHARACTERISTICS["health"]]
        # Списки допустимых значений получает только ведущий.
        self.assertEqual(set(host_state["trait_options"].keys()), set(CHARACTERISTICS.keys()))
        self.assertEqual(host_state["trait_options"]["health"], health_pool)
        self.assertEqual(guest_state["trait_options"], {})
        self.assertEqual(third_state["trait_options"], {})

        ids = {p["name"]: p["id"] for p in host_state["participants"]}
        host_own_health = next(
            p for p in host_state["participants"] if p["id"] == host_state["me"]["participant_id"]
        )["traits"]["health"]["value"]
        guest_own_health = next(
            p for p in guest_state["participants"] if p["id"] == guest_state["me"]["participant_id"]
        )["traits"]["health"]["value"]
        third_own_health = next(
            p for p in third_state["participants"] if p["id"] == third_state["me"]["participant_id"]
        )["traits"]["health"]["value"]
        new_guest_health = next(
            v
            for v in health_pool
            if v not in (host_own_health, guest_own_health, third_own_health)
        )

        # Обычный игрок не может редактировать таблицу.
        resp = guest.post(
            f"/api/rooms/{code}/traits/edit",
            json={"participant_id": ids["Guest"], "trait": "health", "value": new_guest_health},
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.get_json()["code"], "host_only")

        # Нельзя поставить значение не из массива, неизвестную характеристику,
        # несуществующего участника.
        resp = host.post(
            f"/api/rooms/{code}/traits/edit",
            json={"participant_id": ids["Guest"], "trait": "health", "value": "Не из списка"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "invalid_value")
        resp = host.post(
            f"/api/rooms/{code}/traits/edit",
            json={"participant_id": ids["Guest"], "trait": "unknown", "value": new_guest_health},
        )
        self.assertEqual(resp.status_code, 400)
        resp = host.post(
            f"/api/rooms/{code}/traits/edit",
            json={"participant_id": 999999, "trait": "health", "value": new_guest_health},
        )
        self.assertEqual(resp.status_code, 404)

        host_sio = self.connect_socket(host)
        guest_sio = self.connect_socket(guest)
        third_sio = self.connect_socket(third)
        self.subscribe(host_sio, code)
        self.subscribe(guest_sio, code)
        self.subscribe(third_sio, code)
        for sio in (host_sio, guest_sio, third_sio):
            sio.get_received()

        # Ведущий меняет скрытое здоровье гостя на значение из массива.
        resp = host.post(
            f"/api/rooms/{code}/traits/edit",
            json={"participant_id": ids["Guest"], "trait": "health", "value": new_guest_health},
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertTrue(resp.get_json()["changed"])

        # Владелец видит обновлённое значение, но оно остаётся скрытым (revealed=False).
        guest_now = guest.get(f"/api/rooms/{code}/state").get_json()
        guest_self = next(
            p for p in guest_now["participants"] if p["id"] == guest_now["me"]["participant_id"]
        )
        self.assertEqual(guest_self["traits"]["health"]["value"], new_guest_health)
        self.assertFalse(guest_self["traits"]["health"]["revealed"])
        # Ведущий и третий участник не получают скрытое значение.
        host_after = resp.get_json()["state"]
        self.assertIsNone(
            next(p for p in host_after["participants"] if p["name"] == "Guest")["traits"]["health"]["value"]
        )
        third_now = third.get(f"/api/rooms/{code}/state").get_json()
        self.assertIsNone(
            next(p for p in third_now["participants"] if p["name"] == "Guest")["traits"]["health"]["value"]
        )

        # Событие trait_edited не содержит значения; сокет ведущего не получает новое скрытое значение.
        host_events = host_sio.get_received()
        edited_events = [ev for ev in host_events if ev["name"] == "trait_edited"]
        self.assertTrue(edited_events)
        payload = edited_events[0]["args"][0]
        self.assertEqual(payload["participant_id"], ids["Guest"])
        self.assertEqual(payload["trait"], "health")
        self.assertNotIn("value", payload)
        host_state_event = next(ev for ev in host_events if ev["name"] == "room_state")["args"][0]
        self.assertIsNone(
            next(p for p in host_state_event["participants"] if p["name"] == "Guest")["traits"]["health"]["value"]
        )
        # А сам гость получает своё новое значение.
        guest_events = guest_sio.get_received()
        guest_state_event = next(ev for ev in guest_events if ev["name"] == "room_state")["args"][0]
        guest_self_event = next(
            p for p in guest_state_event["participants"] if p["id"] == guest_state_event["me"]["participant_id"]
        )
        self.assertEqual(guest_self_event["traits"]["health"]["value"], new_guest_health)
        third_events = third_sio.get_received()
        third_state_event = next(
            ev for ev in third_events if ev["name"] == "room_state"
        )["args"][0]
        self.assertIsNone(
            next(
                p for p in third_state_event["participants"] if p["name"] == "Guest"
            )["traits"]["health"]["value"]
        )

        # Повторная установка того же значения — без изменений и без события.
        host_sio.get_received()
        resp = host.post(
            f"/api/rooms/{code}/traits/edit",
            json={"participant_id": ids["Guest"], "trait": "health", "value": new_guest_health},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()["changed"])
        self.assertNotIn("trait_edited", [ev["name"] for ev in host_sio.get_received()])

        # Ведущий может менять и свою характеристику.
        other_health = next(v for v in health_pool if v != host_own_health)
        resp = host.post(
            f"/api/rooms/{code}/traits/edit",
            json={
                "participant_id": host_state["me"]["participant_id"],
                "trait": "health",
                "value": other_health,
            },
        )
        self.assertEqual(resp.status_code, 200)
        host_self_now = next(
            p for p in resp.get_json()["state"]["participants"] if p["name"] == "Host"
        )
        self.assertEqual(host_self_now["traits"]["health"]["value"], other_health)
        guest_view = guest.get(f"/api/rooms/{code}/state").get_json()
        self.assertIsNone(
            next(p for p in guest_view["participants"] if p["name"] == "Host")["traits"]["health"]["value"]
        )

        # Раскрытая характеристика при редактировании остаётся раскрытой и обновляется у всех.
        resp = guest.post(f"/api/rooms/{code}/reveal", json={"trait": "health"})
        self.assertEqual(resp.status_code, 200)
        revealed_guest = next(
            p for p in resp.get_json()["state"]["participants"] if p["name"] == "Guest"
        )
        self.assertEqual(revealed_guest["traits"]["health"]["value"], new_guest_health)
        self.assertTrue(revealed_guest["traits"]["health"]["revealed"])
        another_health = next(
            v for v in health_pool if v not in (new_guest_health, host_own_health)
        )
        host_sio.get_received()
        third_sio.get_received()
        resp = host.post(
            f"/api/rooms/{code}/traits/edit",
            json={"participant_id": ids["Guest"], "trait": "health", "value": another_health},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["changed"])
        for viewer_client in (host, guest, third):
            view = viewer_client.get(f"/api/rooms/{code}/state").get_json()
            guest_row = next(p for p in view["participants"] if p["name"] == "Guest")
            self.assertEqual(guest_row["traits"]["health"]["value"], another_health)
            self.assertTrue(guest_row["traits"]["health"]["revealed"])
        third_after = next(
            ev for ev in third_sio.get_received() if ev["name"] == "room_state"
        )["args"][0]
        self.assertEqual(
            next(p for p in third_after["participants"] if p["name"] == "Guest")["traits"]["health"]["value"],
            another_health,
        )

        # Нельзя редактировать участника из другой комнаты.
        other_host, _ = self.make_user("ВнешнийВедущий")
        other_guest, _ = self.make_user("ВнешнийИгрок")
        other_code, _ = self.create_room(other_host)
        self.join_room(other_guest, other_code)
        other_host.post(f"/api/rooms/{other_code}/start")
        other_state = other_host.get(f"/api/rooms/{other_code}/state").get_json()
        resp = host.post(
            f"/api/rooms/{code}/traits/edit",
            json={
                "participant_id": other_state["participants"][1]["id"],
                "trait": "health",
                "value": another_health,
            },
        )
        self.assertEqual(resp.status_code, 404)

        # В комнате ожидания и после завершения игры редактирование недоступно.
        wait_host, _ = self.make_user("ЖдущийВедущий")
        wait_guest, _ = self.make_user("ЖдущийИгрок")
        wait_code, _ = self.create_room(wait_host)
        self.join_room(wait_guest, wait_code)
        wait_state = wait_host.get(f"/api/rooms/{wait_code}/state").get_json()
        wait_guest_id = wait_state["participants"][1]["id"]
        resp = wait_host.post(
            f"/api/rooms/{wait_code}/traits/edit",
            json={"participant_id": wait_guest_id, "trait": "health", "value": new_guest_health},
        )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(host.post(f"/api/rooms/{code}/finish").status_code, 200)
        resp = host.post(
            f"/api/rooms/{code}/traits/edit",
            json={"participant_id": ids["Guest"], "trait": "health", "value": new_guest_health},
        )
        self.assertEqual(resp.status_code, 409)

    def test_16_persistence_across_restart(self):
        code, clients, users = self.setup_started_game(("Host", "Guest"))
        host = clients["Host"]
        host.post(f"/api/rooms/{code}/reveal", json={"trait": "profession"})
        host.post(f"/api/rooms/{code}/finish")
        for idx in range(7):
            host.post(f"/api/rooms/{code}/answers", json={"question_index": idx, "answer": "yes"})
        before = host.post(f"/api/rooms/{code}/calculate").get_json()["state"]
        before_date = before["room"]["survival_date"]
        before_modifiers = next(
            p for p in before["participants"] if p["id"] == before["me"]["participant_id"]
        )["modifiers"]
        self.assertEqual(len(before_modifiers), 2)
        self.assertTrue(all(m["description"] for m in before_modifiers))

        # Новый экземпляр приложения с тем же файлом БД и тем же секретом = рестарт.
        class RestartConfig(Config):
            TESTING = True
            DATABASE_PATH = self.db_path

        restarted_app = create_app(RestartConfig)
        new_client = restarted_app.test_client()
        login = new_client.post("/api/auth/login", json={"name": "Host"})
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.get_json()["user"]["id"], users["Host"]["id"])
        page = new_client.get(f"/results/{code}")
        self.assertEqual(page.status_code, 200)
        state = extract_state(page.get_data(as_text=True))
        self.assertEqual(state["room"]["status"], "FINISHED")
        self.assertEqual(state["room"]["survival_date"], before_date)
        self.assertTrue(state["questionnaire"]["result"]["success"])
        self.assertEqual(state["questionnaire"]["result"]["positive"], 7)
        revealed = next(p for p in state["participants"] if p["name"] == "Host")["traits"]["profession"]
        self.assertTrue(revealed["revealed"])
        after_modifiers = next(
            p for p in state["participants"] if p["id"] == state["me"]["participant_id"]
        )["modifiers"]
        self.assertEqual(
            [(m["id"], m["text"], m["description"], m["used"]) for m in before_modifiers],
            [(m["id"], m["text"], m["description"], m["used"]) for m in after_modifiers],
        )
        # Возвращаем глобальный SocketIO на исходное приложение для чистоты окружения.
        socketio.init_app(app)


    def test_17_new_trait_backfilled_without_changing_others(self):
        code, clients, users = self.setup_started_game(("Host", "Guest"))
        host = clients["Host"]
        conn = sqlite3.connect(self.db_path)
        rows_before = conn.execute(
            """
            SELECT p.id, ct.trait_key, ct.value, ct.is_revealed
            FROM character_traits ct
            JOIN participants p ON p.id = ct.participant_id
            ORDER BY p.id, ct.trait_key
            """
        ).fetchall()
        self.assertTrue(any(row[1] == "build" for row in rows_before))
        # Имитируем игру, начатую до появления столбца «Телосложение».
        conn.execute("DELETE FROM character_traits WHERE trait_key = 'build'")
        conn.commit()
        self.assertEqual(
            conn.execute(
                "SELECT COUNT(*) FROM character_traits WHERE trait_key = 'build'"
            ).fetchone()[0],
            0,
        )
        conn.close()

        with app.app_context():
            game_service.ensure_missing_traits()
            # Повторный вызов безопасен и ничего не дублирует.
            game_service.ensure_missing_traits()

        conn = sqlite3.connect(self.db_path)
        rows_after = conn.execute(
            """
            SELECT p.id, ct.trait_key, ct.value, ct.is_revealed
            FROM character_traits ct
            JOIN participants p ON p.id = ct.participant_id
            ORDER BY p.id, ct.trait_key
            """
        ).fetchall()
        conn.close()
        after_map = {(pid, key): (value, revealed) for pid, key, value, revealed in rows_after}
        # Все остальные значения и статусы открытости не изменились.
        for pid, key, value, revealed in rows_before:
            if key != "build":
                self.assertEqual(after_map[(pid, key)], (value, revealed))
        build_rows = [row for row in rows_after if row[1] == "build"]
        self.assertEqual(len(build_rows), 2)
        for _pid, _key, value, revealed in build_rows:
            self.assertIn(value, CHARACTERISTICS["build"])
            self.assertEqual(revealed, 0)

        # В таблице столбцы идут в заданном порядке.
        state = host.get(f"/api/rooms/{code}/state").get_json()
        meta_keys = [m["key"] for m in state["traits_meta"]]
        self.assertEqual(
            meta_keys,
            [
                "biology",
                "age",
                "build",
                "health",
                "profession",
                "hobby",
                "phobia",
                "facts",
                "additional",
            ],
        )
        for participant in state["participants"]:
            self.assertIn("build", participant["traits"])
            if participant["id"] == state["me"]["participant_id"]:
                self.assertIn(participant["traits"]["build"]["value"], CHARACTERISTICS["build"])
            else:
                self.assertIsNone(participant["traits"]["build"]["value"])  # чужое скрыто


    def _traits_for_code(self, code):
        conn = sqlite3.connect(self.db_path)
        try:
            rows = conn.execute(
                """
                SELECT p.id, ct.trait_key, ct.value
                FROM character_traits ct
                JOIN participants p ON p.id = ct.participant_id
                JOIN rooms r ON r.id = p.room_id
                WHERE r.code = ?
                ORDER BY p.id, ct.trait_key
                """,
                (code,),
            ).fetchall()
        finally:
            conn.close()
        by_key = {}
        for _pid, key, value in rows:
            by_key.setdefault(key, []).append(value)
        return by_key

    def test_18_unique_traits_for_less_than_six_players(self):
        # 5 участников (< 6): все столбцы, кроме телосложения, без повторов.
        code, _clients, _users = self.setup_started_game(
            ("Host", "P1", "P2", "P3", "P4")
        )
        by_key = self._traits_for_code(code)
        self.assertEqual(set(by_key.keys()), set(CHARACTERISTICS.keys()))
        for key, values in by_key.items():
            self.assertEqual(len(values), 5, key)
            if key in TRAITS_ALLOWED_TO_REPEAT:
                for value in values:
                    self.assertIn(value, CHARACTERISTICS[key])
            else:
                self.assertEqual(len(set(values)), 5, f"повтор в столбце {key}: {values}")

        # При 6 участниках ограничение уже не действует (проверяем на пуле из 1 значения).
        original_hobby = CHARACTERISTICS["hobby"]
        CHARACTERISTICS["hobby"] = ["Единственное хобби"]
        try:
            code6, _clients6, _users6 = self.setup_started_game(
                ("Host6", "P61", "P62", "P63", "P64", "P65")
            )
            by_key6 = self._traits_for_code(code6)
            self.assertEqual(by_key6["hobby"], ["Единственное хобби"] * 6)
            self.assertEqual(len(by_key6["build"]), 6)

            # При 5 участниках с таким же маленьким пулом старт невозможен:
            # сервер сообщает, что не хватает уникальных значений.
            host5, _ = self.make_user("Host5")
            code5, _ = self.create_room(host5)
            for idx in range(4):
                guest, _ = self.make_user(f"G5_{idx}")
                self.join_room(guest, code5)
            resp = host5.post(f"/api/rooms/{code5}/start")
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(resp.get_json()["code"], "not_enough_unique_values")
            # Транзакция откатилась: комната осталась в ожидании, характеристики не созданы.
            room_state = host5.get(f"/api/rooms/{code5}/state").get_json()
            self.assertEqual(room_state["room"]["status"], "WAITING")
            self.assertEqual(self._traits_for_code(code5), {})
        finally:
            CHARACTERISTICS["hobby"] = original_hobby


    def test_19_steal_item_modifier(self):
        steal_option = next(
            item for item in MODIFIER_OPTIONS if item.get("effect") == STEAL_ITEM_EFFECT
        )
        normal_option = next(item for item in MODIFIER_OPTIONS if not item.get("effect"))
        code, clients, users = self.setup_started_game(("Host", "Guest", "Third"))
        host, guest, third = clients["Host"], clients["Guest"], clients["Third"]

        host_state = host.get(f"/api/rooms/{code}/state").get_json()
        guest_state = guest.get(f"/api/rooms/{code}/state").get_json()
        ids = {p["name"]: p["id"] for p in host_state["participants"]}
        guest_mods = next(
            p for p in guest_state["participants"] if p["id"] == guest_state["me"]["participant_id"]
        )["modifiers"]
        steal_modifier_id = guest_mods[0]["id"]
        second_modifier_id = guest_mods[1]["id"]

        inventory_values = list(
            dict.fromkeys(str(v) for v in CHARACTERISTICS[INVENTORY_TRAIT_KEY] if str(v).strip())
        )
        guest_item, host_item, third_item = inventory_values[0], inventory_values[1], inventory_values[2]

        conn = sqlite3.connect(self.db_path)
        # Имитируем старую запись без эффекта — sync_modifier_names должен её обновить.
        conn.execute(
            "UPDATE character_modifiers SET text = ?, description = ?, effect = '', is_used = 0 WHERE id = ?",
            ("АБСАБСАБСА", steal_option["description"], steal_modifier_id),
        )
        conn.execute(
            "UPDATE character_modifiers SET text = ?, description = ?, effect = '', is_used = 0 WHERE id = ?",
            (normal_option["name"], normal_option["description"], second_modifier_id),
        )
        conn.execute(
            "UPDATE character_traits SET value = ?, is_revealed = 0 WHERE participant_id = ? AND trait_key = ?",
            (guest_item, ids["Guest"], INVENTORY_TRAIT_KEY),
        )
        conn.execute(
            "UPDATE character_traits SET value = ?, is_revealed = 1 WHERE participant_id = ? AND trait_key = ?",
            (host_item, ids["Host"], INVENTORY_TRAIT_KEY),
        )
        conn.execute(
            "UPDATE character_traits SET value = ?, is_revealed = 0 WHERE participant_id = ? AND trait_key = ?",
            (third_item, ids["Third"], INVENTORY_TRAIT_KEY),
        )
        conn.commit()
        conn.close()

        with app.app_context():
            game_service.sync_modifier_names()

        guest_state = guest.get(f"/api/rooms/{code}/state").get_json()
        guest_mods = next(
            p for p in guest_state["participants"] if p["id"] == guest_state["me"]["participant_id"]
        )["modifiers"]
        self.assertEqual(guest_mods[0]["effect"], STEAL_ITEM_EFFECT)
        self.assertEqual(guest_mods[0]["text"], steal_option["name"])
        self.assertEqual(guest_mods[1]["effect"], "")
        self.assertEqual(guest_mods[1]["text"], normal_option["name"])

        def inventory_of(client, participant_id):
            state = client.get(f"/api/rooms/{code}/state").get_json()
            return next(p for p in state["participants"] if p["id"] == participant_id)["traits"][
                INVENTORY_TRAIT_KEY
            ]

        host_sio = self.connect_socket(host)
        guest_sio = self.connect_socket(guest)
        third_sio = self.connect_socket(third)
        self.subscribe(host_sio, code)
        self.subscribe(guest_sio, code)
        self.subscribe(third_sio, code)
        for sio in (host_sio, guest_sio, third_sio):
            sio.get_received()

        # Обычный модификатор не ворует, даже если передать target_participant_id.
        resp = guest.post(
            f"/api/rooms/{code}/modifiers/{second_modifier_id}/press",
            json={"target_participant_id": ids["Host"]},
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertTrue(body["changed"])
        self.assertEqual(body["modifier"]["effect"], "")
        self.assertIsNone(body["modifier"]["target_name"])
        self.assertEqual(inventory_of(guest, ids["Guest"])["value"], guest_item)
        self.assertEqual(inventory_of(host, ids["Host"])["value"], host_item)
        for sio in (host_sio, guest_sio, third_sio):
            sio.get_received()

        # Ошибки выбора цели: нет цели, своя цель, несуществующий игрок.
        resp = guest.post(f"/api/rooms/{code}/modifiers/{steal_modifier_id}/press")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "target_required")
        resp = guest.post(
            f"/api/rooms/{code}/modifiers/{steal_modifier_id}/press",
            json={"target_participant_id": ids["Guest"]},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "cannot_target_self")
        resp = guest.post(
            f"/api/rooms/{code}/modifiers/{steal_modifier_id}/press",
            json={"target_participant_id": 999999},
        )
        self.assertEqual(resp.status_code, 404)
        # Чужой модификатор нажать нельзя.
        resp = host.post(
            f"/api/rooms/{code}/modifiers/{steal_modifier_id}/press",
            json={"target_participant_id": ids["Third"]},
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.get_json()["code"], "not_modifier_owner")
        # После ошибок модификатор не использован, инвентари не изменились.
        guest_mods_now = next(
            p
            for p in guest.get(f"/api/rooms/{code}/state").get_json()["participants"]
            if p["id"] == ids["Guest"]
        )["modifiers"]
        self.assertFalse(guest_mods_now[0]["used"])
        self.assertEqual(inventory_of(guest, ids["Guest"])["value"], guest_item)
        self.assertEqual(inventory_of(guest, ids["Host"])["value"], host_item)
        for sio in (host_sio, guest_sio, third_sio):
            self.assertEqual(sio.get_received(), [])

        # Успешная кража у Host: предмет добавляется к инвентарю Guest, у Host — «пусто».
        resp = guest.post(
            f"/api/rooms/{code}/modifiers/{steal_modifier_id}/press",
            json={"target_participant_id": ids["Host"]},
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertTrue(body["changed"])
        self.assertEqual(body["modifier"]["effect"], STEAL_ITEM_EFFECT)
        self.assertEqual(body["modifier"]["target_participant_id"], ids["Host"])
        self.assertEqual(body["modifier"]["target_name"], "Host")
        self.assertEqual(body["modifier"]["used"], True)
        expected_guest_inventory = f"{guest_item}, {host_item}"

        guest_self = next(
            p for p in body["state"]["participants"] if p["id"] == ids["Guest"]
        )
        self.assertEqual(guest_self["traits"][INVENTORY_TRAIT_KEY]["value"], expected_guest_inventory)
        self.assertFalse(guest_self["traits"][INVENTORY_TRAIT_KEY]["revealed"])
        self.assertTrue(guest_self["modifiers"][0]["used"])

        # Владелец Host видит свой инвентарь «пусто» (флаг revealed сохранён).
        host_view = inventory_of(host, ids["Host"])
        self.assertEqual(host_view["value"], EMPTY_INVENTORY)
        self.assertTrue(host_view["revealed"])
        # Скрытый инвентарь Guest не утекает Host/Third.
        self.assertIsNone(inventory_of(host, ids["Guest"])["value"])
        self.assertIsNone(inventory_of(third, ids["Guest"])["value"])
        # Раскрытый инвентарь Host обновился у всех.
        third_view = inventory_of(third, ids["Host"])
        self.assertEqual(third_view["value"], EMPTY_INVENTORY)
        self.assertTrue(third_view["revealed"])

        # Уведомление всем участникам с целью кражи, без раскрытия украденного предмета.
        host_events = host_sio.get_received()
        third_events = third_sio.get_received()
        for events in (host_events, third_events):
            event_names = [ev["name"] for ev in events]
            self.assertIn("modifier_pressed", event_names)
            self.assertIn("room_state", event_names)
            pressed = next(ev for ev in events if ev["name"] == "modifier_pressed")["args"][0]
            self.assertEqual(pressed["participant_name"], "Guest")
            self.assertEqual(pressed["modifier_name"], steal_option["name"])
            self.assertEqual(pressed["description"], steal_option["description"])
            self.assertEqual(pressed["effect"], STEAL_ITEM_EFFECT)
            self.assertEqual(pressed["target_participant_id"], ids["Host"])
            self.assertEqual(pressed["target_name"], "Host")
            self.assertNotIn("value", pressed)
            self.assertNotIn(host_item, json.dumps(pressed, ensure_ascii=False))
            self.assertNotIn(guest_item, json.dumps(pressed, ensure_ascii=False))
        guest_events = guest_sio.get_received()
        pressed_guest = next(ev for ev in guest_events if ev["name"] == "modifier_pressed")["args"][0]
        self.assertEqual(pressed_guest["target_name"], "Host")
        guest_room_state = next(ev for ev in guest_events if ev["name"] == "room_state")["args"][0]
        self.assertEqual(
            next(p for p in guest_room_state["participants"] if p["id"] == ids["Guest"])["traits"][
                INVENTORY_TRAIT_KEY
            ]["value"],
            expected_guest_inventory,
        )
        host_room_state = next(
            ev for ev in host_events if ev["name"] == "room_state"
        )["args"][0]
        self.assertEqual(
            next(p for p in host_room_state["participants"] if p["id"] == ids["Host"])["traits"][
                INVENTORY_TRAIT_KEY
            ]["value"],
            EMPTY_INVENTORY,
        )

        # Повторное нажатие не ворует второй раз.
        for sio in (host_sio, guest_sio, third_sio):
            sio.get_received()
        resp = guest.post(
            f"/api/rooms/{code}/modifiers/{steal_modifier_id}/press",
            json={"target_participant_id": ids["Host"]},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()["changed"])
        self.assertEqual(inventory_of(guest, ids["Guest"])["value"], expected_guest_inventory)
        self.assertEqual(inventory_of(host, ids["Host"])["value"], EMPTY_INVENTORY)
        for sio in (host_sio, guest_sio, third_sio):
            self.assertEqual(sio.get_received(), [])

        # Нельзя украсть у игрока с пустым инвентарём — модификатор не расходуется.
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "UPDATE character_modifiers SET text = ?, description = ?, effect = ?, is_used = 0 WHERE id = ?",
            (steal_option["name"], steal_option["description"], STEAL_ITEM_EFFECT, second_modifier_id),
        )
        # Делаем инвентарь вора пустым, чтобы проверить, что предмет не добавляется к «пусто».
        conn.execute(
            "UPDATE character_traits SET value = ? WHERE participant_id = ? AND trait_key = ?",
            (EMPTY_INVENTORY, ids["Guest"], INVENTORY_TRAIT_KEY),
        )
        conn.commit()
        conn.close()
        guest_state = guest.get(f"/api/rooms/{code}/state").get_json()
        guest_mods_now = next(
            p for p in guest_state["participants"] if p["id"] == ids["Guest"]
        )["modifiers"]
        self.assertFalse(guest_mods_now[1]["used"])
        resp = guest.post(
            f"/api/rooms/{code}/modifiers/{second_modifier_id}/press",
            json={"target_participant_id": ids["Host"]},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "target_has_no_item")
        guest_mods_now = next(
            p
            for p in guest.get(f"/api/rooms/{code}/state").get_json()["participants"]
            if p["id"] == ids["Guest"]
        )["modifiers"]
        self.assertFalse(guest_mods_now[1]["used"])
        self.assertEqual(inventory_of(guest, ids["Guest"])["value"], EMPTY_INVENTORY)

        # Вор с пустым инвентарём получает ровно украденный предмет (без «пусто, ...»).
        resp = guest.post(
            f"/api/rooms/{code}/modifiers/{second_modifier_id}/press",
            json={"target_participant_id": ids["Third"]},
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(inventory_of(guest, ids["Guest"])["value"], third_item)
        self.assertEqual(inventory_of(third, ids["Third"])["value"], EMPTY_INVENTORY)

        # Нельзя украсть у исключённого игрока; модификатор при этом не расходуется.
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "UPDATE character_modifiers SET effect = ?, is_used = 0 WHERE id = ?",
            (STEAL_ITEM_EFFECT, second_modifier_id),
        )
        conn.commit()
        conn.close()
        self.assertEqual(
            host.post(f"/api/rooms/{code}/eliminate", json={"participant_id": ids["Third"]}).status_code,
            200,
        )
        for sio in (host_sio, guest_sio, third_sio):
            sio.get_received()
        resp = guest.post(
            f"/api/rooms/{code}/modifiers/{second_modifier_id}/press",
            json={"target_participant_id": ids["Third"]},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "target_not_active")
        guest_mods_now = next(
            p
            for p in guest.get(f"/api/rooms/{code}/state").get_json()["participants"]
            if p["id"] == ids["Guest"]
        )["modifiers"]
        self.assertFalse(guest_mods_now[1]["used"])


    def test_20_modifier_effects_health_and_swap(self):
        option_by_effect = {
            item.get("effect"): item for item in MODIFIER_OPTIONS if item.get("effect")
        }
        normal_option = next(item for item in MODIFIER_OPTIONS if not item.get("effect"))
        random_option = option_by_effect[RANDOM_HEALTH_EFFECT]
        heal_option = option_by_effect[HEAL_SELF_EFFECT]
        swap_trait_option = option_by_effect[SWAP_TRAIT_EFFECT]
        swap_health_option = option_by_effect[SWAP_HEALTH_EFFECT]

        code, clients, users = self.setup_started_game(("Host", "Guest", "Third"))
        host, guest, third = clients["Host"], clients["Guest"], clients["Third"]

        # Достаём всех участников и их идентификаторы.
        conn = sqlite3.connect(self.db_path)
        rows = conn.execute(
            """
            SELECT p.id, p.slot, u.name
            FROM character_modifiers p
            JOIN participants pp ON pp.id = p.participant_id
            JOIN users u ON u.id = pp.user_id
            JOIN rooms r ON r.id = pp.room_id
            WHERE r.code = ?
            ORDER BY p.id
            """,
            (code,),
        ).fetchall()
        host_state = host.get(f"/api/rooms/{code}/state").get_json()
        ids = {
            p["name"]: p["id"]
            for p in host_state["participants"]
        }
        mod_ids = {(name, slot): mid for mid, slot, name in rows}

        health_values = list(
            dict.fromkeys(str(v) for v in CHARACTERISTICS[HEALTH_TRAIT_KEY] if str(v).strip())
        )
        non_heal_health = [v for v in health_values if v != HEAL_HEALTH_VALUE]
        h0, h1, h2 = non_heal_health[0], non_heal_health[1], non_heal_health[2]
        hobby_values = list(
            dict.fromkeys(str(v) for v in CHARACTERISTICS["hobby"] if str(v).strip())
        )
        hb0, hb1, hb2 = hobby_values[0], hobby_values[1], hobby_values[2]

        def set_modifier(participant_id, slot, option):
            conn.execute(
                """
                UPDATE character_modifiers
                SET text = ?, description = ?, effect = ?, is_used = 0
                WHERE participant_id = ? AND slot = ?
                """,
                (option["name"], option["description"], option.get("effect") or "", participant_id, slot),
            )

        def set_trait(participant_id, key, value, revealed):
            conn.execute(
                "UPDATE character_traits SET value = ?, is_revealed = ? WHERE participant_id = ? AND trait_key = ?",
                (value, revealed, participant_id, key),
            )

        set_modifier(ids["Guest"], 0, random_option)
        set_modifier(ids["Guest"], 1, heal_option)
        set_modifier(ids["Host"], 0, swap_trait_option)
        set_modifier(ids["Host"], 1, swap_health_option)
        set_modifier(ids["Third"], 0, normal_option)
        set_modifier(ids["Third"], 1, normal_option)

        # Здоровье: Host скрыто, Guest открыто, Third скрыто.
        set_trait(ids["Host"], HEALTH_TRAIT_KEY, h0, 0)
        set_trait(ids["Guest"], HEALTH_TRAIT_KEY, h1, 1)
        set_trait(ids["Third"], HEALTH_TRAIT_KEY, h2, 0)
        # Хобби: Host скрыто, Guest открыто, Third скрыто.
        set_trait(ids["Host"], "hobby", hb0, 0)
        set_trait(ids["Guest"], "hobby", hb1, 1)
        set_trait(ids["Third"], "hobby", hb2, 0)
        conn.commit()
        conn.close()

        def trait_in(client, participant_id, key):
            state = client.get(f"/api/rooms/{code}/state").get_json()
            return next(p for p in state["participants"] if p["id"] == participant_id)["traits"][key]

        def drain(sio):
            return sio.get_received()

        host_sio = self.connect_socket(host)
        guest_sio = self.connect_socket(guest)
        third_sio = self.connect_socket(third)
        for client_sio in (host_sio, guest_sio, third_sio):
            self.subscribe(client_sio, code)
        for client_sio in (host_sio, guest_sio, third_sio):
            drain(client_sio)

        guest_random_mod = mod_ids[("Guest", 0)]
        guest_heal_mod = mod_ids[("Guest", 1)]
        host_swap_trait_mod = mod_ids[("Host", 0)]
        host_swap_health_mod = mod_ids[("Host", 1)]

        # ---------- 1. Поменять здоровье на случайное ----------
        resp = guest.post(f"/api/rooms/{code}/modifiers/{guest_random_mod}/press")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "target_required")
        resp = guest.post(
            f"/api/rooms/{code}/modifiers/{guest_random_mod}/press",
            json={"target_participant_id": 999999},
        )
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(trait_in(third, ids["Third"], HEALTH_TRAIT_KEY)["value"], h2)
        for sio in (host_sio, guest_sio, third_sio):
            self.assertEqual(drain(sio), [])

        resp = guest.post(
            f"/api/rooms/{code}/modifiers/{guest_random_mod}/press",
            json={"target_participant_id": ids["Third"]},
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertTrue(body["changed"])
        self.assertEqual(body["modifier"]["effect"], RANDOM_HEALTH_EFFECT)
        self.assertEqual(body["modifier"]["target_name"], "Third")
        self.assertEqual(body["modifier"]["trait"], HEALTH_TRAIT_KEY)
        self.assertEqual(body["modifier"]["trait_name"], TRAIT_LABELS[HEALTH_TRAIT_KEY])
        new_third_health = trait_in(third, ids["Third"], HEALTH_TRAIT_KEY)["value"]
        self.assertIn(new_third_health, health_values)
        self.assertNotEqual(new_third_health, h2)
        # Здоровье Third скрыто — остальные не видят новое значение.
        self.assertIsNone(trait_in(host, ids["Third"], HEALTH_TRAIT_KEY)["value"])
        self.assertIsNone(trait_in(guest, ids["Third"], HEALTH_TRAIT_KEY)["value"])
        self.with_health_after_random = new_third_health
        host_events = drain(host_sio)
        guest_events = drain(guest_sio)
        third_events = drain(third_sio)
        for events in (host_events, guest_events, third_events):
            names = [ev["name"] for ev in events]
            self.assertIn("modifier_pressed", names)
            self.assertIn("room_state", names)
            pressed = next(ev for ev in events if ev["name"] == "modifier_pressed")["args"][0]
            self.assertEqual(pressed["effect"], RANDOM_HEALTH_EFFECT)
            self.assertEqual(pressed["participant_name"], "Guest")
            self.assertEqual(pressed["target_name"], "Third")
            self.assertEqual(pressed["trait"], HEALTH_TRAIT_KEY)
            self.assertEqual(pressed["trait_name"], TRAIT_LABELS[HEALTH_TRAIT_KEY])
            self.assertNotIn("value", pressed)
        third_state_event = next(
            ev for ev in third_events if ev["name"] == "room_state"
        )["args"][0]
        self.assertEqual(
            next(p for p in third_state_event["participants"] if p["id"] == ids["Third"])["traits"][HEALTH_TRAIT_KEY]["value"],
            new_third_health,
        )
        host_state_event = next(
            ev for ev in host_events if ev["name"] == "room_state"
        )["args"][0]
        self.assertIsNone(
            next(p for p in host_state_event["participants"] if p["id"] == ids["Third"])["traits"][HEALTH_TRAIT_KEY]["value"]
        )

        # ---------- 2. Вылечить себя ----------
        resp = guest.post(f"/api/rooms/{code}/modifiers/{guest_heal_mod}/press")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertTrue(body["changed"])
        self.assertEqual(body["modifier"]["effect"], HEAL_SELF_EFFECT)
        self.assertIsNone(body["modifier"]["target_name"])
        guest_health_after_heal = trait_in(guest, ids["Guest"], HEALTH_TRAIT_KEY)
        self.assertEqual(guest_health_after_heal["value"], HEAL_HEALTH_VALUE)
        self.assertTrue(guest_health_after_heal["revealed"])
        # Здоровье Guest было открыто, поэтому все видят результат лечения.
        self.assertEqual(
            trait_in(host, ids["Guest"], HEALTH_TRAIT_KEY)["value"], HEAL_HEALTH_VALUE
        )
        self.assertEqual(
            trait_in(third, ids["Guest"], HEALTH_TRAIT_KEY)["value"], HEAL_HEALTH_VALUE
        )
        host_events = drain(host_sio)
        guest_events = drain(guest_sio)
        third_events = drain(third_sio)
        for events in (host_events, guest_events, third_events):
            pressed = next(ev for ev in events if ev["name"] == "modifier_pressed")["args"][0]
            self.assertEqual(pressed["effect"], HEAL_SELF_EFFECT)
            self.assertEqual(pressed["participant_name"], "Guest")
            self.assertNotIn("target_name", pressed)
            self.assertEqual(pressed["trait_name"], TRAIT_LABELS[HEALTH_TRAIT_KEY])
            self.assertIn("room_state", [ev["name"] for ev in events])
        # Повторное нажатие не меняет состояние и не шлёт событий.
        resp = guest.post(f"/api/rooms/{code}/modifiers/{guest_heal_mod}/press")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()["changed"])
        for sio in (host_sio, guest_sio, third_sio):
            self.assertEqual(drain(sio), [])

        # ---------- 3. Смена здоровья (обмен здоровьем двух игроков) ----------
        resp = host.post(
            f"/api/rooms/{code}/modifiers/{host_swap_health_mod}/press",
            json={"target_participant_id": ids["Host"]},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "cannot_target_self")
        resp = host.post(f"/api/rooms/{code}/modifiers/{host_swap_health_mod}/press")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "target_required")
        for sio in (host_sio, guest_sio, third_sio):
            self.assertEqual(drain(sio), [])

        # Host (h0, скрыто) меняется здоровьем с Guest (Абсолютно здоров, открыто).
        resp = host.post(
            f"/api/rooms/{code}/modifiers/{host_swap_health_mod}/press",
            json={"target_participant_id": ids["Guest"]},
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertTrue(body["changed"])
        self.assertEqual(body["modifier"]["effect"], SWAP_HEALTH_EFFECT)
        self.assertEqual(body["modifier"]["target_name"], "Guest")
        self.assertEqual(body["modifier"]["trait"], HEALTH_TRAIT_KEY)
        self.assertEqual(body["modifier"]["trait_name"], TRAIT_LABELS[HEALTH_TRAIT_KEY])

        host_health = trait_in(host, ids["Host"], HEALTH_TRAIT_KEY)
        self.assertEqual(host_health["value"], HEAL_HEALTH_VALUE)
        self.assertFalse(host_health["revealed"])  # статус открытости Host сохранён
        guest_health = trait_in(guest, ids["Guest"], HEALTH_TRAIT_KEY)
        self.assertEqual(guest_health["value"], h0)
        self.assertTrue(guest_health["revealed"])  # статус открытости Guest сохранён
        # Guest теперь открыто показывает h0; скрытое здоровье Host остаётся скрытым.
        self.assertEqual(trait_in(third, ids["Guest"], HEALTH_TRAIT_KEY)["value"], h0)
        self.assertIsNone(trait_in(third, ids["Host"], HEALTH_TRAIT_KEY)["value"])
        self.assertIsNone(trait_in(guest, ids["Host"], HEALTH_TRAIT_KEY)["value"])
        self.assertIn(HEAL_HEALTH_VALUE, CHARACTERISTICS[HEALTH_TRAIT_KEY])
        self.assertIn(h0, health_values)

        host_events = drain(host_sio)
        guest_events = drain(guest_sio)
        third_events = drain(third_sio)
        for events in (host_events, guest_events, third_events):
            self.assertIn("room_state", [ev["name"] for ev in events])
            pressed = next(ev for ev in events if ev["name"] == "modifier_pressed")["args"][0]
            self.assertEqual(pressed["effect"], SWAP_HEALTH_EFFECT)
            self.assertEqual(pressed["participant_name"], "Host")
            self.assertEqual(pressed["target_name"], "Guest")
            self.assertEqual(pressed["trait"], HEALTH_TRAIT_KEY)
            self.assertEqual(pressed["trait_name"], TRAIT_LABELS[HEALTH_TRAIT_KEY])
        guest_state_event = next(
            ev for ev in guest_events if ev["name"] == "room_state"
        )["args"][0]
        self.assertEqual(
            next(p for p in guest_state_event["participants"] if p["id"] == ids["Guest"])["traits"][HEALTH_TRAIT_KEY]["value"],
            h0,
        )
        third_state_event = next(
            ev for ev in third_events if ev["name"] == "room_state"
        )["args"][0]
        self.assertIsNone(
            next(p for p in third_state_event["participants"] if p["id"] == ids["Host"])["traits"][HEALTH_TRAIT_KEY]["value"]
        )

        # ---------- 4. Поменяться характеристикой ----------
        resp = host.post(
            f"/api/rooms/{code}/modifiers/{host_swap_trait_mod}/press",
            json={"target_participant_id": ids["Guest"]},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "trait_required")
        resp = host.post(
            f"/api/rooms/{code}/modifiers/{host_swap_trait_mod}/press",
            json={"target_participant_id": ids["Guest"], "trait": "unknown_trait"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "invalid_trait")
        resp = host.post(
            f"/api/rooms/{code}/modifiers/{host_swap_trait_mod}/press",
            json={"target_participant_id": ids["Host"], "trait": "hobby"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "cannot_target_self")
        for sio in (host_sio, guest_sio, third_sio):
            self.assertEqual(drain(sio), [])

        resp = host.post(
            f"/api/rooms/{code}/modifiers/{host_swap_trait_mod}/press",
            json={"target_participant_id": ids["Guest"], "trait": "hobby"},
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertTrue(body["changed"])
        self.assertEqual(body["modifier"]["effect"], SWAP_TRAIT_EFFECT)
        self.assertEqual(body["modifier"]["target_name"], "Guest")
        self.assertEqual(body["modifier"]["trait"], "hobby")
        self.assertEqual(body["modifier"]["trait_name"], TRAIT_LABELS["hobby"])

        host_hobby = trait_in(host, ids["Host"], "hobby")
        self.assertEqual(host_hobby["value"], hb1)
        self.assertFalse(host_hobby["revealed"])
        guest_hobby = trait_in(guest, ids["Guest"], "hobby")
        self.assertEqual(guest_hobby["value"], hb0)
        self.assertTrue(guest_hobby["revealed"])
        # Guest открыто показывает hb0; Host скрыто — другие не видят hb1.
        self.assertEqual(trait_in(third, ids["Guest"], "hobby")["value"], hb0)
        self.assertIsNone(trait_in(third, ids["Host"], "hobby")["value"])
        self.assertIsNone(trait_in(guest, ids["Host"], "hobby")["value"])

        host_events = drain(host_sio)
        guest_events = drain(guest_sio)
        third_events = drain(third_sio)
        for events in (host_events, guest_events, third_events):
            self.assertIn("room_state", [ev["name"] for ev in events])
            pressed = next(ev for ev in events if ev["name"] == "modifier_pressed")["args"][0]
            self.assertEqual(pressed["effect"], SWAP_TRAIT_EFFECT)
            self.assertEqual(pressed["participant_name"], "Host")
            self.assertEqual(pressed["target_name"], "Guest")
            self.assertEqual(pressed["trait"], "hobby")
            self.assertEqual(pressed["trait_name"], TRAIT_LABELS["hobby"])
        third_state_event = next(
            ev for ev in third_events if ev["name"] == "room_state"
        )["args"][0]
        self.assertEqual(
            next(p for p in third_state_event["participants"] if p["id"] == ids["Guest"])["traits"]["hobby"]["value"],
            hb0,
        )
        self.assertIsNone(
            next(p for p in third_state_event["participants"] if p["id"] == ids["Host"])["traits"]["hobby"]["value"]
        )

        # Использованные модификаторы больше не срабатывают.
        resp = host.post(
            f"/api/rooms/{code}/modifiers/{host_swap_health_mod}/press",
            json={"target_participant_id": ids["Guest"]},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()["changed"])
        for sio in (host_sio, guest_sio, third_sio):
            self.assertEqual(drain(sio), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
