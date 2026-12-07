"""Tests for VK Dice20 JSON attachment import and confirmation staging."""

import json
import unittest
from unittest.mock import patch, MagicMock

from app import characters
from main import (
    build_dice20_character,
    dice20_preview,
    find_dice20_attachment,
    find_pdf_attachment,
    import_dice20_from_url,
)


def minimal_dice20_export():
    return {
        "version": 1,
        "exportedAt": "2026-12-05T07:02:07.979Z",
        "character": {
            "name": "Магнус",
            "race": {"id": "giff", "name": "Гифф"},
            "class": {"id": "fighter", "name": "Воин"},
            "subclass": {"id": "battlemaster", "name": "Мастер боя"},
            "background": {"id": "soldier", "name": "Солдат"},
            "level": 7,
            "ruleset": "2024",
            "skills": ["Атлетика", "Восприятие"],
            "expertise": [],
            "abilityScores": {
                "strength": 20,
                "dexterity": 12,
                "constitution": 17,
                "intelligence": 10,
                "wisdom": 11,
                "charisma": 8,
            },
            "proficiencyBonusOverride": None,
            "initiativeOverride": None,
            "runtimeState": {
                "currentHP": 81,
                "maxHP": 81,
                "tempHP": 0,
                "ac": 19,
                "speed": 30,
                "usedResources": {"Кости превосходства": 1},
                "classResourceOverrides": {},
                "spellSlots": [0] * 9,
                "usedSlots": [0] * 9,
                "deathSaves": {"successes": 0, "failures": 0},
                "hitDiceUsedPerClass": {"fighter": 0},
            },
            "combatWeapons": [{
                "name": "Боевой молот",
                "ability": "strength",
                "damageDice": "1к8",
                "damageType": "Дробящий",
                "proficient": True,
                "attackBonus": 0,
                "damageBonus": 0,
                "properties": "Универсальное",
            }],
            "inventory": [{
                "id": "item-1",
                "name": "Медный ключ",
                "category": "other",
                "quantity": 1,
                "equipped": False,
            }],
            "currency": {"gold": 507, "silver": 2, "copper": 4, "platinum": 0},
            "languages": [{"name": "Общий"}, {"name": "Гномий"}],
            "knownSpells": {},
            "preparedSpells": {},
            "resolvedFeatures": [{
                "id": "fighter-second-wind",
                "name": "Второе дыхание",
                "level": 1,
                "source": "Воин",
                "description": "Восстанови HP.",
                "resource": {"name": "Второе дыхание"},
            }],
            "portraitUrl": "",
            "biography": "",
            "notes": "",
            "creatures": [],
            "weaponMasteries": ["Боевой молот"],
            "hasShield": True,
        },
        "levelHistory": [{"level": 1}, {"level": 7}],
    }


