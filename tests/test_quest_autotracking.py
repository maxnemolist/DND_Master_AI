"""Автоучёт заданий по фактам игры и выдача награды только за дело.

Задания закрывают сами события мира: конец боя, приход в локацию, подъём
предмета, покупка у торговца, разговор с NPC. Игрок не объявляет
выполнение — он о нём отчитывается, и бот проверяет цели.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import main
from app import characters, economy, quest_progress, realm_service, vk_combat
from app.campaign_memory import bind_peer_to_campaign, create_quest, get_quest

PEER = 2000000055
CAMPAIGN = "campaign-autotrack"


class _TrackingCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = str(Path(self._tmp.name) / "campaign.db")
        for module in (characters, vk_combat, economy):
            patcher = patch.object(module, "DB_PATH", self.db)
            patcher.start()
            self.addCleanup(patcher.stop)
        characters.init_characters()
        bind_peer_to_campaign(PEER, CAMPAIGN, self.db)

    def _quest(self, title: str, **kwargs) -> dict:
        quest_id = create_quest(
            CAMPAIGN, title=title, objective=title, db_path=self.db, **kwargs
        )
        quest = get_quest(quest_id, db_path=self.db)
        quest_progress.ensure_objectives_for_quest(quest, db_path=self.db)
        return quest

    def _objectives(self, quest_id: int) -> list[dict]:
        return quest_progress.list_objectives(quest_id, db_path=self.db)


class CombatAutoTrackingTests(_TrackingCase):
    def test_fallen_enemies_close_the_defeat_objective(self):
        quest = self._quest("Убей 2 волков у мельницы")
        note = vk_combat._quest_progress_for_defeats(PEER, ["Серый волк", "Волк-вожак"])
        self.assertIn("2/2", note)
        self.assertTrue(self._objectives(quest["id"])[0]["done"])

    def test_innocent_kills_are_not_counted(self):
        # В финал боя попадают только настоящие противники, мирные жертвы
        # учитываются отдельно — цель задания они не закрывают.
        quest = self._quest("Убей 2 волков у мельницы")
        vk_combat._quest_progress_for_defeats(PEER, [])
        self.assertEqual(self._objectives(quest["id"])[0]["progress"], 0)

    def test_tracking_failure_never_breaks_the_fight(self):
        self._quest("Убей 2 волков")
        with patch.object(
            quest_progress, "record_progress", side_effect=RuntimeError("БД недоступна")
        ):
            self.assertEqual(vk_combat._quest_progress_for_defeats(PEER, ["Волк"]), "")


class ArrivalAndDialogueTrackingTests(_TrackingCase):
    def test_reaching_the_place_closes_the_arrive_objective(self):
        quest = self._quest("Доберись до старого замка")
        session = SimpleNamespace(
            current_location=SimpleNamespace(name="Старый замок"),
        )
        note = realm_service.RealmVKService._quest_notes_for_turn(
            PEER, "Травница", session,
        )
        self.assertIn("Старый замок".lower().split()[0][:4], note.lower())
        self.assertTrue(self._objectives(quest["id"])[0]["done"])

    def test_staying_in_place_tracks_nothing(self):
        quest = self._quest("Доберись до старого замка")
        session = SimpleNamespace(
            current_location=SimpleNamespace(name="Старый замок"),
        )
        note = realm_service.RealmVKService._quest_notes_for_turn(
            PEER, "Старый замок", session,
        )
        self.assertEqual(note, "")
        self.assertEqual(self._objectives(quest["id"])[0]["progress"], 0)

    def test_talking_to_the_named_npc_closes_the_talk_objective(self):
        quest = self._quest("Поговори с привратником Лудвигом")
        session = SimpleNamespace(current_location=SimpleNamespace(name="Воронец"))
        note = realm_service.RealmVKService._quest_notes_for_turn(
            PEER, "Воронец", session, SimpleNamespace(npc_name="Лудвиг"),
        )
        self.assertIn("Задания", note)
        self.assertTrue(self._objectives(quest["id"])[0]["done"])

    def test_talking_to_a_different_npc_tracks_nothing(self):
        quest = self._quest("Поговори с привратником Лудвигом")
        session = SimpleNamespace(current_location=SimpleNamespace(name="Воронец"))
        realm_service.RealmVKService._quest_notes_for_turn(
            PEER, "Воронец", session, SimpleNamespace(npc_name="Эдда"),
        )
        self.assertEqual(self._objectives(quest["id"])[0]["progress"], 0)


class ItemTrackingTests(_TrackingCase):
    def test_purchased_item_closes_the_collect_objective(self):
        quest = self._quest("Принеси лечебное зелье")
        note = economy._quest_note_for_item(PEER, "Лечебное зелье")
        self.assertIn("Задания", note)
        self.assertTrue(self._objectives(quest["id"])[0]["done"])

    def test_unrelated_purchase_tracks_nothing(self):
        quest = self._quest("Принеси лечебное зелье")
        economy._quest_note_for_item(PEER, "Верёвка")
        self.assertEqual(self._objectives(quest["id"])[0]["progress"], 0)

    def test_item_tracking_is_skipped_without_a_peer(self):
        self._quest("Принеси лечебное зелье")
        self.assertEqual(economy._quest_note_for_item(None, "Лечебное зелье"), "")

    def test_unbound_peer_tracks_nothing(self):
        self._quest("Принеси лечебное зелье")
        self.assertEqual(
            quest_progress.record_and_format(
                999999, "collect", "Лечебное зелье", db_path=self.db,
            ),
            "",
        )


class QuestCompletionGateTests(_TrackingCase):
    def _select_character(self) -> int:
        with sqlite3.connect(self.db) as db:
            cursor = db.execute(
                "INSERT INTO characters (vk_user_id, name, data, pdf_hash) "
                "VALUES (?, ?, ?, ?)",
                (100, "Магнус", json.dumps({"name": "Магнус"}), "hash-quest"),
            )
            return int(cursor.lastrowid)

    def _run(self, command: str) -> list[str]:
        sent: list[str] = []
        with patch.object(main, "send_message", lambda _p, text, **_k: sent.append(text)):
            main.handle_quest_command(100, PEER, command)
        return sent

    def test_incomplete_objectives_are_reported_before_the_reward(self):
        """Незакрытые цели не выдают награду молча, но и не запирают игрока.

        Вывод целей эвристический, поэтому вместо жёсткого запрета бот
        честно показывает свои записи и требует ручного подтверждения.
        """
        quest = self._quest("Убей 3 волков", reward_xp=100, reward_gold=10)
        sent = self._run(f"/квест выполнить {quest['id']}")
        self.assertIn("ещё не закрыто", sent[0])
        self.assertIn("победить", sent[0])
        self.assertIn("Подтвердите выполнение", sent[1])
        self.assertEqual(get_quest(quest["id"], db_path=self.db)["status"], "active")

    def test_closed_objectives_are_shown_when_the_quest_pays_out(self):
        quest = self._quest("Убей 1 волков", reward_xp=100)
        quest_progress.record_progress(CAMPAIGN, "defeat", "Волк", db_path=self.db)
        with patch.object(main.characters, "get_active_character", return_value=None):
            sent = self._run(f"/квест выполнить {quest['id']}")
        self.assertIn("Цели задания", sent[0])
        self.assertIn("✅", sent[0])
        self.assertEqual(get_quest(quest["id"], db_path=self.db)["status"], "completed")

    def test_completed_objectives_pay_out_without_a_second_command(self):
        quest = self._quest("Убей 1 волков", reward_xp=100)
        self._select_character()
        quest_progress.record_progress(CAMPAIGN, "defeat", "Волк", db_path=self.db)
        with patch.object(main.characters, "get_active_character", return_value=None):
            self._run(f"/квест выполнить {quest['id']}")
        self.assertEqual(get_quest(quest["id"], db_path=self.db)["status"], "completed")

    def test_quest_without_objectives_keeps_the_two_step_confirmation(self):
        quest = self._quest("Помоги жителям деревни", reward_xp=50)
        sent = self._run(f"/квест выполнить {quest['id']}")
        self.assertIn("Подтвердите выполнение", sent[0])
        self.assertEqual(get_quest(quest["id"], db_path=self.db)["status"], "active")

    def test_quest_list_shows_objective_progress(self):
        quest = self._quest("Убей 2 волков")
        quest_progress.record_progress(CAMPAIGN, "defeat", "Волк", db_path=self.db)
        sent = self._run("/квест")
        self.assertIn(quest["title"], sent[0])
        self.assertIn("1/2", sent[0])
        self.assertIn("⬜", sent[0])


if __name__ == "__main__":
    unittest.main()
