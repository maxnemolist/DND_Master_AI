"""Regression tests for the read-only audit fixes (2026-12-06)."""

import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import characters

from engine.character import Ability, AbilityScores, Character, CharacterClass, Race, Size
from engine.combat import CombatSide, Combatant, CombatState, resolve_attack_with_rolls
from engine.combat_phases import check_phase_transition
from engine.conditions import ActiveCondition, ConditionType, apply_condition
from engine.inventory import (
    DamageType,
    Weapon,
    WeaponCategory,
    create_inventory,
    default_weapon_for_class,
)
from engine.npc_ai.elite import _apply_damage_effect
from engine.npc_ai.scripted import NPCActionPlan, execute_action_plan
from engine.npc_stat_block import NPCStatBlock, NPCTier, PhaseTransition, SignatureAbilityEffect
from engine.validators import ActionType
from main import find_pdf_attachment


def _character(name: str, hp: int = 20, max_hp: int | None = None, ac: int = 13) -> Character:
    return Character(
        name=name,
        race=Race.HUMAN,
        char_class=CharacterClass.FIGHTER,
        level=1,
        ability_scores=AbilityScores(STR=16, DEX=12, CON=14, INT=10, WIS=10, CHA=10),
        hp=hp,
        max_hp=max_hp if max_hp is not None else (hp if hp > 0 else 20),
        ac=ac,
        speed=30,
        proficiency_bonus=2,
        saving_throw_proficiencies=(Ability.STR, Ability.CON),
        hit_die="1d10",
        size=Size.MEDIUM,
    )


def _combatant(
    name: str,
    side: CombatSide,
    hp: int = 20,
    ac: int = 13,
    max_hp: int | None = None,
    stat_block=None,
) -> Combatant:
    return Combatant(
        name=name,
        side=side,
        character=_character(name, hp=hp, max_hp=max_hp, ac=ac),
        inventory=create_inventory(),
        stat_block=stat_block,
    )


class PdfAttachmentNullSafetyTests(unittest.TestCase):
    def test_null_ext_and_title_do_not_raise(self):
        message = {
            "attachments": [
                {"type": "doc", "doc": {"ext": None, "title": None, "url": "https://x/a"}},
            ]
        }
        self.assertIsNone(find_pdf_attachment(message))

    def test_pdf_title_is_used_when_ext_is_null(self):
        message = {
            "attachments": [
                {"type": "doc", "doc": {"ext": None, "title": "Sheet.PDF", "url": "https://x/b.pdf"}},
            ]
        }
        self.assertEqual(find_pdf_attachment(message), "https://x/b.pdf")

    def test_missing_doc_and_attachments_do_not_raise(self):
        self.assertIsNone(find_pdf_attachment({"attachments": [{"type": "doc", "doc": None}]}))
        self.assertIsNone(find_pdf_attachment({"attachments": None}))


class NpcDefendTests(unittest.TestCase):
    def test_defend_applies_dodging_condition(self):
        npc = _combatant("Goblin", CombatSide.ENEMY)
        state = CombatState(combatants=[npc])
        execute_action_plan(
            npc,
            NPCActionPlan(action_type=ActionType.DEFEND),
            state,
            location=None,
        )
        self.assertTrue(
            any(c.condition_type == ConditionType.DODGING for c in npc.conditions)
        )


class SignatureDamageTypeTests(unittest.TestCase):
    def test_signature_damage_respects_resistance(self):
        stat_block = NPCStatBlock(
            tier=NPCTier.BOSS,
            archetype="warded-hero",
            damage_resistances=[DamageType.FIRE],
        )
        target = _combatant("Hero", CombatSide.PLAYER, hp=20, stat_block=stat_block)
        effect = SignatureAbilityEffect(
            kind="damage", dice="1d10", damage_type=DamageType.FIRE
        )
        with patch("engine.npc_ai.elite.roll", return_value=SimpleNamespace(total=10)):
            summaries = _apply_damage_effect(
                effect, [target], CombatState(combatants=[target])
            )
        self.assertEqual(target.character.hp, 15)
        self.assertEqual(summaries, ["Hero subit 5 dégâts"])


