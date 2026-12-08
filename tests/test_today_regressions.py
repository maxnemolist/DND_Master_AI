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


class RussianSkillKeywordTests(unittest.TestCase):
    def test_russian_verbs_infer_skills(self):
        from engine.character import Skill
        from engine.skill_check import infer_skill_from_text

        self.assertEqual(
            infer_skill_from_text("я пытаюсь соблазнить Эдду"), Skill.PERSUASION,
        )
        self.assertEqual(
            infer_skill_from_text("я скрытно иду за ними"), Skill.STEALTH,
        )
        self.assertEqual(
            infer_skill_from_text("я внимательно осматриваю комнату"), Skill.PERCEPTION,
        )
        self.assertEqual(
            infer_skill_from_text("я обыскиваю палубу на наличие улик"),
            Skill.INVESTIGATION,
        )


class MeetingStagingTests(unittest.TestCase):
    def _npc(self, name="Эдда", location_name="Травница"):
        from engine.character import AbilityScores, Race
        from world.npc import NPC, NPCDisposition

        return NPC(
            name=name, race=Race.HUMAN,
            ability_scores=AbilityScores(STR=10, DEX=10, CON=10, INT=10, WIS=10, CHA=10),
            hp=10, max_hp=10, ac=10, disposition=NPCDisposition.NEUTRAL,
            location_name=location_name,
        )

    def test_interpreter_meeting_is_talk_without_model(self):
        from ai.interpreter import Interpreter
        from ai.scene_context import SceneContext
        from engine.validators import ActionType

        scene = SceneContext(
            location_name="Воронец",
            location_description="город",
            visible_npcs=["Эдда", "Капитан Рагнар Вейл"],
            visible_exits=["Пристань"],
        )
        action = Interpreter(_ExplodingClient()).interpret(
            "мы встретились с Эддой у стены", "Мефисто", scene,
        )
        self.assertEqual(action.action_type, ActionType.TALK)
        self.assertEqual(action.target_name, "Эдда")
        action2 = Interpreter(_ExplodingClient()).interpret(
            "я пришёл на встречу с Эддой", "Мефисто", scene,
        )
        self.assertEqual(action2.action_type, ActionType.TALK)
        self.assertEqual(action2.target_name, "Эдда")

    def test_realm_meeting_stages_absent_npc_into_scene(self):
        from types import SimpleNamespace

        from app.realm_service import _meeting_npc_from_text, _stage_meeting_npc
        from world.location import Location

        edda = self._npc()
        session = SimpleNamespace(
            npcs={"Эдда": edda},
            current_location=Location(name="Пристань"),
        )
        found = _meeting_npc_from_text(
            session, "мы встретились с Эддой у стены и пошли к причалу",
        )
        self.assertIs(found, edda)
        _stage_meeting_npc(session, edda)
        self.assertEqual(edda.location_name, "Пристань")
        self.assertIn("Эдда", session.current_location.npcs_present)


class RomanceTalkTests(unittest.TestCase):
    def _run_talk(self, fake_check):
        from types import SimpleNamespace

        from ai.models import InterpretedAction
        from bot.pipeline.resolve import ResolveSideChannel, resolve_talk
        from engine.character import (
            Ability,
            AbilityScores,
            Character,
            CharacterClass,
            Race,
            Size,
        )
        from engine.character.classes import CLASS_HIT_DIE
        from engine.validators import ActionType
        from world.location import Location
        from world.npc import NPC, NPCDisposition

        character = Character(
            name="Мефисто",
            race=Race.HUMAN,
            char_class=CharacterClass.BARD,
            level=3,
            ability_scores=AbilityScores(STR=10, DEX=12, CON=12, INT=12, WIS=12, CHA=16),
            hp=20,
            max_hp=20,
            ac=12,
            speed=30,
            proficiency_bonus=2,
            saving_throw_proficiencies=(Ability.DEX, Ability.CHA),
            hit_die=CLASS_HIT_DIE[CharacterClass.BARD],
            size=Size.MEDIUM,
            features=[],
        )
        npc = NPC(
            name="Эдда",
            race=Race.HUMAN,
            ability_scores=AbilityScores(STR=10, DEX=10, CON=10, INT=10, WIS=10, CHA=10),
            hp=10,
            max_hp=10,
            ac=10,
            disposition=NPCDisposition.NEUTRAL,
            location_name="Воронец",
            personality="Прямая, добрая, занятая службой.",
        )
        captured = {}

        class Agent:
            def respond(self, *, npc, player_input, context_prompt, language="ru"):
                captured["context"] = context_prompt
                return SimpleNamespace(
                    dialogue="Хорошо, Мефисто, встретимся на обходе.",
                    disposition_change=0,
                    revealed_info=[],
                )

        location = Location(name="Воронец", npcs_present=["Эдда"])
        session = SimpleNamespace(
            npcs={"Эдда": npc},
            characters={"u1": character},
            current_location=location,
            campaign=SimpleNamespace(id="c1", name="test"),
            npc_agent=Agent(),
            npc_generator=None,
            combat_state=None,
        )
        action = InterpretedAction(
            action_type=ActionType.TALK,
            actor_name="Мефисто",
            target_name="Эдда",
            raw_input=(
                "Эдда, давай встретимся сегодня на обходе стен "
                "и вместе искупаемся на пристани (пытаюсь соблазнить)"
            ),
            confidence=0.9,
        )
        with patch("bot.pipeline.resolve.roll_check", return_value=fake_check):
            outcome = resolve_talk(
                action=action,
                actor_name="Мефисто",
                location=location,
                npcs=session.npcs,
                session=session,
                campaign_id="c1",
                db_factory=None,
                side=ResolveSideChannel(),
                language="ru",
            )
        return outcome, npc, captured

    def test_romance_success_steers_agent_and_bumps_disposition(self):
        from types import SimpleNamespace

        outcome, npc, captured = self._run_talk(SimpleNamespace(
            total=15, dc=10, margin=5, rolls=[12],
            outcome=SimpleNamespace(value="success"),
        ))
        self.assertIn("Romantic overture check", captured["context"])
        self.assertIn("SUCCESS", captured["context"])
        self.assertIn("vs DC", outcome.summary)
        self.assertEqual(npc.disposition.value, "friendly")

    def test_romance_failure_steers_agent_to_deflect(self):
        from types import SimpleNamespace

        outcome, npc, captured = self._run_talk(SimpleNamespace(
            total=4, dc=10, margin=-6, rolls=[1],
            outcome=SimpleNamespace(value="critical_failure"),
        ))
        self.assertIn("FAILURE", captured["context"])
        self.assertIn("vs DC", outcome.summary)
        self.assertEqual(npc.disposition.value, "neutral")


if __name__ == "__main__":
    unittest.main()
