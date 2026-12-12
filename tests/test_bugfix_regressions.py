"""Регрессии на исправленные ошибки (2026-12-10, второй проход).

1. Дублирующийся ключ ``hit_dice_used`` в собираемом листе Dice20 делал
   мёртвой нормализацию: сырые данные экспорта попадали в карточку.
2. ``SPELL_CATALOG`` содержал три повторных ключа — ранние определения
   были недостижимы, правка такого определения ничего не меняла.
3. Ожидание хода без таймаута вешало однопоточный цикл Long Poll навсегда.
4. Создание кампании поверх существующей не требовало прав, хотя
   `/кампания выбрать` их требует, — любой игрок мог обнулить стол.
5. Подсказка о готовом задании печатала буквальное «ID».
"""

from __future__ import annotations

import concurrent.futures
import copy
import unittest
from unittest.mock import patch

import main
from admin_server import normalize_dice20_export
from app.quest_progress import format_progress_notes
from app.realm_service import (
    DEFAULT_TURN_TIMEOUT_SECONDS,
    RealmVKService,
    _turn_timeout_seconds,
)
from engine.spells import SPELL_CATALOG
from tests.test_dice20_import import dice20_payload


class Dice20HitDiceNormalizationTests(unittest.TestCase):
    def test_dirty_runtime_values_are_normalized(self):
        payload = copy.deepcopy(dice20_payload())
        payload["character"]["runtimeState"]["hitDiceUsedPerClass"] = {
            "fighter": "-3", 7: None,
        }
        sheet = normalize_dice20_export(payload)
        self.assertEqual(sheet["hit_dice_used"], {"fighter": 0, "7": 0})

    def test_clean_values_are_preserved(self):
        sheet = normalize_dice20_export(copy.deepcopy(dice20_payload()))
        self.assertEqual(sheet["hit_dice_used"], {"fighter": 0})

    def test_spent_hit_dice_survive_the_import(self):
        payload = copy.deepcopy(dice20_payload())
        payload["character"]["runtimeState"]["hitDiceUsedPerClass"] = {"fighter": 2}
        sheet = normalize_dice20_export(payload)
        self.assertEqual(sheet["hit_dice_used"], {"fighter": 2})

    def test_keys_are_always_strings(self):
        payload = copy.deepcopy(dice20_payload())
        payload["character"]["runtimeState"]["hitDiceUsedPerClass"] = {1: 1}
        sheet = normalize_dice20_export(payload)
        self.assertEqual(list(sheet["hit_dice_used"]), ["1"])


class SpellCatalogTests(unittest.TestCase):
    def test_catalog_keys_match_the_spell_names(self):
        for key, spell in SPELL_CATALOG.items():
            self.assertEqual(key, spell.name)

    def test_cantrips_kept_their_upcast_dice(self):
        # Ранние дубликаты не имели higher_level_dice; после удаления
        # мёртвых определений масштабирование заговоров должно остаться.
        for name in ("Sacred Flame", "Ray of Frost"):
            self.assertEqual(SPELL_CATALOG[name].level, 0)
            self.assertTrue(SPELL_CATALOG[name].higher_level_dice)

    def test_bless_kept_its_material_component_and_condition(self):
        bless = SPELL_CATALOG["Bless"]
        self.assertTrue(bless.material_component)
        self.assertEqual(bless.condition_applied, "Blessed")
        self.assertTrue(bless.concentration)


class SpellAliasTests(unittest.TestCase):
    def test_duplicated_aliases_still_resolve(self):
        from app.vk_combat import _canonical_spell_name

        self.assertEqual(_canonical_spell_name("огненный шар"), "Fireball")
        self.assertEqual(_canonical_spell_name("молния"), "Lightning Bolt")
        self.assertEqual(_canonical_spell_name("цепная молния"), "Chain Lightning")

    def test_every_alias_points_at_a_known_spell(self):
        from app.vk_combat import _SPELL_NAME_ALIASES

        for alias, canonical in _SPELL_NAME_ALIASES.items():
            self.assertIn(canonical, SPELL_CATALOG, f"алиас {alias}")


