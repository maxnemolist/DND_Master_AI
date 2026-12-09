"""Guards added from the 2026-12-09 session analysis (P0).

Two player-visible defects from the live chat are locked here:

* internal mechanic directives (English/French ``summary``/``outcome_facts``)
  leaking into the narration, and doubled check prompts;
* the pickup matcher dead-ending compound sentences («беру X и веду…») and
  letting fixed scenery («сторожевая будка», «круг певчих мест») be pocketed.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from app.realm_service import (
    _clean_narrator_text,
    _find_visible_item,
    _handle_vk_scene_pickup,
    _is_direct_pickup,
    _is_portable_item,
    _strip_internal_leaks,
)


class InternalLeakStripTests(unittest.TestCase):
    def test_english_talk_directives_are_stripped(self):
        leaked = (
            "Мгновение тянется перед продолжением. "
            "Мефисто speaks with Лудвиг. "
            "Лудвиг responds to the player. "
            "Reveals: приведи того, кто зажигает окно, живым."
        )
        cleaned = _strip_internal_leaks(leaked)
        self.assertIn("Мгновение тянется", cleaned)
        self.assertNotIn("speaks with", cleaned)
        self.assertNotIn("responds to the player", cleaned)
        self.assertNotIn("Reveals:", cleaned)

    def test_improvise_and_french_flee_are_stripped(self):
        leaked = (
            "Мастер собирается с мыслями. "
            "Ева attempts an improvised action: писать и петь. "
            "Гном réussit à fuir (DEX 16 vs DC 12) et s'échappe du combat."
        )
        cleaned = _strip_internal_leaks(leaked)
        self.assertIn("Мастер собирается с мыслями", cleaned)
        self.assertNotIn("attempts an improvised action", cleaned)
        self.assertNotIn("réussit à fuir", cleaned)
        self.assertNotIn("s'échappe du combat", cleaned)

    def test_raw_enum_check_dump_is_stripped(self):
        leaked = (
            "Кто-то выходит в коридор. "
            "Гном tente Скрытность (22 против КС 12): — Stealth (DEX) 5 vs DC 12 → failure"
        )
        cleaned = _strip_internal_leaks(leaked)
        self.assertIn("Кто-то выходит в коридор", cleaned)
        self.assertNotIn("tente", cleaned)
        self.assertNotIn("failure", cleaned)

    def test_russian_narration_is_preserved(self):
        text = "Мефисто затаивается в тенях у двери. За стеной слышен скрип."
        self.assertEqual(_strip_internal_leaks(text), text)

    def test_doubled_check_prompt_is_collapsed(self):
        text = (
            "🎲 Проверка: Ловкость рук (бонус +4, КС 12). "
            "Брось физический d20 и отправь результат. "
            "🎲 Проверка: Ловкость рук (бонус +4, КС 12)."
        )
        cleaned = _clean_narrator_text(text)
        self.assertEqual(cleaned.count("Ловкость рук"), 1)

    def test_clean_narrator_text_keeps_meta_leak_strip(self):
        cleaned = _clean_narrator_text(
            "Ветер воет над крышами.\n"
            "Сейчас пока жди ответа, Гномыч.\n"
            "Дверь скрипит в темноте."
        )
        self.assertIn("Ветер воет", cleaned)
        self.assertIn("Дверь скрипит", cleaned)
        self.assertNotIn("жди ответа", cleaned)
        self.assertIn("\n", cleaned)  # paragraph structure preserved


class PortableItemTests(unittest.TestCase):
    def test_fixtures_are_not_portable(self):
        for name in (
            "обгоревшие ворота замка",
            "сторожевая будка Лудвига у ворот",
            "сторожевой колокол у ворот",
            "колодец во дворе",
            "винтовая лестница башни",
            "круг певчих мест у окна",
        ):
            self.assertFalse(_is_portable_item(name), name)

    def test_real_items_are_portable(self):
        for name in ("Ржавый шестигранный ключ", "Кусок искореженного кабеля", "Зелье лечения"):
            self.assertTrue(_is_portable_item(name), name)

    def test_fixture_is_not_resolved_as_a_pickup_target(self):
        location = SimpleNamespace(items_available=["сторожевая будка Лудвига у ворот"])
        self.assertIsNone(_find_visible_item(location, "я беру будку"))


class PickupIntentTests(unittest.TestCase):
    def _session(self, items):
        return SimpleNamespace(current_location=SimpleNamespace(items_available=list(items)))

    def test_compound_sentence_does_not_dead_end(self):
        session = self._session(["обгоревшие ворота замка"])
        result = _handle_vk_scene_pickup(
            session,
            user_id=100,
            active_character={"id": 7, "name": "Покусац"},
            player_message="я беру лудвига на руки и бросаю его в канаву",
            db_factory=lambda: None,
        )
        self.assertIsNone(result)

    def test_taking_a_person_to_lead_them_is_not_pickup(self):
        session = self._session(["дверь башни"])
        result = _handle_vk_scene_pickup(
            session,
            user_id=100,
            active_character={"id": 7, "name": "Мефисто"},
            player_message="я беру человека который зажигает окно ночью и веду его к Лудвигу",
            db_factory=lambda: None,
        )
        self.assertIsNone(result)

    def test_removing_glasses_mid_action_is_not_pickup(self):
        session = self._session(["круг певчих мест у окна"])
        result = _handle_vk_scene_pickup(
            session,
            user_id=100,
            active_character={"id": 7, "name": "Ева"},
            player_message="я допиваю виски, снимаю очки, жестом показываю Лудвигу и ухожу к Эдде",
            db_factory=lambda: None,
        )
        self.assertIsNone(result)

    def test_climbing_is_not_pickup(self):
        self.assertFalse(
            _is_direct_pickup("Поднимаюсь к руинам у вершины"),
        )
        self.assertIsNone(
            _handle_vk_scene_pickup(
                self._session([]),
                user_id=100,
                active_character={"id": 7, "name": "Магнус"},
                player_message="Поднимаюсь по починенной лестнице и захожу в верхнюю галерею",
                db_factory=lambda: None,
            )
        )

    def test_direct_pickup_still_hints_when_ambiguous(self):
        session = self._session(["Ржавый ключ", "Медный ключ"])
        result = _handle_vk_scene_pickup(
            session,
            user_id=100,
            active_character={"id": 7, "name": "Магнус"},
            player_message="беру ключ",
            db_factory=lambda: None,
        )
        self.assertIn("Уточни, что именно", result)

    def test_direct_pickup_never_offers_fixtures(self):
        session = self._session(["обгоревшие ворота замка", "сторожевой колокол у ворот"])
        result = _handle_vk_scene_pickup(
            session,
            user_id=100,
            active_character={"id": 7, "name": "Магнус"},
            player_message="беру масло",
            db_factory=lambda: None,
        )
        self.assertIn("нет доступных для подбора предметов", result)


if __name__ == "__main__":
    unittest.main()
