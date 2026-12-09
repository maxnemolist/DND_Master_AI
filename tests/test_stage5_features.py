"""Stage 5: reputation/dynamic prices, character-NPC relationships,
turnkey adventure generation, structured stat-block editing on import,
and illustration generation (offline + mocked external backend).
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import adventure_generator, economy, illustrations, relationships
from app.statblock_editor import (
    apply_stat_block_edits,
    normalize_stat_block_raw,
    stat_block_to_form,
    validate_stat_block,
)


class _EconomyFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "campaign-test.db")
        self.patches = [
            patch("app.characters.DB_PATH", self.db_path),
            patch("app.economy.DB_PATH", self.db_path),
        ]
        for item in self.patches:
            item.start()
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """CREATE TABLE characters (
                    id INTEGER PRIMARY KEY, vk_user_id INTEGER NOT NULL,
                    name TEXT NOT NULL, data TEXT NOT NULL,
                    pdf_hash TEXT NOT NULL, active INTEGER DEFAULT 1
                )"""
            )
            db.execute(
                "INSERT INTO characters(id, vk_user_id, name, data, pdf_hash, active) "
                "VALUES (1, 100, 'Герой', ?, 'hash', 1)",
                (json.dumps({"game_state": {"gold": 500}}, ensure_ascii=False),),
            )
        economy.init_economy()
        relationships.init_relationships()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.tmp.cleanup()


class RelationshipTests(_EconomyFixture):
    def test_adjust_clamps_and_labels(self):
        rel = relationships.adjust_relationship(100, 1, "Торговец", 80)
        self.assertEqual(rel["score"], 80)
        self.assertEqual(rel["disposition"], "allied")
        rel = relationships.adjust_relationship(100, 1, "Торговец", 80)
        self.assertEqual(rel["score"], 100)
        self.assertEqual(rel["event_count"], 2)
        rel = relationships.adjust_relationship(100, 1, "Торговец", -500)
        self.assertEqual(rel["score"], -100)
        self.assertEqual(rel["disposition"], "hostile")

    def test_unknown_character_rejected(self):
        with self.assertRaises(ValueError):
            relationships.adjust_relationship(999, 42, "Торговец", 5)

    def test_reputation_is_mean_of_known_npcs(self):
        relationships.adjust_relationship(100, 1, "Староста", 60)
        relationships.adjust_relationship(100, 1, "Торговец", -20)
        reputation = relationships.get_reputation(100, 1)
        self.assertEqual(reputation["score"], 20)
        self.assertEqual(reputation["label"], "дружелюбно")
        self.assertEqual(reputation["known_npcs"], 2)

    def test_stranger_is_neutral(self):
        rel = relationships.get_or_neutral_relationship(100, 1, "Незнакомец")
        self.assertEqual(rel["score"], 0)
        self.assertEqual(rel["price_factor"], 1.0)


class DynamicPriceTests(_EconomyFixture):
    def test_neutral_price_unchanged(self):
        price, factor = economy.compute_dynamic_price(50)
        self.assertEqual((price, factor), (50, 1.0))

    def test_friendly_discount_and_hostile_surcharge(self):
        self.assertEqual(economy.compute_dynamic_price(50, reputation_score=100), (38, 0.75))
        price, factor = economy.compute_dynamic_price(50, reputation_score=-100)
        self.assertEqual((price, factor), (63, 1.25))

    def test_scarcity_after_purchase_raises_next_offer(self):
        economy.set_balance(100, 1, 500)
        first = economy.create_offer(100, 1, "Торговец", "Факел", 10)
        ok, _ = economy.purchase(100, 1, first)
        self.assertTrue(ok)
        second = economy.create_offer(100, 1, "Торговец", "Факел", 10)
        offers = {o["id"]: o for o in economy.list_offers(100, 1)}
        # +2 relationship hands a small discount, scarcity a 5% demand
        # surcharge — net factor for score +2 is 0.995 * 1.05 = 1.04475.
        self.assertEqual(offers[second]["base_price_gp"], 10)
        self.assertEqual(offers[second]["price_factor"], 1.0448)
        self.assertEqual(offers[second]["price_gp"], 10)  # round(10 * 1.0448)

    def test_purchase_warms_merchant_relationship(self):
        economy.set_balance(100, 1, 100)
        offer_id = economy.create_offer(100, 1, "Торговец", "Факел", 10)
        economy.purchase(100, 1, offer_id)
        rel = relationships.get_relationship(100, 1, "Торговец")
        self.assertIsNotNone(rel)
        self.assertEqual(rel["score"], 2)

    def test_list_offers_shows_reputation_breakdown(self):
        relationships.adjust_relationship(100, 1, "Торговец", 40)
        economy.create_offer(100, 1, "Торговец", "Зелье лечения", 50)
        offer = economy.list_offers(100, 1)[0]
        self.assertEqual(offer["reputation_score"], 40)
        self.assertEqual(offer["price_gp"], 45)  # 50 * 0.90


class StatBlockEditorTests(unittest.TestCase):
    def test_russian_aliases_normalize(self):
        raw = {
            "tier": "босс", "archetype": "атаман",
            "ac": "15", "hp": 30,
            "attacks": [{
                "name": "Секира", "урон": "1d8+2",
                "тип урона": "режущий", "бонус атаки": 4,
            }],
        }
        result = validate_stat_block(raw)
        self.assertTrue(result["valid"], result["errors"])
        self.assertEqual(result["stat_block"]["tier"], "boss")
        self.assertEqual(result["stat_block"]["armor_class"], 15)
        self.assertEqual(result["stat_block"]["attacks"][0]["damage_type"], "Slashing")

    def test_invalid_block_reports_fields(self):
        result = validate_stat_block({"tier": "boss", "archetype": "x", "armor_class": 99})
        self.assertFalse(result["valid"])
        self.assertTrue(any(e["field"] == "armor_class" for e in result["errors"]))

    def test_missing_block_is_invalid_not_exception(self):
        result = validate_stat_block(None)
        self.assertFalse(result["valid"])
        self.assertIsNone(result["stat_block"])

    def test_apply_edits_merges_attack_by_name(self):
        raw = normalize_stat_block_raw({
            "tier": "minion", "archetype": "goblin", "armor_class": 13,
            "attacks": [{"name": "Кинжал", "damage_dice": "1d4",
                         "damage_type": "Piercing", "to_hit_bonus": 2}],
        })
        result = apply_stat_block_edits(raw, {
            "armor_class": 15,
            "attacks": [{"name": "Кинжал", "to_hit_bonus": 5}],
        })
        self.assertTrue(result["valid"], result["errors"])
        self.assertEqual(result["stat_block"]["armor_class"], 15)
        self.assertEqual(result["stat_block"]["attacks"][0]["to_hit_bonus"], 5)
        self.assertEqual(result["stat_block"]["attacks"][0]["damage_dice"], "1d4")

    def test_form_flattens_block(self):
        result = validate_stat_block({"tier": "elite", "archetype": "orc", "ac": 14, "hp": 22})
        form = stat_block_to_form(result["stat_block"])
        self.assertEqual(form["armor_class"], 14)
        self.assertEqual(form["hit_points"], 22)
        self.assertEqual(form["archetype"], "orc")


class AdventureGeneratorTests(unittest.TestCase):
    def test_offline_generation_is_valid_and_deterministic(self):
        first = adventure_generator.generate_adventure("северное фэнтези", seed=7)
        second = adventure_generator.generate_adventure("северное фэнтези", seed=7)
        self.assertEqual(first, second)
        self.assertEqual(adventure_generator.validate_adventure_draft(first), [])
        names = {loc["name"] for loc in first["locations"]}
        self.assertIn(first["starting_location"], names)
        enemy = next(n for n in first["npcs"] if n["category"] == "enemy")
        self.assertIsNotNone(enemy["stat_block"])

    def test_normalize_repairs_graph(self):
        raw = {
            "name": "Тест", "starting_location": "Несуществующая",
            "locations": [
                {"name": "Город", "connections": ["Лес", "Город", "Призрак"]},
                {"name": "Лес", "connections": []},
            ],
            "npcs": [{"name": "Ведьма", "category": "enemy",
                      "stat_block": {"tier": "босс", "archetype": "ведьма", "hp": 40}}],
        }
        draft = adventure_generator.normalize_adventure_draft(raw)
        self.assertEqual(draft["starting_location"], "Город")
        town = next(l for l in draft["locations"] if l["name"] == "Город")
        forest = next(l for l in draft["locations"] if l["name"] == "Лес")
        self.assertEqual(town["connections"], ["Лес"])
        self.assertIn("Город", forest["connections"])  # bidirectional repair
        self.assertEqual(draft["npcs"][0]["stat_block"]["hit_points"], 40)
        self.assertEqual(draft["npcs"][0]["max_hp"], 40)  # synced from block

    def test_llm_draft_is_normalized(self):
        def fake_chat(model, messages, **kwargs):
            return {
                "name": "Модельное", "starting_location": "Гавань",
                "locations": [{"name": "Гавань", "description": "Корабли"}],
                "npcs": [{"name": "Капитан", "category": "npc"}],
            }

        draft = adventure_generator.generate_adventure_with_llm(
            "море", chat_json=fake_chat
        )
        self.assertEqual(draft["name"], "Модельное")
        self.assertEqual(adventure_generator.validate_adventure_draft(draft), [])

    def test_llm_failure_falls_back_offline(self):
        def broken_chat(model, messages, **kwargs):
            raise RuntimeError("provider down")

        draft = adventure_generator.generate_adventure_with_llm(
            "море", chat_json=broken_chat
        )
        self.assertTrue(draft["locations"])
        self.assertEqual(adventure_generator.validate_adventure_draft(draft), [])


class IllustrationTests(unittest.TestCase):
    def test_prompt_mentions_subject_and_style(self):
        prompt = illustrations.build_illustration_prompt("Дракон", style="portrait")
        self.assertIn("Дракон", prompt)
        self.assertIn("portrait", prompt)
        self.assertIn("No text", prompt)

    def test_local_png_and_svg_render(self):
        png = illustrations.render_local_png("Дракон")
        self.assertTrue(png.startswith(b"\x89PNG"))
        svg = illustrations.render_local_svg("Дракон")
        self.assertIn("<svg", svg)
        self.assertIn("Дракон", svg)

    def test_generate_writes_local_scene(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(illustrations, "_image_provider", return_value="local"):
                meta = illustrations.generate_illustration(
                    "Заброшенная башня", kind="scene", directory=Path(tmp)
                )
            self.assertEqual(meta["provider"], "local")
            self.assertTrue(meta["filename"].endswith(".svg"))
            self.assertTrue((Path(tmp) / meta["filename"]).is_file())

    def test_generate_reports_ai_when_backend_returns_bytes(self):
        png = illustrations.render_local_png("Герой")
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(illustrations, "_image_provider", return_value="openai"):
                with patch.object(illustrations, "_generate_external", return_value=png):
                    meta = illustrations.generate_illustration(
                        "Герой", kind="portrait", directory=Path(tmp)
                    )
            self.assertEqual(meta["provider"], "ai")
            self.assertTrue((Path(tmp) / meta["filename"]).is_file())

    def test_vega_provider_uses_vega_backend(self):
        png = illustrations.render_local_png("Ведьма")
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(illustrations, "_image_provider", return_value="vega"):
                with patch.object(illustrations, "_generate_vega", return_value=png) as vega:
                    with patch.object(illustrations, "_generate_external", return_value=None) as ext:
                        meta = illustrations.generate_illustration(
                            "Ведьма", kind="scene", directory=Path(tmp)
                        )
            self.assertEqual(meta["provider"], "ai")
            self.assertTrue((Path(tmp) / meta["filename"]).is_file())
            vega.assert_called_once()
            ext.assert_not_called()

    def test_vega_failure_falls_back_to_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(illustrations, "_image_provider", return_value="vega"):
                with patch.object(illustrations, "_generate_vega", return_value=None):
                    meta = illustrations.generate_illustration(
                        "Ведьма", kind="scene", directory=Path(tmp)
                    )
            self.assertEqual(meta["provider"], "local")

    def test_comfyui_provider_uses_local_backend(self):
        png = illustrations.render_local_png("Тыква")
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(illustrations, "_image_provider", return_value="comfyui"):
                with patch.object(illustrations, "_generate_comfyui", return_value=png) as comfy:
                    with patch.object(illustrations, "_generate_vega", return_value=None) as vega:
                        meta = illustrations.generate_illustration(
                            "Тыква", kind="scene", directory=Path(tmp)
                        )
            self.assertEqual(meta["provider"], "ai")
            self.assertTrue((Path(tmp) / meta["filename"]).is_file())
            comfy.assert_called_once()
            vega.assert_not_called()

    def test_comfyui_failure_falls_back_to_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(illustrations, "_image_provider", return_value="comfyui"):
                with patch.object(illustrations, "_generate_comfyui", return_value=None):
                    meta = illustrations.generate_illustration(
                        "Тыква", kind="scene", directory=Path(tmp)
                    )
            self.assertEqual(meta["provider"], "local")

    def test_illustration_available_reports_provider(self):
        with patch.dict(
            os.environ,
            {"REALM_IMAGE_PROVIDER": "vega", "VEGA_API_KEY": "test-key"},
            clear=False,
        ):
            info = illustrations.illustration_available()
            self.assertEqual(info["provider"], "vega")
            self.assertTrue(info["external_configured"])
        with patch.dict(
            os.environ,
            {"REALM_IMAGE_PROVIDER": "comfyui"},
            clear=False,
        ):
            info = illustrations.illustration_available()
            self.assertEqual(info["provider"], "comfyui")
            self.assertTrue(info["external_configured"])
        with patch.dict(
            os.environ,
            {"REALM_IMAGE_PROVIDER": "local", "VEGA_API_KEY": "test-key"},
            clear=False,
        ):
            info = illustrations.illustration_available()
            self.assertEqual(info["provider"], "local")
            self.assertFalse(info["external_configured"])

    def test_empty_subject_rejected(self):
        with self.assertRaises(ValueError):
            illustrations.generate_illustration("  ")


class AdminStage5Tests(unittest.TestCase):
    def test_generate_draft_writes_source_and_draft(self):
        import admin_server

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(admin_server, "ADVENTURES_DIR", root):
                result = admin_server.generate_adventure_draft({
                    "theme": "пирати", "party_level": 2, "party_size": 4,
                })
                folder = root / result["id"]
                self.assertTrue((folder / "source.json").is_file())
                self.assertTrue((folder / "draft.json").is_file())
                self.assertTrue(result["draft"]["locations"])

    def test_edit_stat_block_updates_draft_and_rejects_invalid(self):
        import admin_server

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(admin_server, "ADVENTURES_DIR", root):
                result = admin_server.generate_adventure_draft({"theme": "лес"})
                adventure_id = result["id"]
                enemy_name = next(
                    n["name"] for n in result["draft"]["npcs"]
                    if n["category"] == "enemy"
                )
                edited = admin_server.edit_adventure_stat_block(
                    adventure_id, enemy_name, {"armor_class": 17, "hit_points": 55}
                )
                self.assertEqual(edited["stat_block"]["armor_class"], 17)
                draft = json.loads(
                    (root / adventure_id / "draft.json").read_text(encoding="utf-8")
                )
                npc = next(n for n in draft["npcs"] if n["name"] == enemy_name)
                self.assertEqual(npc["ac"], 17)
                self.assertEqual(npc["max_hp"], 55)
                with self.assertRaises(ValueError) as ctx:
                    admin_server.edit_adventure_stat_block(
                        adventure_id, enemy_name, {"armor_class": 99}
                    )
                self.assertIn("armor_class", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
