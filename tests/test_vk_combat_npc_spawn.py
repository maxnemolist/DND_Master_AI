"""Tests for explicitly materialising generic foes in the current VK scene."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import vk_combat
from world.npc import NPCDisposition


class CombatNPCResolutionTests(unittest.TestCase):
    def test_generic_guard_role_is_recognised(self):
        self.assertEqual(vk_combat._infer_generic_combat_archetype("стражник"), "guard")
        self.assertEqual(vk_combat._infer_generic_combat_archetype("городской охранник"), "guard")
        self.assertIsNone(vk_combat._infer_generic_combat_archetype("лорд Артур"))

    def test_npc_can_be_found_by_a_unique_partial_name_or_alias(self):
        named = SimpleNamespace(name="Стражник у ворот", aliases=["караульный"])
        self.assertIs(
            vk_combat._resolve_available_npc([named], "стражник"),
            named,
        )
        self.assertIs(
            vk_combat._resolve_available_npc([named], "караульный"),
            named,
        )

    def test_ambiguous_partial_name_is_rejected(self):
        guards = [
            SimpleNamespace(name="Стражник у ворот", aliases=[]),
            SimpleNamespace(name="Стражник во дворе", aliases=[]),
        ]
        with self.assertRaisesRegex(ValueError, "подходит нескольким NPC"):
            vk_combat._resolve_available_npc(guards, "стражник")

    def test_unknown_non_generic_name_is_not_auto_created(self):
        service = SimpleNamespace(db_factory=Mock())
        session = SimpleNamespace(current_location=SimpleNamespace(name="Таверна"))
        self.assertIsNone(
            vk_combat._materialize_explicit_combat_npc(service, session, "Лорд Артур")
        )
        service.db_factory.assert_not_called()

    def test_explicit_guard_is_persisted_and_added_to_scene(self):
        location = SimpleNamespace(name="Старая крепость", npcs_present=[])
        session = SimpleNamespace(
            current_location=location,
            campaign=SimpleNamespace(id="campaign-1"),
            story_arc=None,
            npcs={},
        )
        npc = SimpleNamespace(
            name="стражник",
            aliases=[],
            is_alive=True,
            location_name=location.name,
            disposition=NPCDisposition.NEUTRAL,
        )
        db = SimpleNamespace(
            commit=Mock(),
            rollback=Mock(),
            close=Mock(),
        )
        npc_repo = SimpleNamespace(
            list_by_campaign=Mock(return_value=[]),
            save=Mock(),
        )
        location_repo = SimpleNamespace(upsert=Mock())

        with (
            patch.object(service := SimpleNamespace(db_factory=Mock(return_value=db)), "db_factory") as db_factory,
            patch("db.repositories.npc_repo.NPCRepository", return_value=npc_repo),
            patch("db.repositories.location_repo.LocationRepository", return_value=location_repo),
            patch("bot.scene_hydration._build_npc_by_context", return_value=npc) as build_npc,
        ):
            result = vk_combat._materialize_explicit_combat_npc(
                service, session, "стражник"
            )

        self.assertIs(result, npc)
        build_npc.assert_called_once_with(
            name="стражник",
            location_name="Старая крепость",
            arc=None,
            world_role_hint="guard",
        )
        self.assertEqual(npc.disposition, NPCDisposition.HOSTILE)
        npc_repo.save.assert_called_once_with(npc, "campaign-1")
        location_repo.upsert.assert_called_once_with(location, "campaign-1")
        self.assertEqual(location.npcs_present, ["стражник"])
        self.assertIs(session.npcs["стражник"], npc)
        db.commit.assert_called_once()
        db.rollback.assert_not_called()
        db.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