class PhaseThresholdBoundaryTests(unittest.TestCase):
    def _boss(self, hp: int) -> Combatant:
        stat_block = NPCStatBlock(
            tier=NPCTier.BOSS,
            archetype="test-boss",
            phases=[PhaseTransition(trigger_hp_percent=50)],
        )
        return _combatant("Boss", CombatSide.ENEMY, hp=hp, max_hp=200, stat_block=stat_block)

    def test_above_threshold_does_not_trigger(self):
        boss = self._boss(hp=101)  # 50.5%
        self.assertEqual(check_phase_transition(boss), [])
        self.assertFalse(boss.stat_block.phases[0].triggered)

    def test_at_threshold_triggers(self):
        boss = self._boss(hp=100)  # exactly 50%
        self.assertEqual(len(check_phase_transition(boss)), 1)
        self.assertTrue(boss.stat_block.phases[0].triggered)


class LegacyTurnCounterTests(unittest.TestCase):
    def test_external_turn_advances_and_persists_interaction_count(self):
        from app.realm_service import RealmVKService

        saved: list[object] = []

        class FakeDB:
            def __init__(self) -> None:
                self.committed = False
                self.closed = False

            def commit(self) -> None:
                self.committed = True

            def close(self) -> None:
                self.closed = True

        class FakeRepo:
            def __init__(self, db) -> None:
                self.db = db

            def update(self, campaign) -> None:
                saved.append(campaign)

        service = RealmVKService.__new__(RealmVKService)
        fake_db = FakeDB()
        service.db_factory = lambda: fake_db  # type: ignore[method-assign]
        campaign = SimpleNamespace(interaction_count=3)
        session = SimpleNamespace(campaign=campaign)

        with patch("app.realm_service.CampaignRepository", FakeRepo):
            service._advance_and_persist_interaction_count(session)

        self.assertEqual(campaign.interaction_count, 4)
        self.assertEqual(saved, [campaign])
        self.assertTrue(fake_db.committed)
        self.assertTrue(fake_db.closed)


class ProneAttackRuleTests(unittest.TestCase):
    def _prone_defender(self) -> Combatant:
        defender = _combatant("Victim", CombatSide.PLAYER, hp=20, ac=15)
        apply_condition(
            defender.conditions,
            ActiveCondition(condition_type=ConditionType.PRONE),
        )
        return defender

    def _shortbow(self) -> Weapon:
        return Weapon(
            name="Shortbow",
            weight=2.0,
            damage_dice="1d6",
            damage_type=DamageType.PIERCING,
            weapon_category=WeaponCategory.MARTIAL_RANGED,
        )

    def test_melee_attack_against_prone_in_range_uses_advantage(self):
        attacker = _combatant("Hero", CombatSide.PLAYER)
        weapon = default_weapon_for_class(CharacterClass.FIGHTER)
        result = resolve_attack_with_rolls(
            attacker, self._prone_defender(), weapon, [15, 5]
        )
        self.assertEqual(result.attack_roll, 15)

    def test_ranged_attack_against_prone_uses_disadvantage(self):
        attacker = _combatant("Hero", CombatSide.PLAYER)
        result = resolve_attack_with_rolls(
            attacker, self._prone_defender(), self._shortbow(), [15, 5]
        )
        self.assertEqual(result.attack_roll, 5)
        self.assertFalse(result.hit)

    def test_melee_attack_against_prone_out_of_range_uses_disadvantage(self):
        attacker = _combatant("Hero", CombatSide.PLAYER)
        defender = self._prone_defender()
        attacker.current_zone = "zone-a"  # type: ignore[assignment]
        defender.current_zone = "zone-b"  # type: ignore[assignment]
        weapon = default_weapon_for_class(CharacterClass.FIGHTER)
        result = resolve_attack_with_rolls(attacker, defender, weapon, [15, 5])
        self.assertEqual(result.attack_roll, 5)


class PanelOriginTests(unittest.TestCase):
    def _handler(self, headers):
        import admin_server

        handler = admin_server.AdminHandler.__new__(admin_server.AdminHandler)
        handler.headers = headers  # type: ignore[assignment]
        return handler

    def test_missing_origin_is_rejected(self):
        self.assertFalse(self._handler({})._check_origin())

    def test_same_origin_is_accepted(self):
        handler = self._handler(
            {"Origin": "http://127.0.0.1:8765", "Host": "127.0.0.1:8765"}
        )
        self.assertTrue(handler._check_origin())

    def test_cross_origin_is_rejected(self):
        handler = self._handler(
            {"Origin": "https://evil.example", "Host": "127.0.0.1:8765"}
        )
        self.assertFalse(handler._check_origin())