class TurnTimeoutTests(unittest.TestCase):
    def test_default_and_overrides(self):
        with patch.dict("os.environ", {}, clear=False):
            import os

            os.environ.pop("REALM_VK_TURN_TIMEOUT_SECONDS", None)
            self.assertEqual(_turn_timeout_seconds(), DEFAULT_TURN_TIMEOUT_SECONDS)
        with patch.dict("os.environ", {"REALM_VK_TURN_TIMEOUT_SECONDS": "120"}):
            self.assertEqual(_turn_timeout_seconds(), 120.0)
        for bad in ("мусор", "0", "-5", ""):
            with patch.dict("os.environ", {"REALM_VK_TURN_TIMEOUT_SECONDS": bad}):
                self.assertEqual(_turn_timeout_seconds(), DEFAULT_TURN_TIMEOUT_SECONDS)

    def _service(self) -> RealmVKService:
        service = RealmVKService.__new__(RealmVKService)
        service._location_changes = {}
        return service

    def test_a_stuck_turn_is_cancelled_instead_of_waiting_forever(self):
        from ai.client import OllamaUnavailableError

        service = self._service()
        future = concurrent.futures.Future()
        with patch.object(service, "invalidate_peer_session") as invalidate, \
                patch.dict("os.environ", {"REALM_VK_TURN_TIMEOUT_SECONDS": "60"}), \
                patch.object(
                    future, "result", side_effect=concurrent.futures.TimeoutError
                ), \
                patch.object(future, "cancel") as cancel:
            with self.assertRaises(OllamaUnavailableError):
                service._await_turn(future, 2000000001)
        cancel.assert_called_once()
        # Частично применённые изменения в памяти не должны остаться.
        invalidate.assert_called_once_with(2000000001)

    def test_a_finished_turn_is_returned_unchanged(self):
        service = self._service()
        future = concurrent.futures.Future()
        future.set_result("ответ мастера")
        self.assertEqual(service._await_turn(future, 2000000001), "ответ мастера")

    def test_the_wait_is_bounded(self):
        service = self._service()
        future = concurrent.futures.Future()
        future.set_result("ok")
        with patch.object(future, "result", wraps=future.result) as result:
            service._await_turn(future, 1)
        self.assertIsNotNone(result.call_args.kwargs.get("timeout"))


class NewCampaignAuthorizationTests(unittest.TestCase):
    GROUP_PEER = 2000000001
    DIRECT_PEER = 12345

    def setUp(self):
        main._pending_new_campaigns.clear()
        self.addCleanup(main._pending_new_campaigns.clear)

    def test_first_campaign_is_open_to_any_player(self):
        with patch.object(main, "_campaign_bound_for_peer", return_value=False), \
                patch.object(main, "is_vk_conversation_admin") as is_admin:
            self.assertTrue(main._may_replace_campaign(self.GROUP_PEER, 100))
        is_admin.assert_not_called()

    def test_replacing_a_campaign_needs_conversation_admin(self):
        with patch.object(main, "_campaign_bound_for_peer", return_value=True), \
                patch.object(main, "is_vk_conversation_admin", return_value=False):
            self.assertFalse(main._may_replace_campaign(self.GROUP_PEER, 100))
        with patch.object(main, "_campaign_bound_for_peer", return_value=True), \
                patch.object(main, "is_vk_conversation_admin", return_value=True):
            self.assertTrue(main._may_replace_campaign(self.GROUP_PEER, 100))

    def test_direct_messages_stay_open(self):
        # В личке игрок один — защищать не от кого.
        with patch.object(main, "_campaign_bound_for_peer", return_value=True), \
                patch.object(main, "is_vk_conversation_admin") as is_admin:
            self.assertTrue(main._may_replace_campaign(self.DIRECT_PEER, 100))
        is_admin.assert_not_called()

    def test_non_admin_request_is_refused_without_arming_a_confirmation(self):
        with patch.object(main, "_campaign_bound_for_peer", return_value=True), \
                patch.object(main, "is_vk_conversation_admin", return_value=False), \
                patch.object(main, "_start_new_campaign_from_prompt") as start:
            answer = main._request_new_campaign(
                self.GROUP_PEER, 100, "начинаем новую кампанию"
            )
        self.assertIn("администратор", answer)
        start.assert_not_called()
        self.assertEqual(main._pending_new_campaigns, {})

    def test_admin_request_keeps_the_two_step_confirmation(self):
        with patch.object(main, "_campaign_bound_for_peer", return_value=True), \
                patch.object(main, "is_vk_conversation_admin", return_value=True), \
                patch.object(
                    main, "_start_new_campaign_from_prompt", return_value="Новая сцена"
                ) as start:
            first = main._request_new_campaign(
                self.GROUP_PEER, 100, "начинаем новую кампанию"
            )
            self.assertIn("Создать новую кампанию", first)
            start.assert_not_called()
            second = main._request_new_campaign(
                self.GROUP_PEER, 100, "начинаем новую кампанию"
            )
        self.assertEqual(second, "Новая сцена")
        start.assert_called_once()

    def test_rights_are_rechecked_at_confirmation(self):
        """Права проверяются и на подтверждении, а не только при запросе."""
        main._pending_new_campaigns[(self.GROUP_PEER, 100)] = {
            "prompt": "начинаем новую кампанию",
            "created_at": __import__("time").monotonic(),
        }
        with patch.object(main, "_campaign_bound_for_peer", return_value=True), \
                patch.object(main, "is_vk_conversation_admin", return_value=False), \
                patch.object(main, "_start_new_campaign_from_prompt") as start:
            answer = main._request_new_campaign(
                self.GROUP_PEER, 100, "начинаем новую кампанию"
            )
        self.assertIn("администратор", answer)
        start.assert_not_called()

    def test_campaign_command_confirmation_also_checks_rights(self):
        main._pending_new_campaigns[(self.GROUP_PEER, 100)] = {
            "prompt": "начинаем новую кампанию",
            "created_at": __import__("time").monotonic(),
        }
        sent: list[str] = []
        with patch.object(main, "send_message", lambda _p, text, **_k: sent.append(text)), \
                patch.object(main, "_campaign_bound_for_peer", return_value=True), \
                patch.object(main, "is_vk_conversation_admin", return_value=False), \
                patch.object(main, "_start_new_campaign_from_prompt") as start:
            main.handle_campaign_command(
                100, self.GROUP_PEER, "/кампания новая подтвердить"
            )
        start.assert_not_called()
        self.assertTrue(any("администратор" in text for text in sent))


