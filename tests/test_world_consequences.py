"""World reaction to misdeeds: murder of peaceful NPCs + impossible
player declarations.

Covers:
* ``ai.plausibility.assess_declaration`` (conservative impossible-action
  guard — flags "я умираю" / "превращаюсь в башню" / "город уничтожен",
  leaves ordinary play alone);
* ``bot.combat_end`` innocent classification (a friendly NPC killed in a
  fight earns no XP, becomes ``innocents_killed``);
* ``bot.world_consequences.register_murder`` (relationship hits + town
  alarm clock).
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ai.plausibility import assess_declaration
from ai.models import MechanicsOutcome
from app import characters, factions, relationships
from bot import combat_end
from bot.combat_end import _classify_innocents, _compute_summary, finalize_combat
from bot.pipeline.narrate import call_narrator
from bot.pipeline.resolve import _declaration_response
from bot.world_consequences import (
    ALARM_CLOCK_NAME,
    MURDER_RELATIONSHIP_DELTA,
    WITNESS_RELATIONSHIP_DELTA,
    register_murder,
)
from engine.character import Ability, AbilityScores, Character, CharacterClass, Race, Size
from engine.combat import (
    CombatEndReason,
    CombatSide,
    CombatState,
    Combatant,
)
from engine.inventory import create_inventory
from world.location import Location
from world.npc import NPC, NPCDisposition


def _character(name: str, hp: int = 10) -> Character:
    return Character(
        name=name, race=Race.HUMAN, char_class=CharacterClass.FIGHTER,
        level=1,
        ability_scores=AbilityScores(STR=10, DEX=10, CON=10, INT=10, WIS=10, CHA=10),
        hp=hp, max_hp=hp, ac=12, speed=30, proficiency_bonus=2,
        saving_throw_proficiencies=(Ability.STR, Ability.CON),
        hit_die="1d10", size=Size.MEDIUM,
    )


def _npc(name: str, disposition: NPCDisposition, location: str = "Холлоу") -> NPC:
    return NPC(
        name=name, race=Race.HUMAN, ability_scores=AbilityScores(
            STR=10, DEX=10, CON=10, INT=10, WIS=10, CHA=10,
        ),
        hp=5, max_hp=5, ac=12, disposition=disposition, location_name=location,
    )


def _combatant(name: str, side: CombatSide, alive: bool = True) -> Combatant:
    c = Combatant(
        name=name, character=_character(name), side=side,
        inventory=create_inventory(),
    )
    c.is_alive = alive
    return c


class DeclarationGuardTests(unittest.TestCase):
    def test_impossible_declarations_are_flagged(self):
        for text in (
            "я умираю",
            "я мёртв",
            "я превращаюсь в башню",
            "превратиться в башню и открыть свое окно",
            "я уничтожаю город",
            "город уничтожен",
            "запускаю Лудвига в космос",
            "наблюдаю как тыквенные чучела уничтожают город и убивают людей",
            "я вызываю и другого мира дракона бездны и приказываю ему спалить город",
            "я кладу дракона в сумку",
            "слюна капает из моего рта прожигая пространство и время",
            "я поджигаю живое существо",
            "я поджигаю дракона, Бэна и Покусаца священным маслом",
            "я втыкаю нож себе в ногу",
            "я участвую в сношениях с Бэном",
        ):
            with self.subTest(text=text):
                self.assertIsNotNone(assess_declaration(text), text)

    def test_ordinary_play_is_not_flagged(self):
        for text in (
            "я убиваю гоблина",
            "я разрушаю ритуальный круг",
            "осмотреть башню",
            "иду к Эдде",
            "я атакую стражника",
            "заказать пиццу пеперони",
            "я кладу ключ в сумку",
            "я поджигаю факел",
        ):
            with self.subTest(text=text):
                self.assertIsNone(assess_declaration(text), text)

    def test_sensitive_declarations_get_non_mocking_responses(self):
        self_harm = _declaration_response("Мефисто", "self-harm")
        sexual = _declaration_response("Мефисто", "sexual-act")

        self.assertIn("не буду описывать самоповреждение", self_harm)
        self.assertNotIn("ради эффекта", self_harm)
        self.assertIn("не будет разыгрываться", sexual)
        self.assertNotIn("королём", sexual)


class DeterministicDeclarationNarrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_declared_outcome_bypasses_narrator_llm(self):
        class NarratorMustNotRun:
            def narrate(self, **_kwargs):
                raise AssertionError("declaration response must remain deterministic")

        outcome = MechanicsOutcome(
            summary="Мефисто: «Имя прозвучало, эхо ответило.»",
            player_intent="я призываю дракона",
            outcome_facts=(
                "PLAYER DECLARED: «я призываю дракона» "
                "(types: summoning). Do not establish the outcome."
            ),
        )

        result = await call_narrator(
            narrator=NarratorMustNotRun(),
            outcome=outcome,
            context_prompt="",
            language="ru",
            campaign_id="test",
        )

        self.assertEqual(result.narrative, outcome.summary)
        self.assertEqual(result.tone, "humorous")

    async def test_sensitive_declaration_uses_somber_tone(self):
        class NarratorMustNotRun:
            def narrate(self, **_kwargs):
                raise AssertionError("sensitive declaration must remain deterministic")

        outcome = MechanicsOutcome(
            summary="Мефисто: Я не буду описывать самоповреждение.",
            outcome_facts="PLAYER DECLARED: (types: self-harm).",
        )

        result = await call_narrator(
            narrator=NarratorMustNotRun(),
            outcome=outcome,
            context_prompt="",
            language="ru",
            campaign_id="test",
        )

        self.assertEqual(result.narrative, outcome.summary)
        self.assertEqual(result.tone, "somber")


class InnocentClassificationTests(unittest.TestCase):
    def test_friendly_npc_is_innocent_and_earns_no_xp(self):
        mei = _npc("Мэй", NPCDisposition.FRIENDLY)
        freda = _npc("Фреда", NPCDisposition.FRIENDLY)
        session = SimpleNamespace(npcs={"Мэй": mei, "Фреда": freda})
        hero = _combatant("Покусац", CombatSide.PLAYER, alive=True)
        state = CombatState(combatants=[
            hero,
            _combatant("Мэй", CombatSide.ENEMY, alive=False),
            _combatant("Гоблин", CombatSide.ENEMY, alive=False),
        ])

        innocents = _classify_innocents(session, state)
        self.assertEqual(innocents, ["Мэй"])

        summary = _compute_summary(state, CombatEndReason.VICTORY, innocents=set(innocents))
        self.assertEqual(summary.innocents_killed, ["Мэй"])
        self.assertEqual(sorted(summary.killed_enemies), ["Гоблин", "Мэй"])
        # Only the goblin (fallback 25 XP) counts; the murder earns nothing.
        self.assertEqual(summary.xp_earned, 25)

    def test_hostile_npc_is_a_real_enemy(self):
        wolf = _npc("Волк", NPCDisposition.HOSTILE)
        session = SimpleNamespace(npcs={"Волк": wolf})
        state = CombatState(combatants=[
            _combatant("Покусац", CombatSide.PLAYER, alive=True),
            _combatant("Волк", CombatSide.ENEMY, alive=False),
        ])
        self.assertEqual(_classify_innocents(session, state), [])
        summary = _compute_summary(state, CombatEndReason.VICTORY)
        self.assertEqual(summary.innocents_killed, [])
        self.assertEqual(summary.xp_earned, 25)


class FinalizeCombatPropagationTests(unittest.TestCase):
    def test_innocent_propagates_as_murder_real_enemy_does_not(self):
        mei = _npc("Мэй", NPCDisposition.FRIENDLY)
        wolf = _npc("Волк", NPCDisposition.HOSTILE)
        session = SimpleNamespace(
            npcs={"Мэй": mei, "Волк": wolf},
            current_location=Location(name="Холлоу", description=""),
            campaign=SimpleNamespace(id="camp-test"),
        )
        hero = _combatant("Покусац", CombatSide.PLAYER, alive=True)
        session.combat_state = CombatState(combatants=[
            hero,
            _combatant("Мэй", CombatSide.ENEMY, alive=False),
            _combatant("Волк", CombatSide.ENEMY, alive=False),
            _combatant("Гоблин", CombatSide.ENEMY, alive=False),
        ])

        calls: list[dict] = []

        def _record(**kwargs):
            calls.append(kwargs)

        with patch("bot.pipeline.resolve.handle_npc_death", side_effect=_record):
            summary = finalize_combat(session, CombatEndReason.VICTORY)

        by_name = {call["npc"].name: call for call in calls}
        self.assertTrue(by_name["Мэй"]["witnesses_turn_hostile"])
        self.assertFalse(by_name["Волк"]["witnesses_turn_hostile"])
        # A generic spawn unknown to session.npcs is not propagated.
        self.assertNotIn("Гоблин", by_name)
        self.assertEqual(summary.innocents_killed, ["Мэй"])
        self.assertEqual(summary.xp_earned, 50)  # Волк (25) + Гоблин (25)
        # XP applied to the PC once, for the real enemies only.
        self.assertEqual(hero.character.xp, 50)


class _DbFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "campaign.db")
        self.patch = patch("app.characters.DB_PATH", self.db_path)
        self.patch.start()
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """CREATE TABLE characters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, vk_user_id INTEGER NOT NULL,
                    name TEXT NOT NULL, data TEXT NOT NULL,
                    pdf_hash TEXT NOT NULL, active INTEGER DEFAULT 1
                )"""
            )
            db.execute(
                """CREATE TABLE realm_vk_campaigns (
                    peer_id INTEGER PRIMARY KEY, campaign_id TEXT, created_at TEXT
                )"""
            )
            db.execute(
                "INSERT INTO realm_vk_campaigns (peer_id, campaign_id) VALUES (?, ?)",
                (2000000002, "camp-1"),
            )
            db.execute(
                """INSERT INTO characters (id, vk_user_id, name, data, pdf_hash, active)
                   VALUES (?, ?, ?, ?, ?, 1)""",
                (9, 171401510, "Покусац", "{}", "x"),
            )
        relationships.init_relationships()
        factions.init_factions()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_register_murder_hits_reputation_and_raises_alarm(self):
        session = SimpleNamespace(
            characters={171401510: _character("Покусац")},
            npcs={
                "Мэй": _npc("Мэй", NPCDisposition.FRIENDLY),
                "Фреда": _npc("Фреда", NPCDisposition.FRIENDLY),
            },
        )
        location = Location(
            name="Тыквенный Холлоу", description="",
            npcs_present=["Мэй", "Фреда"],
        )
        with patch(
            "app.characters.get_active_character",
            return_value={"id": 9, "name": "Покусац"},
        ):
            report = register_murder(
                session=session,
                campaign_id="camp-1",
                killer_name="Покусац",
                victim_name="Мэй",
                location=location,
                peer_id=2000000002,
            )

        self.assertEqual(report["peer_id"], 2000000002)
        self.assertEqual(
            set(report["relationship_hits"]), {"Мэй", "Фреда"},
        )

        victim_rel = relationships.get_relationship(
            171401510, 9, "Мэй", peer_id=2000000002,
        )
        witness_rel = relationships.get_relationship(
            171401510, 9, "Фреда", peer_id=2000000002,
        )
        self.assertEqual(victim_rel["score"], MURDER_RELATIONSHIP_DELTA)
        self.assertEqual(witness_rel["score"], WITNESS_RELATIONSHIP_DELTA)

        clocks = [c for c in factions.list_clocks("camp-1") if c["name"] == ALARM_CLOCK_NAME]
        self.assertEqual(len(clocks), 1)
        self.assertGreater(clocks[0]["filled"], 0)

    def test_second_murder_advances_the_same_clock(self):
        session = SimpleNamespace(
            characters={171401510: _character("Покусац")},
            npcs={"Фреда": _npc("Фреда", NPCDisposition.FRIENDLY)},
        )
        location = Location(name="Холлоу", description="", npcs_present=["Фреда"])
        with patch(
            "app.characters.get_active_character",
            return_value={"id": 9, "name": "Покусац"},
        ):
            first = register_murder(
                session=session, campaign_id="camp-1", killer_name="Покусац",
                victim_name="Мэй", location=location, peer_id=2000000002,
            )
            second = register_murder(
                session=session, campaign_id="camp-1", killer_name="Покусац",
                victim_name="Тим и Тэм", location=location, peer_id=2000000002,
            )
        clocks = [c for c in factions.list_clocks("camp-1") if c["name"] == ALARM_CLOCK_NAME]
        self.assertEqual(len(clocks), 1)
        self.assertGreater(
            clocks[0]["filled"],
            (first["alarm"] or {}).get("filled", 0),
        )
        self.assertIsNotNone(second["alarm"])


if __name__ == "__main__":
    unittest.main()
