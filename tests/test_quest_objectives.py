"""Цели заданий: вывод из русского текста, сопоставление и учёт прогресса."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import characters
from app.campaign_memory import create_quest, get_quest
from app.quest_progress import (
    derive_objectives,
    ensure_objectives_for_quest,
    format_objectives,
    format_progress_notes,
    list_objectives,
    objectives_complete,
    record_progress,
    target_matches,
)

CAMPAIGN = "campaign-quests"


class DeriveObjectivesTests(unittest.TestCase):
    def test_count_and_target_from_a_kill_quest(self):
        self.assertEqual(
            derive_objectives("Убей 5 волков в лесу"),
            [("defeat", "волков", 5)],
        )

    def test_word_number_is_understood(self):
        self.assertEqual(
            derive_objectives("Убить трёх гоблинов"),
            [("defeat", "гоблинов", 3)],
        )

    def test_two_clauses_give_two_objectives(self):
        self.assertEqual(
            derive_objectives("Убить трёх гоблинов и принести их знамя"),
            [("defeat", "гоблинов", 3), ("collect", "знамя", 1)],
        )

    def test_talk_beats_the_generic_find_rule(self):
        self.assertEqual(
            derive_objectives("Поговори с привратником Лудвигом"),
            [("talk", "привратником лудвигом", 1)],
        )

    def test_travel_quest_is_an_arrival(self):
        self.assertEqual(
            derive_objectives("Доберись до старого замка"),
            [("arrive", "старого замка", 1)],
        )

    def test_vague_quest_yields_no_objectives(self):
        # Без измеримой цели задание сохраняет прежний ручной порядок.
        self.assertEqual(derive_objectives("Помоги жителям деревни"), [])
        self.assertEqual(derive_objectives(""), [])

    def test_no_more_than_three_objectives(self):
        text = (
            "Убей волков, принеси знамя, доберись до замка, "
            "поговори с мэром, найди амулет"
        )
        self.assertLessEqual(len(derive_objectives(text)), 3)


class TargetMatchingTests(unittest.TestCase):
    def test_russian_cases_match_the_same_root(self):
        self.assertTrue(target_matches("волков", "Серый волк"))
        self.assertTrue(target_matches("амулет", "Амулет Эдды"))
        self.assertTrue(target_matches("гоблинов", "Гоблин-лучник"))
        self.assertTrue(target_matches("привратником лудвигом", "Лудвиг"))

    def test_fleeting_vowel_in_the_root_still_matches(self):
        self.assertTrue(target_matches("старого замка", "Старый замок"))

    def test_similar_but_different_words_do_not_match(self):
        self.assertFalse(target_matches("волков", "Волшебник"))
        self.assertFalse(target_matches("старого замка", "Замарашка"))
        self.assertFalse(target_matches("бандитами", "Банкир"))
        self.assertFalse(target_matches("амулет", "Амбар"))

    def test_short_fragment_does_not_match_a_longer_word(self):
        self.assertFalse(target_matches("вол", "Волков"))

    def test_empty_values_never_match(self):
        self.assertFalse(target_matches("", "Волк"))
        self.assertFalse(target_matches("волк", ""))


class QuestProgressTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = str(Path(self._tmp.name) / "campaign.db")
        patcher = patch.object(characters, "DB_PATH", self.db)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _quest(self, title: str, **kwargs) -> dict:
        quest_id = create_quest(
            CAMPAIGN, title=title, objective=title, db_path=self.db, **kwargs
        )
        quest = get_quest(quest_id, db_path=self.db)
        ensure_objectives_for_quest(quest, db_path=self.db)
        return quest

    def test_objectives_are_derived_once(self):
        quest = self._quest("Убей 3 волков")
        first = ensure_objectives_for_quest(quest, db_path=self.db)
        second = ensure_objectives_for_quest(quest, db_path=self.db)
        self.assertEqual(len(first), 1)
        self.assertEqual([item["id"] for item in first], [item["id"] for item in second])

    def test_defeating_enemies_advances_the_counter(self):
        quest = self._quest("Убей 3 волков")
        for name in ("Серый волк", "Волк-вожак"):
            record_progress(CAMPAIGN, "defeat", name, db_path=self.db)
        objectives = list_objectives(quest["id"], db_path=self.db)
        self.assertEqual(objectives[0]["progress"], 2)
        self.assertFalse(objectives[0]["done"])
        self.assertIs(objectives_complete(quest["id"], db_path=self.db), False)

        updates = record_progress(CAMPAIGN, "defeat", "Волк", db_path=self.db)
        self.assertTrue(updates[0]["done"])
        self.assertTrue(updates[0]["quest_complete"])
        self.assertIs(objectives_complete(quest["id"], db_path=self.db), True)

    def test_unrelated_event_does_not_advance_anything(self):
        quest = self._quest("Убей 3 волков")
        self.assertEqual(record_progress(CAMPAIGN, "defeat", "Гоблин", db_path=self.db), [])
        self.assertEqual(
            list_objectives(quest["id"], db_path=self.db)[0]["progress"], 0
        )

    def test_progress_never_exceeds_the_requirement(self):
        quest = self._quest("Убей 2 волков")
        for _ in range(5):
            record_progress(CAMPAIGN, "defeat", "Волк", db_path=self.db)
        objective = list_objectives(quest["id"], db_path=self.db)[0]
        self.assertEqual(objective["progress"], 2)
        self.assertEqual(objective["required"], 2)

    def test_wrong_kind_does_not_advance(self):
        quest = self._quest("Доберись до старого замка")
        record_progress(CAMPAIGN, "defeat", "Старый замок", db_path=self.db)
        self.assertEqual(
            list_objectives(quest["id"], db_path=self.db)[0]["progress"], 0
        )
        record_progress(CAMPAIGN, "arrive", "Старый замок", db_path=self.db)
        self.assertTrue(list_objectives(quest["id"], db_path=self.db)[0]["done"])

    def test_completed_quest_is_not_advanced(self):
        from app.campaign_memory import set_quest_status

        quest = self._quest("Убей 2 волков")
        set_quest_status(quest["id"], "completed", db_path=self.db)
        self.assertEqual(record_progress(CAMPAIGN, "defeat", "Волк", db_path=self.db), [])

    def test_quest_without_objectives_reports_none(self):
        quest = self._quest("Помоги жителям деревни")
        self.assertIsNone(objectives_complete(quest["id"], db_path=self.db))

    def test_unknown_kind_is_rejected(self):
        with self.assertRaises(ValueError):
            record_progress(CAMPAIGN, "steal", "что-нибудь", db_path=self.db)

    def test_progress_notes_mention_the_counter_and_completion(self):
        quest = self._quest("Убей 2 волков")
        record_progress(CAMPAIGN, "defeat", "Волк", db_path=self.db)
        updates = record_progress(CAMPAIGN, "defeat", "Волк", db_path=self.db)
        note = format_progress_notes(updates)
        self.assertIn("2/2", note)
        self.assertIn(quest["title"], note)
        self.assertIn("/квест выполнить", note)
        self.assertEqual(format_progress_notes([]), "")

    def test_objective_lines_show_marks(self):
        quest = self._quest("Убей 2 волков")
        lines = format_objectives(list_objectives(quest["id"], db_path=self.db))
        self.assertIn("⬜", lines[0])
        record_progress(CAMPAIGN, "defeat", "Волк", db_path=self.db)
        record_progress(CAMPAIGN, "defeat", "Волк", db_path=self.db)
        lines = format_objectives(list_objectives(quest["id"], db_path=self.db))
        self.assertIn("✅", lines[0])


if __name__ == "__main__":
    unittest.main()