class LocationSanitizationTests(unittest.TestCase):
    def test_action_phrase_and_self_connections_are_dropped(self):
        from world.location import Location

        loc = Location(
            name="Таверна",
            connections=[
                "Таверна",
                " Открыть дверь и попытаться пройти в залу ",
                "Рыночная площадь",
                "Рыночная площадь",
                "",
            ],
            npcs_present=[" Мира ", "Мира", ""],
            items_available=["Кружка", "Кружка"],
            unlocked_exits=["Следовать внутрь лавки", "Рыночная площадь"],
        )
        self.assertEqual(loc.connections, ["Рыночная площадь"])
        self.assertEqual(loc.npcs_present, ["Мира"])
        self.assertEqual(loc.items_available, ["Кружка"])
        self.assertEqual(loc.unlocked_exits, ["Рыночная площадь"])

    def test_campaign_graph_validation_reports_dangling_refs(self):
        from db.database import get_engine, get_session_factory, init_db
        from db.repositories import CampaignRepository, LocationRepository
        from world.campaign import Campaign
        from world.location import Location

        engine = get_engine("sqlite:///:memory:")
        init_db(engine)
        db = get_session_factory(engine)()
        try:
            CampaignRepository(db).save(
                Campaign(id="camp-1", name="Test", current_location="Nowhere")
            )
            db.commit()
            repo = LocationRepository(db)
            repo.save(
                Location(
                    name="Таверна",
                    connections=["Площадь", "Призрачная башня"],
                    npcs_present=["Мира"],
                ),
                "camp-1",
            )
            repo.save(Location(name="Площадь", connections=["Таверна"]), "camp-1")
            db.commit()

            issues = repo.validate_campaign_graph("camp-1")
        finally:
            db.close()
            engine.dispose()

        self.assertTrue(any("current_location" in issue for issue in issues))
        self.assertTrue(any("Призрачная башня" in issue for issue in issues))
        self.assertTrue(any("Мира" in issue for issue in issues))
        self.assertFalse(
            any("connects to missing location 'Площадь'" in issue for issue in issues)
        )


class RestAndPotionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "campaign.db")
        self.path_patch = patch("app.characters.DB_PATH", self.db_path)
        self.path_patch.start()
        characters.init_characters()
        characters.init_active_characters()

    def tearDown(self):
        self.path_patch.stop()
        self.temp.cleanup()

    def _insert_character(self, game_state):
        data = {
            "name": "Герой",
            "level": 3,
            "hit_dice": "3d10",
            "constitution": 14,
            "max_hp": "20",
            "hp": "20",
            "armor_class": "15",
            "game_state": game_state,
        }
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """INSERT INTO characters (id, vk_user_id, name, data, pdf_hash, active)
                   VALUES (1, 100, 'Герой', ?, 'hash', 1)""",
                (json.dumps(data, ensure_ascii=False),),
            )

    def _stored_state(self):
        row = characters.get_character(100, 1)
        self.assertIsNotNone(row)
        return json.loads(row[2])["game_state"]

    def test_long_rest_restores_hp_slots_hit_dice_and_resources(self):
        self._insert_character({
            "current_hp": 3, "max_hp": 20, "temp_hp": 5, "temporary_hp": 5,
            "death_saves": {"successes": 2, "failures": 1}, "exhaustion": 2,
            "spell_slots": [2, 1], "used_slots": [2, 1],
            "hit_dice_used": {"fighter": 2},
            "resources": [{"name": "Второе дыхание", "current": 0, "max": 1, "restore_on": "short"}],
            "extra_inventory": [],
        })
        ok, message = characters.long_rest(100, 1)
        self.assertTrue(ok, message)
        state = self._stored_state()
        self.assertEqual(state["current_hp"], 20)
        self.assertEqual(state["temporary_hp"], 0)
        self.assertEqual(state["death_saves"], {"successes": 0, "failures": 0})
        self.assertEqual(state["exhaustion"], 1)
        self.assertEqual(state["used_slots"], [0, 0])
        self.assertEqual(state["hit_dice_used"], {"fighter": 0})
        self.assertEqual(state["resources"][0]["current"], 1)

    def test_short_rest_spends_hit_die_and_heals_with_con_bonus(self):
        self._insert_character({
            "current_hp": 5, "max_hp": 20, "hit_dice_used": {"fighter": 1},
            "extra_inventory": [],
        })
        with patch("engine.dice.roll", return_value=SimpleNamespace(total=6)) as roll:
            ok, message = characters.short_rest(100, 1, dice_count=1)
        self.assertTrue(ok, message)
        roll.assert_called_once_with("1d10")
        state = self._stored_state()
        self.assertEqual(state["current_hp"], 13)
        self.assertEqual(state["hit_dice_used"], {"fighter": 2})
        self.assertIn("+8", message)
        self.assertIn("(13/20)", message)

    def test_healing_potion_consumes_item_and_heals(self):
        self._insert_character({
            "current_hp": 5, "max_hp": 20,
            "extra_inventory": ["зелье лечения"],
            "death_saves": {"successes": 1, "failures": 2},
        })
        ok, message = characters.use_healing_potion(100, 1, heal_total=7)
        self.assertTrue(ok, message)
        state = self._stored_state()
        self.assertEqual(state["current_hp"], 12)
        self.assertEqual(state["extra_inventory"], [])

    def test_healing_potion_rejects_dead_character_and_bad_total(self):
        self._insert_character({
            "current_hp": 0, "max_hp": 20,
            "extra_inventory": ["зелье лечения"],
            "death_saves": {"successes": 0, "failures": 3},
        })
        ok, message = characters.use_healing_potion(100, 1, heal_total=99)
        self.assertFalse(ok)
        ok, message = characters.use_healing_potion(100, 1, heal_total=7)
        self.assertFalse(ok)
        self.assertIn("мёртв", message)
        self.assertEqual(self._stored_state()["extra_inventory"], ["зелье лечения"])


