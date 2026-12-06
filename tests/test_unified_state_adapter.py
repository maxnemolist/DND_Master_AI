"""Tests for the read-only unified character state adapter."""

import copy
import json
import sqlite3
from datetime import datetime
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import characters
from db.database import Base, get_engine, get_session_factory
from db.models import CampaignRow, LocationRow, NPCRow
from app.state_adapter import (
    compare_campaign_views, compare_character_views, from_realmai_character_row, from_realm_campaign_rows,
    from_vk_character_data, from_vk_character_row,
    load_vk_campaign_state, load_vk_character_state,
)


class UnifiedCharacterAdapterTests(unittest.TestCase):
    def test_pdf_hp_and_ac_are_independent(self):
        source = {
            "name": "Магнус",
            "hp": "42/81",
            "max_hp": "81",
            "armor_class": "19",
            "strength": "20",
            "fields": {"text_26ccgh": "12"},
            "game_state": {"current_hp": 37, "max_hp": 81},
        }

        result = from_vk_character_data(12, source, owner_id=99)

        self.assertEqual(result.source, "vk_pdf")
        self.assertEqual(result.current_hp, 37)
        self.assertEqual(result.max_hp, 81)
        self.assertEqual(result.armor_class, 19)
        self.assertEqual(result.ability_scores, {"strength": 20, "dexterity": 12})

    def test_legacy_pdf_widget_fields_and_gold_are_supported(self):
        result = from_vk_character_data(2, {
            "name": "Старый лист",
            "hp": "",
            "game_state": {"gold": 17},
            "fields": {
                "text_9efgi": "44",
                "text_6agjh": "16",
            },
        })

        self.assertEqual(result.current_hp, 44)
        self.assertEqual(result.max_hp, 44)
        self.assertEqual(result.armor_class, 16)
        self.assertEqual(result.currency, {"gold": 17})

    def test_hp_parser_never_uses_ac_as_hp(self):
        result = from_vk_character_data(1, {
            "name": "Тест",
            "hp": "",
            "max_hp": "81",
            "armor_class": "19",
            "game_state": {},
        })
        self.assertEqual(result.current_hp, 81)
        self.assertEqual(result.max_hp, 81)
        self.assertEqual(result.armor_class, 19)

    def test_dice20_runtime_state_and_inventory_are_mapped(self):
        source = {
            "name": "Арден",
            "hp": "72",
            "max_hp": "81",
            "armor_class": "19",
            "dice20_export": {"version": 1, "character": {"inventory": [{"id": "i1", "name": "Молот"}]}},
            "dice20_sheet": {
                "level": 7,
                "current_hp": 72,
                "max_hp": 81,
                "temp_hp": 4,
                "ability_scores": {"strength": 20},
                "resources": [{"name": "Кости превосходства", "current": 4, "max": 5}],
                "spell_slots": [2, 1],
                "used_slots": [1, 0],
                "currency": {"gold": 507},
            },
            "game_state": {"current_hp": 70, "max_hp": 81, "temp_hp": 4},
        }

        result = from_vk_character_data(5, source)

        self.assertEqual(result.source, "vk_dice20")
        self.assertEqual(result.current_hp, 70)
        self.assertEqual(result.max_hp, 81)
        self.assertEqual(result.temporary_hp, 4)
        self.assertEqual(result.inventory[0]["name"], "Молот")
        self.assertEqual(result.resources[0]["current"], 4)
        self.assertEqual(result.spell_slots, [2, 1])
        self.assertEqual(result.used_spell_slots, [1, 0])
        self.assertEqual(result.currency["gold"], 507)

    def test_adapter_does_not_mutate_source_and_preserves_unknown_fields(self):
        source = {
            "name": "Лириэль",
            "hp": "24/30",
            "armor_class": "15",
            "game_state": {"current_hp": 20, "max_hp": 30, "extra_inventory": ["Ключ"]},
            "unknown_future_field": {"keep": True},
        }
        original = copy.deepcopy(source)

        result = from_vk_character_data(8, source)

        self.assertEqual(source, original)
        self.assertEqual(result.raw_source["unknown_future_field"], {"keep": True})
        self.assertEqual(result.inventory, [{"name": "Ключ", "quantity": 1, "source": "legacy_extra"}])

    def test_realmai_row_preserves_composite_identity_and_maps_inventory_resources(self):
        row = {
            "discord_user_id": 321,
            "campaign_id": "campaign-abc",
            "character_json": json.dumps({
                "name": "Элара", "race": "Elf", "char_class": "Wizard",
                "level": 5, "ability_scores": {
                    "STR": 8, "DEX": 14, "CON": 12,
                    "INT": 18, "WIS": 13, "CHA": 10,
                },
                "hp": 22, "max_hp": 30, "temporary_hp": 3,
                "ac": 15, "speed": 30,
            }),
            "inventory_json": json.dumps({
                "gold": 42,
                "items": [{"name": "Посох", "quantity": 1}],
                "equipped": {"Main Hand": {"name": "Кинжал", "quantity": 1}},
                "attuned": [],
            }),
            "spellcaster_json": json.dumps({
                "spell_slots_max": {"1": 4, "2": 3},
                "spell_slots_remaining": {"1": 2, "2": 1},
            }),
        }

        result = from_realmai_character_row(row)

        self.assertEqual(result.source, "realmai")
        self.assertEqual(result.character_id, "realmai:campaign-abc:321")
        self.assertEqual(result.owner_id, "321")
        self.assertEqual(result.current_hp, 22)
        self.assertEqual(result.max_hp, 30)
        self.assertEqual(result.temporary_hp, 3)
        self.assertEqual(result.armor_class, 15)
        self.assertEqual(result.ability_scores["intelligence"], 18)
        self.assertEqual(result.currency["gold"], 42)
        self.assertEqual(len(result.inventory), 2)
        self.assertEqual(result.used_spell_slots, [2, 2])

    def test_load_vk_character_state_reads_owned_character_without_mutating_save(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "campaign.db"
            with patch.object(characters, "DB_PATH", str(db_path)):
                characters.init_characters()
                saved = {
                    "name": "Илара",
                    "pdf_hash": "test-hash",
                    "hp": "11/20",
                    "armor_class": "14",
                    "game_state": {"current_hp": 9, "max_hp": 20},
                }
                character_id, _ = characters.save_character(456, saved)

                state = load_vk_character_state(456, character_id)
                stored = characters.get_character(456, character_id)
                missing = load_vk_character_state(999, character_id)

        self.assertIsNotNone(state)
        self.assertEqual(state.character_id, f"vk:456:{character_id}")
        self.assertEqual(state.current_hp, 9)
        self.assertEqual(state.max_hp, 20)
        self.assertEqual(state.armor_class, 14)
        self.assertEqual(json.loads(stored[2]), saved)
        self.assertIsNone(missing)

    def test_campaign_world_adapter_keeps_npc_secrets_separate(self):
        campaign = {
            "id": "camp-1",
            "name": "Пепельные земли",
            "created_at": "2026-12-01T10:00:00",
            "player_names": ["Лириэль", "Магнус"],
            "current_location": "Старая шахта",
            "interaction_count": 18,
            "combat_state_json": json.dumps({"is_active": True, "round_number": 2}),
        }
        location = {
            "id": 4,
            "name": "Старая шахта",
            "description": "Заброшенная шахта под холмом.",
            "connections": ["Лесная тропа"],
            "state_flags": {"gate_open": False},
        }
        npc = {
            "id": 9,
            "name": "Бран",
            "race": "Dwarf",
            "level": 3,
            "hp": 12,
            "max_hp": 20,
            "ac": 15,
            "is_alive": True,
            "location_name": "Старая шахта",
            "knowledge": ["Слышал шум из глубины."],
            "secrets": ["Он знает тайный вход."],
        }

        result = from_realm_campaign_rows(
            campaign, location_rows=[location], npc_rows=[npc], vk_peer_id=200001
        )

        self.assertEqual(result.campaign_id, "realm-campaign:camp-1")
        self.assertEqual(result.vk_peer_id, "200001")
        self.assertEqual(result.current_location.name, "Старая шахта")
        self.assertEqual(result.current_location.state_flags["gate_open"], False)
        self.assertEqual(result.npcs[0].entity_id, "realm-npc:camp-1:9")
        self.assertEqual(result.npcs[0].public_knowledge, ["Слышал шум из глубины."])
        self.assertEqual(result.npcs[0].private_secrets, ["Он знает тайный вход."])
        self.assertTrue(result.combat_state["is_active"])

    def test_load_vk_campaign_state_joins_binding_and_realm_world_read_only(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            vk_db_path = Path(temp_dir) / "campaign.db"
            with sqlite3.connect(vk_db_path) as vk_db:
                vk_db.execute(
                    "CREATE TABLE realm_vk_campaigns "
                    "(peer_id INTEGER PRIMARY KEY, campaign_id TEXT NOT NULL UNIQUE)"
                )
                vk_db.execute(
                    "INSERT INTO realm_vk_campaigns(peer_id, campaign_id) VALUES (?, ?)",
                    (777, "realm-campaign-1"),
                )

            engine = get_engine("sqlite:///:memory:")
            try:
                Base.metadata.create_all(engine)
                session_factory = get_session_factory(engine)
                session = session_factory()
                session.add(CampaignRow(
                    id="realm-campaign-1",
                    name="Сломанный маяк",
                    created_at=datetime(2026, 12, 1, 10, 0),
                    player_names=["Лириэль"],
                    current_location="Маяк",
                    interaction_count=4,
                    combat_state_json=json.dumps({"is_active": False}),
                ))
                session.add(LocationRow(
                    campaign_id="realm-campaign-1",
                    name="Маяк",
                    description="Старый маяк на скале.",
                ))
                session.add(NPCRow(
                    campaign_id="realm-campaign-1",
                    name="Смотритель",
                    race="Human",
                    char_class=None,
                    level=2,
                    ability_scores={"STR": 10, "DEX": 10, "CON": 10, "INT": 10, "WIS": 10, "CHA": 10},
                    hp=9,
                    max_hp=9,
                    ac=12,
                    disposition="neutral",
                    is_alive=True,
                    description="Молчаливый смотритель.",
                    personality="Осторожный",
                    location_name="Маяк",
                    aliases=[],
                    secrets=["Не говорит о пропавших кораблях."],
                    knowledge=["Видел огни в море."],
                    dialogue_history=[],
                ))
                session.commit()
                session.close()

                result = load_vk_campaign_state(
                    777, session_factory, vk_db_path=str(vk_db_path)
                )
                missing = load_vk_campaign_state(
                    778, session_factory, vk_db_path=str(vk_db_path)
                )
                with sqlite3.connect(vk_db_path) as vk_db:
                    binding_count = vk_db.execute(
                        "SELECT COUNT(*) FROM realm_vk_campaigns"
                    ).fetchone()[0]

            finally:
                engine.dispose()

        self.assertIsNotNone(result)
        self.assertEqual(result.campaign_id, "realm-campaign:realm-campaign-1")
        self.assertEqual(result.vk_peer_id, "777")
        self.assertEqual(result.current_location.name, "Маяк")
        self.assertEqual(result.npcs[0].name, "Смотритель")
        self.assertEqual(result.npcs[0].private_secrets, ["Не говорит о пропавших кораблях."])
        self.assertIsNone(missing)
        self.assertEqual(binding_count, 1)

    def test_shadow_comparison_reports_differences_without_mutating_inputs(self):
        source = {
            "name": "Магнус",
            "race": "Гифф",
            "class": "Воин",
            "level": "7",
            "hp": "72",
            "max_hp": "81",
            "armor_class": "19",
            "strength": "20",
            "game_state": {"current_hp": 72, "max_hp": 81, "temp_hp": 4},
        }
        unified = from_vk_character_data(14, source, owner_id=456)
        legacy_view = {
            "name": "Магнус",
            "race": "Гифф",
            "char_class": "Воин",
            "level": 7,
            "hp": 72,
            "max_hp": 81,
            "temp_hp": 4,
            "ac": 19,
            "ability_scores": {"STR": {"score": 20}},
        }
        original = copy.deepcopy(legacy_view)

        matching = compare_character_views(legacy_view, unified)
        self.assertTrue(matching.matches)
        self.assertEqual(legacy_view, original)

        legacy_view["ac"] = 18
        mismatch = compare_character_views(legacy_view, unified)
        self.assertFalse(mismatch.matches)
        self.assertEqual(mismatch.differences[0].field, "ac")
        self.assertEqual(mismatch.differences[0].legacy_value, 18)
        self.assertEqual(mismatch.differences[0].unified_value, 19)

    def test_campaign_shadow_comparison_detects_npc_and_world_differences(self):
        campaign = {
            "id": "camp-shadow",
            "name": "Пепельные земли",
            "player_names": ["Лириэль"],
            "current_location": "Маяк",
            "interaction_count": 8,
            "combat_state_json": json.dumps({"is_active": False}),
        }
        location = {
            "id": 1, "name": "Маяк", "description": "Старый маяк.",
            "connections": ["Порт"], "state_flags": {"door_open": True},
        }
        npc = {
            "id": 2, "name": "Смотритель", "race": "Human",
            "char_class": None, "level": 2, "hp": 9, "max_hp": 9, "ac": 12,
            "disposition": "neutral", "is_alive": True,
            "location_name": "Маяк", "aliases": [],
            "knowledge": ["Видел корабль."], "secrets": ["Скрывает письмо."],
            "description": "Старик.", "personality": "Молчаливый",
        }
        unified = from_realm_campaign_rows(
            campaign, location_rows=[location], npc_rows=[npc]
        )
        legacy = {
            "name": "Пепельные земли",
            "player_names": ["Лириэль"],
            "current_location": "Маяк",
            "interaction_count": 8,
            "combat_state_json": campaign["combat_state_json"],
            "locations": [location],
            "npcs": [npc],
        }

        matching = compare_campaign_views(legacy, unified)
        self.assertTrue(matching.matches)

        legacy["npcs"][0]["hp"] = 8
        mismatch = compare_campaign_views(legacy, unified)
        self.assertFalse(mismatch.matches)
        self.assertIn("npcs.Смотритель.hp", [item.field for item in mismatch.differences])

    def test_json_string_and_sqlite_row_shapes(self):
        payload = {"name": "Рин", "hp": "9/12", "armor_class": "14"}
        result = from_vk_character_data("22", json.dumps(payload))
        self.assertEqual(result.current_hp, 9)
        self.assertEqual(result.max_hp, 12)
        self.assertEqual(result.character_id, "vk:unknown:22")

        row = {"id": 22, "vk_user_id": 123, "data": json.dumps(payload)}
        adapted = from_vk_character_row(row)
        self.assertEqual(adapted.character_id, "vk:123:22")
        self.assertEqual(adapted.owner_id, "123")
        self.assertEqual(adapted.source_metadata["legacy_character_id"], "22")


if __name__ == "__main__":
    unittest.main()
