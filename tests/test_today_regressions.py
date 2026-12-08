"""Regressions from the 2026-12-08 playtest session («Пепел и Корона»).

Each test pins one live failure from that day: unscored ambiguous
moves, recall questions derailing the interpreter, herb prices
rounding 3 медняка up to 1 зм, duplicate trade offers, hidden
trap/secret names leaking to the narrator, arrival_hook repeated on
every LOOK, and pending checks never expiring.
"""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class _ExplodingClient:
    def chat_json(self, *args, **kwargs):  # pragma: no cover
        raise AssertionError("model must not be called")


class InterpreterTodayTests(unittest.TestCase):
    def _scene(self, exits):
        from ai.scene_context import SceneContext

        return SceneContext(
            location_name="Воронец",
            location_description="город",
            visible_exits=exits,
        )

    def test_recall_question_bypasses_model(self):
        from ai.interpreter import Interpreter
        from engine.validators import ActionType

        interpreter = Interpreter(_ExplodingClient())
        action = interpreter.interpret(
            "расскажи как мы встретились с гном гномычем",
            "Мефисто",
            self._scene(["Пристань"]),
        )
        self.assertEqual(action.action_type, ActionType.QUESTION)

    def test_castle_move_scores_over_similar_names(self):
        from ai.interpreter import Interpreter, _ru_phrase_exit_matches
        from engine.validators import ActionType

        exits = ["Старый замок", "Лес Старых Корней", "Воронец"]
        self.assertEqual(
            _ru_phrase_exit_matches("в старый замок", exits), ["Старый замок"],
        )
        self.assertEqual(
            _ru_phrase_exit_matches(
                "обратно в деревню Воронец",
                ["Воронец", "Корона Пепла", "Склеп Воронца", "Рынок Воронца"],
            ),
            ["Воронец"],
        )
        interpreter = Interpreter(_ExplodingClient())
        action = interpreter.interpret(
            "я иду в старый замок", "Мефисто", self._scene(exits),
        )
        self.assertEqual(action.action_type, ActionType.MOVE)
        self.assertEqual(action.target_name, "Старый замок")


class SceneVisibilityTests(unittest.TestCase):
    def test_hidden_trap_and_secret_flags_are_not_visible(self):
        from world.interactions import get_visible_state_flags
        from world.location import Location

        location = Location(
            name="Старый замок",
            state_flags={
                "door:Дверь башни:locked": False,
                "trap:прогнившая ступень:armed": True,
                "trap:прогнившая ступень:discovered": False,
                "secret:круг певчих мест:found": False,
            },
        )
        visible = get_visible_state_flags(location)
        self.assertIn("door:Дверь башни:locked", visible)
        self.assertFalse(any(k.startswith("trap:") for k in visible))
        self.assertFalse(any(k.startswith("secret:") for k in visible))

        location.state_flags["trap:прогнившая ступень:discovered"] = True
        visible = get_visible_state_flags(location)
        self.assertTrue(any(k.startswith("trap:") for k in visible))

    def test_look_shows_item_descriptions_and_hook_only_once(self):
        from app.realm_service import RealmVKService
        from world.location import Location

        location = Location(
            name="Старый замок",
            description="Обгоревший замок.",
            arrival_hook="Вы у ворот замка.",
            items_available=["колодец во дворе"],
            item_descriptions={
                "колодец во дворе": "Каменный колодец с воротом и цепью.",
            },
        )
        first = RealmVKService._describe_current_scene(location)
        self.assertIn("Вы у ворот замка.", first)
        self.assertIn("Каменный колодец с воротом и цепью.", first)
        second = RealmVKService._describe_current_scene(location)
        self.assertNotIn("Вы у ворот замка.", second)
        self.assertIn("Каменный колодец с воротом и цепью.", second)


class CopperTradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "campaign-test.db")
        self._patches = [
            patch("app.characters.DB_PATH", self.db_path),
            patch("app.economy.DB_PATH", self.db_path),
        ]
        for item in self._patches:
            item.start()
        self.addCleanup(self._stop)
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """CREATE TABLE characters (
                    id INTEGER PRIMARY KEY,
                    vk_user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    data TEXT NOT NULL,
                    pdf_hash TEXT NOT NULL,
                    active INTEGER DEFAULT 1
                )"""
            )
            db.execute(
                """INSERT INTO characters(id, vk_user_id, name, data, pdf_hash, active)
                   VALUES (?, ?, ?, ?, ?, 1)""",
                (1, 100, "Герой", json.dumps({"game_state": {"gold": 2}}), "h"),
            )
        from app import economy

        economy.init_economy()

    def _stop(self):
        for item in reversed(self._patches):
            item.stop()
        self.tmp.cleanup()

    def test_format_money_cp(self):
        from app.economy import format_money_cp

        self.assertEqual(format_money_cp(300), "3 зм")
        self.assertEqual(format_money_cp(3), "3 медняка")
        self.assertEqual(format_money_cp(115), "1 зм 1 см 5 медняков")
        self.assertEqual(format_money_cp(0), "0 медяков")

    def test_extract_quoted_herb_prices_in_copper(self):
        from app.economy import extract_quoted_offers

        quotes = extract_quoted_offers(
            "Эдда: «Конечно есть свежие лечебные травы — подорожник и зверобой "
            "по три медяка за пучок, как раз сейчас они всем нужны.»"
        )
        self.assertEqual(
            {(q["item_name"], q["price_cp"], q["npc_name"]) for q in quotes},
            {("Подорожник (пучок)", 3, "Эдда"), ("Зверобой (пучок)", 3, "Эдда")},
        )

    def test_create_offer_dedupes_pending_and_copper_purchase(self):
        from app import economy

        first = economy.create_offer(
            100, 1, "Эдда", "Подорожник (пучок)", peer_id=None, price_cp=3,
        )
        second = economy.create_offer(
            100, 1, "Эдда", "Подорожник (пучок)", peer_id=None, price_cp=3,
        )
        self.assertEqual(first, second)
        ok, message = economy.purchase(100, 1, first)
        self.assertTrue(ok, message)
        self.assertIn("3 медняка", message)
        self.assertEqual(economy.get_balance_cp(100, 1), 200 - 3)
        self.assertEqual(economy.inventory(100, 1), [("Подорожник (пучок)", 1)])


class PendingCheckTtlTests(unittest.TestCase):
    def test_expired_and_undated_pending_checks_expire(self):
        import main as main_module

        self.assertTrue(main_module._pending_check_expired(None))
        self.assertTrue(main_module._pending_check_expired("2020-01-01 00:00:00"))
        import datetime

        fresh = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self.assertFalse(main_module._pending_check_expired(fresh))


if __name__ == "__main__":
    unittest.main()
