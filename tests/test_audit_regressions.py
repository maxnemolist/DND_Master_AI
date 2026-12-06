"""Regression tests for the read-only audit fixes (2026-12-06)."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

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


if __name__ == "__main__":
    unittest.main()