class SpellSlotArgumentTests(unittest.TestCase):
    """`/бой заклинание ...|...|xx` печатал игроку английскую ошибку int()."""

    def _run(self, command: str) -> list[str]:
        sent: list[str] = []
        with patch.object(main, "send_message", lambda _p, text, **_k: sent.append(str(text))), \
                patch.object(main.vk_combat, "cast_combat_spell") as cast:
            main.handle_battle_command(100, 1000, command)
            self.cast = cast
        return sent

    def test_non_numeric_slot_level_gets_a_russian_hint(self):
        sent = self._run("/бой заклинание Волшебная стрела|Гоблин|xx")
        self.assertEqual(len(sent), 1)
        self.assertNotIn("invalid literal", sent[0])
        self.assertIn("от 1 до 9", sent[0])
        self.cast.assert_not_called()

    def test_out_of_range_slot_level_is_rejected(self):
        for bad in ("0", "10", "-2"):
            sent = self._run(f"/бой заклинание Волшебная стрела|Гоблин|{bad}")
            self.assertIn("от 1 до 9", sent[0], bad)
            self.cast.assert_not_called()

    def test_valid_slot_level_reaches_the_adapter(self):
        self._run("/бой заклинание Волшебная стрела|Гоблин|3")
        self.assertEqual(self.cast.call_args.args[4], 3)

    def test_missing_slot_level_stays_none(self):
        self._run("/бой заклинание Огненный снаряд|Гоблин")
        self.assertIsNone(self.cast.call_args.args[4])


class QuestJournalTests(unittest.TestCase):
    """Выполненное задание должно попадать в журнал кампании.

    Вызов ``add_journal_entry`` в ``_complete_quest_with_reward`` не был
    импортирован: NameError глушил ``except Exception: pass``, и ни одна
    запись о выполнении не сохранялась.
    """

    def setUp(self):
        import tempfile
        from pathlib import Path

        from app import characters

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = str(Path(self._tmp.name) / "campaign.db")
        patcher = patch.object(characters, "DB_PATH", self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        characters.init_characters()
        from app.campaign_memory import bind_peer_to_campaign

        bind_peer_to_campaign(5001, "campaign-journal", self.db)

    def _quest(self, **kwargs) -> dict:
        from app.campaign_memory import create_quest, get_quest

        quest_id = create_quest(
            "campaign-journal", title="Помоги жителям деревни",
            giver_name="Староста", objective="Помоги жителям деревни",
            db_path=self.db, **kwargs,
        )
        return get_quest(quest_id, db_path=self.db)

    def _journal(self) -> list[str]:
        from app.campaign_memory import list_journal_entries

        return [
            entry["fact"]
            for entry in list_journal_entries(5001, category="квест", db_path=self.db)
        ]

    def test_completion_is_journalled(self):
        quest = self._quest()
        with patch.object(main, "send_message"), \
                patch.object(main.characters, "get_active_character", return_value=None):
            main._complete_quest_with_reward(100, 5001, quest)
        self.assertIn("Квест выполнен: Помоги жителям деревни", self._journal())

    def test_completion_with_reward_is_journalled(self):
        quest = self._quest(reward_xp=50)
        with patch.object(main, "send_message"), \
                patch.object(main.characters, "get_active_character", return_value=None):
            main._complete_quest_with_reward(100, 5001, quest)
        self.assertEqual(len(self._journal()), 1)


class QuestNoteTests(unittest.TestCase):
    def test_finished_quest_note_names_the_real_id(self):
        note = format_progress_notes([{
            "quest_id": 42,
            "quest_title": "Убей волков",
            "kind": "defeat",
            "target": "волков",
            "progress": 2,
            "required": 2,
            "done": True,
            "quest_complete": True,
        }])
        self.assertIn("/квест выполнить 42", note)
        self.assertNotIn("выполнить ID", note)

    def test_unfinished_quest_note_has_no_report_hint(self):
        note = format_progress_notes([{
            "quest_id": 42,
            "quest_title": "Убей волков",
            "kind": "defeat",
            "target": "волков",
            "progress": 1,
            "required": 2,
            "done": False,
            "quest_complete": False,
        }])
        self.assertIn("1/2", note)
        self.assertNotIn("/квест выполнить", note)


if __name__ == "__main__":
    unittest.main()