class BestiaryTests(unittest.TestCase):
    def test_monster_archetypes_are_registered_and_fresh(self):
        from engine.npc_library import get_archetype, list_archetypes

        names = list_archetypes()
        for expected in ("goblin", "orc", "skeleton", "owlbear", "young_red_dragon"):
            self.assertIn(expected, names)
        first = get_archetype("goblin")
        second = get_archetype("goblin")
        self.assertIsNot(first, second)
        self.assertEqual(first.hit_points, 7)
        self.assertEqual(first.armor_class, 15)
        self.assertEqual(first.ability_scores["DEX"], 14)
        self.assertTrue(any(a.range_type == "ranged" for a in first.attacks))

    def test_russian_monster_names_infer_bestiary_archetypes(self):
        from app import vk_combat

        self.assertEqual(vk_combat._infer_generic_combat_archetype("гоблин"), "goblin")
        self.assertEqual(vk_combat._infer_generic_combat_archetype("хобгоблин"), "hobgoblin")
        self.assertEqual(vk_combat._infer_generic_combat_archetype("совомедведь"), "owlbear")
        self.assertEqual(
            vk_combat._infer_generic_combat_archetype("красный дракон"),
            "young_red_dragon",
        )

    def test_bestiary_stat_block_flows_into_npc_stats(self):
        from bot.scene_hydration import _build_npc_by_context

        npc = _build_npc_by_context(
            name="гоблин",
            location_name="Лес",
            arc=None,
            world_role_hint="goblin",
        )
        self.assertEqual(npc.hp, 7)
        self.assertEqual(npc.max_hp, 7)
        self.assertEqual(npc.ac, 15)
        self.assertEqual(npc.ability_scores.DEX, 14)
        self.assertEqual(npc.stat_block.archetype, "goblin")


