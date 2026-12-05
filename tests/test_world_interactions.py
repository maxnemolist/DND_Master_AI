"""Regression tests for deterministic, persistent scene interactions."""

import unittest
from types import SimpleNamespace

from ai.entity_resolver import EntityResolver
from ai.models import InterpretedAction
from ai.scene_context import build_scene_context
from ai.world_generator import WorldGenerator
from engine.validators import ActionType
from world.interactions import (
    describe_interactables,
    get_blocked_exits,
    get_exit_blocker,
    get_interactable_names,
    interact_with_object,
    sanitize_generated_state_flags,
)
from world.location import Location


class SceneInteractionTests(unittest.TestCase):
    def make_door_location(self) -> Location:
        return Location(
            name="Старый проход",
            description="Каменная дверь закрывает проход.",
            connections=["Внутренний зал"],
            state_flags={
                "door:Стальная дверь:open": False,
                "door:Стальная дверь:locked": False,
                "door:Стальная дверь:unlocks:Внутренний зал": True,
            },
        )

    def test_interactable_appears_in_scene_context_and_resolves(self) -> None:
        location = self.make_door_location()
        self.assertEqual(get_interactable_names(location), ["Стальная дверь"])
        self.assertEqual(describe_interactables(location), ["Стальная дверь — закрыта"])

        context = build_scene_context(location, {})
        self.assertIn("Стальная дверь", context.visible_objects)
        self.assertIn("Стальная дверь — закрыта", context.visible_interactables)
        self.assertEqual(context.blocked_exits, ["Внутренний зал: дверь «Стальная дверь» закрыта"])

        action = InterpretedAction(
            action_type=ActionType.INTERACT,
            actor_name="Магнус",
            target_name="Стальная дверь",
            raw_input="Я открываю стальную дверь",
        )
        resolved = EntityResolver.resolve(action, location=location, npcs={})
        self.assertEqual(resolved.status, "resolved")
        self.assertEqual(resolved.resolved_entity, "Стальная дверь")

    def test_finalized_combat_is_not_exposed_as_active_scene_context(self) -> None:
        location = self.make_door_location()
        finalized_combat = SimpleNamespace(
            is_active=False,
            combatants=[],
            round_number=4,
            current_turn_index=0,
        )
        context = build_scene_context(location, {}, finalized_combat)
        self.assertFalse(context.in_combat)
        self.assertEqual(context.enemies_visible, [])
        self.assertIsNone(context.combat_summary)

    def test_closed_door_blocks_move_until_opened(self) -> None:
        location = self.make_door_location()
        move = InterpretedAction(
            action_type=ActionType.MOVE,
            actor_name="Магнус",
            target_name="Внутренний зал",
            raw_input="Я иду во внутренний зал",
        )
        blocked = EntityResolver.resolve(move, location=location, npcs={})
        self.assertEqual(blocked.status, "unknown")
        self.assertIn("дверь", blocked.reason)

        result = interact_with_object(
            location,
            target_name="Стальная дверь",
            raw_input="Я открываю стальную дверь",
            actor_name="Магнус",
        )
        self.assertIn("открывает", result.summary)
        self.assertTrue(location.state_flags["door:Стальная дверь:open"])
        self.assertIsNone(get_exit_blocker(location, "Внутренний зал"))
        self.assertEqual(get_blocked_exits(location), [])

        allowed = EntityResolver.resolve(move, location=location, npcs={})
        self.assertEqual(allowed.status, "resolved")
        self.assertEqual(allowed.resolved_entity, "Внутренний зал")

    def test_locked_door_requires_its_specific_key(self) -> None:
        location = Location(
            name="Архив",
            description="Запертая дверь ведёт в хранилище.",
            connections=["Хранилище"],
            state_flags={
                "door:Дверь архива:open": False,
                "door:Дверь архива:locked": True,
                "door:Дверь архива:unlocks:Хранилище": True,
                "door:Дверь архива:key:Медный ключ": True,
            },
        )
        without_key = interact_with_object(
            location,
            target_name="Дверь архива",
            raw_input="Я открываю дверь архива",
            inventory=SimpleNamespace(items=[], equipped={}),
            actor_name="Магнус",
        )
        self.assertIn("заперта", without_key.summary)
        self.assertTrue(location.state_flags["door:Дверь архива:locked"])
        self.assertEqual(get_blocked_exits(location), ["Хранилище"])

        inventory = SimpleNamespace(
            items=[SimpleNamespace(name="Медный ключ")],
            equipped={},
        )
        opened = interact_with_object(
            location,
            target_name="Дверь архива",
            raw_input="Я открываю дверь архива ключом Медный ключ",
            inventory=inventory,
            actor_name="Магнус",
        )
        self.assertIn("открывает", opened.summary)
        self.assertFalse(location.state_flags["door:Дверь архива:locked"])
        self.assertTrue(location.state_flags["door:Дверь архива:open"])
        self.assertEqual(get_blocked_exits(location), [])

    def test_lever_activation_unlocks_a_new_route_once(self) -> None:
        location = Location(
            name="Машинный зал",
            description="На стене закреплён старый рычаг.",
            state_flags={
                "lever:Рычаг подъёмника:activated": False,
                "lever:Рычаг подъёмника:unlocks:Верхняя галерея": True,
                "exit:Верхняя галерея:unlocked": False,
            },
        )
        first = interact_with_object(
            location,
            target_name="Рычаг подъёмника",
            raw_input="Я тяну рычаг подъёмника вниз",
            actor_name="Магнус",
        )
        self.assertIn("активирует", first.summary)
        self.assertTrue(location.state_flags["lever:Рычаг подъёмника:activated"])
        self.assertTrue(location.state_flags["exit:Верхняя галерея:unlocked"])
        self.assertIn("Верхняя галерея", location.unlocked_exits)

        second = interact_with_object(
            location,
            target_name="Рычаг подъёмника",
            raw_input="Я снова тяну рычаг",
            actor_name="Магнус",
        )
        self.assertIn("уже активирован", second.summary)
        self.assertEqual(location.unlocked_exits.count("Верхняя галерея"), 1)

    def test_closing_door_blocks_route_again(self) -> None:
        location = self.make_door_location()
        interact_with_object(
            location, target_name="Стальная дверь",
            raw_input="Я открываю дверь",
        )
        closed = interact_with_object(
            location, target_name="Стальная дверь",
            raw_input="Я закрываю дверь",
        )
        self.assertIn("закрывает", closed.summary)
        self.assertEqual(get_exit_blocker(location, "Внутренний зал"), "дверь «Стальная дверь» закрыта")

    def test_negated_interaction_does_not_change_state(self) -> None:
        location = self.make_door_location()
        result = interact_with_object(
            location,
            target_name="Стальная дверь",
            raw_input="Я не открываю стальную дверь",
        )
        self.assertIn("не меняет", result.summary)
        self.assertFalse(location.state_flags["door:Стальная дверь:open"])

    def test_generated_state_flags_are_strict_booleans_and_bounded(self) -> None:
        self.assertEqual(
            sanitize_generated_state_flags({
                "door:Gate:open": False,
                "lever:Switch:activated": True,
                "fake": "true",
                "number": 1,
                "": True,
                "x" * 241: True,
            }),
            {
                "door:Gate:open": False,
                "lever:Switch:activated": True,
            },
        )

    def test_location_flags_survive_realai_database_round_trip(self) -> None:
        from db.database import get_engine, get_session_factory, init_db
        from db.repositories.campaign_repo import CampaignRepository
        from db.repositories.location_repo import LocationRepository
        from world.campaign import Campaign

        engine = get_engine("sqlite:///:memory:")
        try:
            init_db(engine)
            factory = get_session_factory(engine)
            campaign = Campaign(name="Interaction persistence test")
            location = self.make_door_location()
            with factory() as db:
                CampaignRepository(db).save(campaign)
                LocationRepository(db).save(location, campaign.id)
                db.commit()

            with factory() as db:
                restored = LocationRepository(db).get_by_name(location.name, campaign.id)

            self.assertIsNotNone(restored)
            self.assertEqual(restored.state_flags, location.state_flags)
            self.assertEqual(get_blocked_exits(restored), ["Внутренний зал"])
        finally:
            engine.dispose()

    def test_world_generator_preserves_generated_interaction_flags(self) -> None:
        class FakeClient:
            def chat_json(self, *args, **kwargs):
                return {
                    "name": "Переход",
                    "description": "Узкий каменный проход.",
                    "connections": ["Зал за дверью"],
                    "state_flags": {
                        "door:Каменная дверь:open": False,
                        "door:Каменная дверь:locked": False,
                        "door:Каменная дверь:unlocks:Зал за дверью": True,
                    },
                }

        location = WorldGenerator(FakeClient()).generate(
            campaign_context="",
            location_type="connected_area",
            location_name="Переход",
            language="ru",
        )
        self.assertFalse(location.state_flags["door:Каменная дверь:open"])
        self.assertEqual(get_interactable_names(location), ["Каменная дверь"])


if __name__ == "__main__":
    unittest.main()
