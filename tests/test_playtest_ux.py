"""Правки по итогам живой партии 11.12.2026.

Разбор транскрипта VK-беседы дал пять проблем пользовательского опыта:

1. «/ мастер я выкапываю сундук» (пробел после слэша) бот молча
   проигнорировал — игрок решил, что его не слышат, и повторил вручную.
2. Нажатие «🎲 Автобросок d20» без назначенной проверки отвечало
   «Начни действие заново», хотя никакого действия игрок не начинал.
3. Нарратор описал игрока сидящим в таверне, а примечание в том же
   сообщении сообщило, что он ещё в пути, — два противоречащих
   утверждения подряд.
4. Пять ходов физических усилий (копать, ломать, вскрывать сундук)
   прошли без единого броска: в детекторе проверок не было земляных
   и силовых работ.
5. «Мастер временно недоступен (ошибка модели попытка 1)» игроки
   прочитали как «ты сломал бота» и закончили игру.

Плюс шутка из той же партии: «склеп Рэйвенкрофтов» лёг в инвентарь.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import main
from app.checks import infer_skill_check


class CommandPrefixTests(unittest.TestCase):
    """«/ мастер …» — обычная опечатка с телефона, а не мусор."""

    def test_space_after_slash_is_repaired(self):
        self.assertEqual(
            main.normalize_command_prefix("/ мастер я выкапываю сундук"),
            "/мастер я выкапываю сундук",
        )

    def test_several_spaces_and_nbsp_are_repaired(self):
        self.assertEqual(
            main.normalize_command_prefix("/   бой статус"), "/бой статус"
        )
        self.assertEqual(
            main.normalize_command_prefix("/ персонаж"), "/персонаж"
        )

    def test_exclamation_prefix_is_repaired(self):
        self.assertEqual(main.normalize_command_prefix("! квест"), "!квест")

    def test_correct_commands_are_untouched(self):
        for text in ("/мастер иду в таверну", "!бой статус", "/персонаж"):
            self.assertEqual(main.normalize_command_prefix(text), text)

    def test_plain_text_is_untouched(self):
        for text in ("просто текст", "2 / 3 это дробь", "", "   "):
            self.assertEqual(main.normalize_command_prefix(text), text)

    def test_repaired_command_matches_the_master_route(self):
        repaired = main.normalize_command_prefix("/ мастер я выкапываю сундук")
        self.assertTrue(repaired.lower().startswith(("/мастер", "!мастер")))


class StaleDigitalRollButtonTests(unittest.TestCase):
    """Кнопка живёт на клавиатуре дольше проверки — объясняем, а не ругаем."""

    def _press(self, pending, active):
        sent: list[str] = []
        with (
            patch.object(main, "get_pending_check", return_value=pending),
            patch.object(main.characters, "get_active_character", return_value=active),
            patch.object(main, "send_message", lambda _p, text, **_k: sent.append(str(text))),
        ):
            main.handle_digital_roll_command(100, 200, "skill")
        return sent

    def test_no_pending_check_explains_when_the_button_works(self):
        sent = self._press(None, {"id": 7, "name": "Фенрир"})
        self.assertEqual(len(sent), 1)
        self.assertNotIn("Начни действие заново", sent[0])
        self.assertIn("бросать нечего", sent[0])
        self.assertIn("/мастер", sent[0])

    def test_no_selected_character_points_at_selection(self):
        sent = self._press(None, None)
        self.assertEqual(len(sent), 1)
        self.assertIn("/персонаж выбрать", sent[0])


class PhysicalEffortChecksTests(unittest.TestCase):
    """Копать и ломать — это Атлетика, мастер за столом просит бросок."""

    def test_digging_requires_athletics(self):
        for text in (
            "я выкапываю сундук",
            "я копаю землю лопатой",
            "я раскапываю могилу",
            "откапываю саркофаг",
            "подкапываю стену",
        ):
            check = infer_skill_check(text)
            self.assertIsNotNone(check, text)
            self.assertEqual(check.skill_key, "атлетика", text)

    def test_forcing_an_object_requires_athletics(self):
        for text in (
            "я ломаю сундук топором",
            "я вскрываю крышку сундука ломом",
            "отжимаю люк",
            "сдвигаю каменную плиту",
            "отрываю доски с окна",
        ):
            check = infer_skill_check(text)
            self.assertIsNotNone(check, text)
            self.assertEqual(check.skill_key, "атлетика", text)

    def test_breaking_without_a_heavy_object_needs_no_roll(self):
        # Иначе бот просил бы бросок на «ломаю печать» и «ломаю хлеб».
        for text in (
            "я ломаю печать на письме",
            "ломаю хлеб и делюсь с нищим",
            "я вскрываю письмо",
        ):
            self.assertIsNone(infer_skill_check(text), text)

    def test_lockpicking_still_belongs_to_sleight_of_hand(self):
        check = infer_skill_check("взламываю замок отмычкой")
        self.assertIsNotNone(check)
        self.assertEqual(check.skill_key, "ловкость рук")

    def test_negated_effort_requests_no_roll(self):
        for text in (
            "я не копаю эту яму",
            "я не буду ломать сундук",
            "не хочу выкапывать сундук",
        ):
            self.assertIsNone(infer_skill_check(text), text)

    def test_unrelated_actions_are_untouched(self):
        for text in (
            "я сижу в таверне и говорю с трактирщиком",
            "я поливаю сундук святой водой",
        ):
            self.assertIsNone(infer_skill_check(text), text)


class UnportableInventoryTests(unittest.TestCase):
    """«Я в инвентарь склеп Рэйвенкрофтов положил» — так нельзя."""

    PLACES = (
        "склеп Рэйвенкрофтов", "склеп", "таверна Медный Ковш", "старая башня",
        "городская площадь", "подвал трактира", "колодец", "мост через реку",
        "лес Теней", "могила старосты", "заброшенный рудник",
    )
    THINGS = (
        "ключ от склепа", "карта города", "зелье лечения", "гримуар",
        "серебряная монета", "макет башни", "план крепости", "верёвка",
        "факел", "амулет Рэйвенкрофтов", "топор", "бутылка рома",
        "святая вода", "вода из колодца", "земля с могилы", "письмо из замка",
        "отмычка", "горсть земли с кладбища",
    )

    def test_places_are_refused(self):
        for name in self.PLACES:
            self.assertIsNotNone(main._unportable_item_refusal(name), name)

    def test_real_items_are_allowed(self):
        for name in self.THINGS:
            self.assertIsNone(main._unportable_item_refusal(name), name)

    def test_refusal_explains_the_alternative(self):
        refusal = main._unportable_item_refusal("склеп Рэйвенкрофтов")
        self.assertIn("это место, а не предмет", refusal)
        self.assertIn("/персонаж предмет добавить", refusal)
        self.assertIn("/мастер", refusal)

    def test_empty_name_is_not_our_concern(self):
        # Пустое имя отсекает сам change_inventory своим сообщением.
        self.assertIsNone(main._unportable_item_refusal(""))
        self.assertIsNone(main._unportable_item_refusal("   "))

    def test_adding_a_place_does_not_touch_the_inventory(self):
        sent: list[str] = []
        with (
            patch.object(
                main.characters, "get_active_character",
                return_value={"id": 7, "name": "Фенрир"},
            ),
            patch.object(main.characters, "change_inventory") as change,
            patch.object(main, "send_message", lambda _p, text, **_k: sent.append(str(text))),
        ):
            main.handle_character_command(
                100, 200, "/персонаж предмет добавить склеп Рэйвенкрофтов"
            )
        change.assert_not_called()
        self.assertIn("не влезет", sent[0])

    def test_removing_a_place_is_allowed_to_clean_up(self):
        # Уже добавленное нужно уметь вычистить.
        with (
            patch.object(
                main.characters, "get_active_character",
                return_value={"id": 7, "name": "Фенрир"},
            ),
            patch.object(
                main.characters, "change_inventory", return_value=(True, "убрано"),
            ) as change,
            patch.object(main, "send_message"),
        ):
            main.handle_character_command(
                100, 200, "/персонаж предмет убрать склеп Рэйвенкрофтов"
            )
        change.assert_called_once()
        self.assertTrue(change.call_args.kwargs["remove"])

    def test_normal_item_still_reaches_the_inventory(self):
        with (
            patch.object(
                main.characters, "get_active_character",
                return_value={"id": 7, "name": "Фенрир"},
            ),
            patch.object(
                main.characters, "change_inventory", return_value=(True, "добавлено"),
            ) as change,
            patch.object(main, "send_message"),
        ):
            main.handle_character_command(
                100, 200, "/персонаж предмет добавить серебряная монета"
            )
        change.assert_called_once()
        self.assertEqual(change.call_args.args[2], "серебряная монета")


class MovementNoteTests(unittest.TestCase):
    """Примечание о незавершённом переходе — это поправка к рассказу."""

    def _note(self):
        from types import SimpleNamespace

        from app.realm_service import _movement_progress_note

        session = SimpleNamespace(
            current_location=SimpleNamespace(name="Старая часть города")
        )
        result = SimpleNamespace(
            interpreted_action=SimpleNamespace(
                action_type=SimpleNamespace(value="move")
            )
        )
        locations = [SimpleNamespace(name="Таверна"), SimpleNamespace(name="Старая часть города")]
        return _movement_progress_note(
            session, result, "я сижу в таверне и говорю с трактирщиком", locations
        )

    def test_note_is_marked_as_a_correction(self):
        note = self._note()
        self.assertIn("Уточнение", note)
        self.assertIn("ещё не дошёл", note)
        self.assertIn("Таверна", note)
        self.assertIn("Старая часть города", note)

    def test_no_note_when_already_at_the_destination(self):
        from types import SimpleNamespace

        from app.realm_service import _movement_progress_note

        session = SimpleNamespace(current_location=SimpleNamespace(name="Таверна"))
        result = SimpleNamespace(
            interpreted_action=SimpleNamespace(
                action_type=SimpleNamespace(value="move")
            )
        )
        self.assertEqual(
            _movement_progress_note(
                session, result, "иду в таверну", [SimpleNamespace(name="Таверна")]
            ),
            "",
        )


if __name__ == "__main__":
    unittest.main()