class Dice20AttachmentTests(unittest.TestCase):
    def test_attachment_detection_accepts_json_and_keeps_pdf_path(self):
        message = {
            "attachments": [
                {"type": "photo", "photo": {"url": "https://example.invalid/photo"}},
                {"type": "doc", "doc": {
                    "ext": "JSON", "title": "Магнус.json",
                    "url": "https://vk.example/magnus.json",
                }},
            ]
        }
        self.assertEqual(find_dice20_attachment(message), "https://vk.example/magnus.json")
        self.assertIsNone(find_pdf_attachment(message))

        pdf_message = {
            "attachments": [
                {"type": "doc", "doc": {
                    "ext": "pdf", "title": "Лист персонажа.pdf",
                    "url": "https://vk.example/sheet.pdf",
                }}
            ]
        }
        self.assertIsNone(find_dice20_attachment(pdf_message))
        self.assertEqual(find_pdf_attachment(pdf_message), "https://vk.example/sheet.pdf")

    def test_dice20_attachment_requires_document_filename_or_extension(self):
        message = {
            "attachments": [
                {"type": "doc", "doc": {"title": "file.txt", "ext": "txt", "url": "https://x/file.txt"}},
                {"type": "doc", "doc": {"title": "download", "ext": "", "url": "https://x/file.json"}},
            ]
        }
        self.assertIsNone(find_dice20_attachment(message))

    def test_build_character_maps_dice20_values_to_vk_storage_contract(self):
        payload = minimal_dice20_export()
        character = build_dice20_character(payload)

        self.assertEqual(character["name"], "Магнус")
        self.assertEqual(character["class"], "Воин")
        self.assertEqual(character["subclass"], "Мастер боя")
        self.assertEqual(character["level"], "7")
        self.assertEqual(character["hp"], "81")
        self.assertEqual(character["max_hp"], "81")
        self.assertEqual(character["armor_class"], "19")
        self.assertEqual(character["strength"], "20")
        self.assertEqual(character["skills"]["атлетика"] if "атлетика" in character["skills"] else character["skills"]["Атлетика"], "+8")
        self.assertEqual(character["skills"]["Восприятие"], "+3")
        self.assertEqual(character["saving_throws"], {
            "СИЛ": "+8", "ЛОВ": "+1", "ТЕЛ": "+6",
            "ИНТ": "+0", "МДР": "+0", "ХАР": "-1",
        })
        for ability, expected in {
            "strength": 8, "dexterity": 1, "constitution": 6,
            "intelligence": 0, "wisdom": 0, "charisma": -1,
        }.items():
            self.assertEqual(characters.get_saving_throw_bonus(character, ability), expected)
        self.assertEqual(character["attacks"][0]["attack_bonus"], 8)
        self.assertEqual(character["game_state"]["gold"], 507)
        self.assertEqual(character["game_state"]["current_hp"], 81)
        self.assertEqual(character["dice20_export"], payload)
        self.assertTrue(character["pdf_hash"].startswith("dice20:"))
        self.assertEqual(character["dice20_sheet"]["inventory"][0]["name"], "Медный ключ")

    def test_build_character_writes_only_canonical_temporary_hp_key(self):
        payload = minimal_dice20_export()
        payload["character"]["runtimeState"]["tempHP"] = 4
        character = build_dice20_character(payload)

        self.assertNotIn("temp_hp", character)
        self.assertEqual(character["temporary_hp"], 4)
        self.assertNotIn("temp_hp", character["game_state"])
        self.assertEqual(character["game_state"]["temporary_hp"], 4)

    def test_preview_includes_core_stats_and_explicit_confirmation(self):
        preview = dice20_preview(build_dice20_character(minimal_dice20_export()))
        self.assertIn("Магнус", preview)
        self.assertIn("HP: 81/81", preview)
        self.assertIn("КД: 19", preview)
        self.assertIn("СИЛ 20", preview)
        self.assertIn("Медный ключ", preview) if "Медный ключ" in preview else self.assertIn("Предметов в инвентаре: 1", preview)
        self.assertIn("/персонаж подтвердить", preview)
        self.assertIn("/персонаж отмена", preview)

    def test_vk_json_import_downloads_validates_and_stages_only_pending_character(self):
        payload = minimal_dice20_export()
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        response = MagicMock()
        response.iter_content.return_value = [raw[:32], raw[32:]]
        response.raise_for_status.return_value = None

        with (
            patch("main.requests.get", return_value=response) as get,
            patch("main.characters.save_pending") as save_pending,
            patch("main.send_message") as send,
        ):
            import_dice20_from_url("https://vk.example/magnus.json", 123, 456)

        get.assert_called_once_with("https://vk.example/magnus.json", timeout=60, stream=True)
        response.close.assert_called_once()
        save_pending.assert_called_once()
        self.assertEqual(save_pending.call_args.args[0], 123)
        staged = save_pending.call_args.args[1]
        self.assertEqual(staged["name"], "Магнус")
        self.assertEqual(staged["game_state"]["current_hp"], 81)
        self.assertEqual(staged["dice20_export"], payload)
        self.assertIn("Предварительный импорт персонажа Dice20", send.call_args.args[1])
        self.assertIn("/персонаж подтвердить", send.call_args.args[1])

    def test_invalid_json_is_rejected_without_staging(self):
        response = MagicMock()
        response.iter_content.return_value = [b'{"version": 99, "character": {}}']
        response.raise_for_status.return_value = None

        with (
            patch("main.requests.get", return_value=response),
            patch("main.characters.save_pending") as save_pending,
            patch("main.send_message") as send,
        ):
            import_dice20_from_url("https://vk.example/not-dice20.json", 123, 456)

        save_pending.assert_not_called()
        self.assertIn("Не удалось обработать Dice20 JSON", send.call_args.args[1])
        response.close.assert_called_once()

    def test_empty_url_does_not_make_network_request(self):
        with (
            patch("main.requests.get") as get,
            patch("main.send_message") as send,
        ):
            import_dice20_from_url(None, 123, 456)
        get.assert_not_called()
        self.assertIn("Не удалось получить ссылку", send.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