class StageOneSmokeTests(unittest.TestCase):
    """Fake-VK smoke path: campaign state survives rest/potion and stays isolated."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "campaign.db")
        self.patches = [
            patch("app.characters.DB_PATH", self.db_path),
            patch("app.economy.DB_PATH", self.db_path),
            patch("app.party.DB_PATH", self.db_path),
        ]
        for item in self.patches:
            item.start()
        from app import economy, party

        characters.init_characters()
        characters.init_active_characters()
        party.init_party()
        economy.init_economy()
        data = {
            "name": "Герой",
            "level": 3,
            "hit_dice": "3d10",
            "constitution": 14,
            "max_hp": "20",
            "hp": "20",
            "armor_class": "15",
            "game_state": {
                "current_hp": 20,
                "max_hp": 20,
                "gold": 10,
                "extra_inventory": ["зелье лечения"],
                "spell_slots": [2, 1],
                "used_slots": [2, 1],
                "hit_dice_used": {},
            },
        }
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """INSERT INTO characters (id, vk_user_id, name, data, pdf_hash, active)
                   VALUES (1, 100, 'Герой', ?, 'hash', 1)""",
                (json.dumps(data, ensure_ascii=False),),
            )

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def test_campaign_rest_potion_and_isolation_smoke(self):
        from app.campaign_memory import bind_peer_to_campaign

        bind_peer_to_campaign(9001, "campaign-a", self.db_path)
        self.assertTrue(characters.select_character(100, 1, peer_id=9001))
        self.assertTrue(characters.set_current_hp(100, 1, 5, peer_id=9001)[0])
        with patch("engine.dice.roll", return_value=SimpleNamespace(total=6)):
            ok, message = characters.short_rest(100, 1, peer_id=9001, dice_count=1)
        self.assertTrue(ok, message)
        active = characters.get_active_character(100, peer_id=9001)
        self.assertEqual(active["data"]["game_state"]["current_hp"], 13)

        self.assertTrue(characters.set_current_hp(100, 1, 5, peer_id=9001)[0])
        ok, message = characters.use_healing_potion(100, 1, peer_id=9001, heal_total=7)
        self.assertTrue(ok, message)
        active = characters.get_active_character(100, peer_id=9001)
        self.assertEqual(active["data"]["game_state"]["current_hp"], 12)
        self.assertEqual(active["data"]["game_state"]["extra_inventory"], [])

        ok, message = characters.long_rest(100, 1, peer_id=9001)
        self.assertTrue(ok, message)
        active = characters.get_active_character(100, peer_id=9001)
        self.assertEqual(active["data"]["game_state"]["current_hp"], 20)
        self.assertEqual(active["data"]["game_state"]["used_slots"], [0, 0])

        bind_peer_to_campaign(9001, "campaign-b", self.db_path)
        self.assertTrue(characters.select_character(100, 1, peer_id=9001))
        fresh = characters.get_active_character(100, peer_id=9001)
        self.assertEqual(fresh["data"]["game_state"]["current_hp"], 20)
        self.assertEqual(fresh["data"]["game_state"]["used_slots"], [2, 1])
        self.assertEqual(fresh["data"]["game_state"]["extra_inventory"], ["зелье лечения"])


class NewCampaignConfirmationTests(unittest.TestCase):
    def setUp(self):
        import main

        self.main = main
        main._pending_new_campaigns.clear()

    def tearDown(self):
        self.main._pending_new_campaigns.clear()

    def test_bound_peer_requires_confirmation_then_repeat_confirms(self):
        with patch.object(self.main, "_campaign_bound_for_peer", return_value=True), patch.object(
            self.main, "_start_new_campaign_from_prompt", return_value="Новая сцена"
        ) as start:
            first = self.main._request_new_campaign(2000000001, 100, "начинаем новую кампанию")
            self.assertIn("Создать новую кампанию", first)
            start.assert_not_called()
            second = self.main._request_new_campaign(2000000001, 100, "начинаем новую кампанию")
            self.assertEqual(second, "Новая сцена")
            start.assert_called_once()

    def test_unbound_peer_starts_immediately(self):
        with patch.object(self.main, "_campaign_bound_for_peer", return_value=False), patch.object(
            self.main, "_start_new_campaign_from_prompt", return_value="Новая сцена"
        ) as start:
            result = self.main._request_new_campaign(2000000001, 100, "начинаем новую кампанию")
            self.assertEqual(result, "Новая сцена")
            start.assert_called_once()

    def test_campaign_command_confirm_executes_pending_prompt(self):
        self.main._pending_new_campaigns[(2000000001, 100)] = {
            "prompt": "начинаем новую кампанию",
            "created_at": time.monotonic(),
        }
        with patch.object(self.main, "send_message") as send, patch.object(
            self.main, "_start_new_campaign_from_prompt", return_value="Новая сцена"
        ) as start:
            self.main.handle_campaign_command(100, 2000000001, "/кампания новая подтвердить")
        start.assert_called_once_with(2000000001, "начинаем новую кампанию")
        send.assert_called_once()
        self.assertNotIn((2000000001, 100), self.main._pending_new_campaigns)


class DisengageTurnTests(unittest.TestCase):
    def test_disengage_consumes_action_and_sets_flag(self):
        from app import vk_combat

        actor = _combatant("Hero", CombatSide.PLAYER)
        target = _combatant("Goblin", CombatSide.ENEMY)
        state = CombatState(combatants=[actor, target], current_turn_index=0)
        with patch.object(vk_combat, "_combat_state", return_value=(None, None, state)), patch.object(
            vk_combat, "_require_current_player", return_value=actor
        ), patch.object(vk_combat, "_finish_player_turn", return_value="done") as finish:
            result = vk_combat.disengage_turn(1, 2)
        self.assertEqual(result, "done")
        self.assertTrue(actor.action_budget.action_used)
        self.assertTrue(actor.action_budget.disengaged_this_turn)
        finish.assert_called_once()


if __name__ == "__main__":
    unittest.main()
