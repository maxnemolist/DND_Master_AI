"""Regression tests for the VK adapter's D&D rules and action routing."""

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import call, patch

import main
from ai.interpreter import _recover_declared_russian_move
from app.characters import get_saving_throw_bonus
from app.realm_service import (
    RealmVKService,
    _run_pipeline_locked,
    _find_visible_item,
    _handle_vk_scene_pickup,
    _build_vk_inventory,
    _format_vk_pipeline_answer,
)
from main import (
    detect_pending_check_from_answer,
    detect_required_check,
    correct_skill_bonus_in_answer,
    handle_character_command,
    is_payment_intent,
    parse_bounded_int,
    resolve_skill_check,
    handle_roll_command,
    make_digital_roll_keyboard,
    digital_roll_kind_from_message,
    handle_digital_roll_command,
    make_navigation_keyboard,
    menu_command_from_message,
    find_photo_attachment,
    init_pending_portrait_uploads,
    save_pending_portrait_upload,
    get_pending_portrait_upload,
    clear_pending_portrait_upload,
)


class VKPortraitUploadIntentTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = self.temp_dir.name + "/campaign.db"
        self.path_patch = patch("main.characters.DB_PATH", self.db_path)
        self.path_patch.start()
        init_pending_portrait_uploads()

    def tearDown(self):
        self.path_patch.stop()
        self.temp_dir.cleanup()

    def test_photo_upload_is_scoped_to_user_and_conversation(self):
        save_pending_portrait_upload(101, 200, 7)
        self.assertEqual(get_pending_portrait_upload(101, 200), 7)
        self.assertIsNone(get_pending_portrait_upload(102, 200))
        self.assertIsNone(get_pending_portrait_upload(101, 201))
        clear_pending_portrait_upload(101, 200)
        self.assertIsNone(get_pending_portrait_upload(101, 200))

    def test_pending_photo_upload_expires_after_ten_minutes(self):
        import sqlite3
        save_pending_portrait_upload(101, 200, 7)
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """UPDATE pending_portrait_uploads
                   SET created_at=datetime('now', '-11 minutes')
                   WHERE vk_user_id=101 AND peer_id=200"""
            )
        self.assertIsNone(get_pending_portrait_upload(101, 200))


class VKCharacterPhotoAttachmentTests(unittest.TestCase):
    def test_selects_largest_available_photo_size(self):
        message = {"attachments": [{
            "type": "photo",
            "photo": {"sizes": [
                {"width": 320, "height": 240, "url": "https://vk.example/small.jpg"},
                {"width": 1280, "height": 960, "url": "https://vk.example/large.jpg"},
                {"width": 800, "height": 600, "url": "https://vk.example/medium.jpg"},
            ]},
        }]}
        self.assertEqual(
            find_photo_attachment(message),
            "https://vk.example/large.jpg",
        )

    def test_supports_legacy_vk_photo_url_fields(self):
        message = {"attachments": [{
            "type": "photo",
            "photo": {"orig_photo": {"url": "https://vk.example/original.jpg"}},
        }]}
        self.assertEqual(
            find_photo_attachment(message),
            "https://vk.example/original.jpg",
        )

    def test_ignores_non_photo_attachments(self):
        self.assertIsNone(find_photo_attachment({
            "attachments": [{"type": "doc", "doc": {"url": "https://vk.example/file.pdf"}}]
        }))


class RussianMovementIntentTests(unittest.TestCase):
    def test_explicit_move_to_mine_matches_canonical_visible_exit(self):
        scene = SimpleNamespace(visible_exits=["Заброшенный рудник Глор"])
        self.assertEqual(
            _recover_declared_russian_move("Я иду в заброшенный рудник", scene),
            "Заброшенный рудник Глор",
        )

    def test_selecting_hatch_exit_matches_long_canonical_name(self):
        scene = SimpleNamespace(
            visible_exits=["Поиск выхода наружу через разбитый люк наверху"]
        )
        self.assertEqual(
            _recover_declared_russian_move("Я выбираю выход через люк", scene),
            "Поиск выхода наружу через разбитый люк наверху",
        )

    def test_bare_getting_out_uses_the_only_visible_exit(self):
        scene = SimpleNamespace(
            visible_exits=["Поиск выхода наружу через разбитый люк наверху"]
        )
        self.assertEqual(
            _recover_declared_russian_move("Я вылезаю", scene),
            "Поиск выхода наружу через разбитый люк наверху",
        )

    def test_vague_new_room_question_does_not_teleport_player(self):
        scene = SimpleNamespace(visible_exits=["Заброшенный рудник Глор"])
        self.assertIsNone(
            _recover_declared_russian_move(
                "Я оказываюсь в новой комнате, что я вижу", scene
            )
        )

    def test_movement_without_a_matching_exit_is_not_guessed(self):
        scene = SimpleNamespace(visible_exits=["Заброшенный рудник Глор"])
        self.assertIsNone(
            _recover_declared_russian_move("Я иду к старой башне", scene)
        )


class DigitalDiceButtonTests(unittest.TestCase):
    def test_skill_keyboard_keeps_navigation_and_adds_contextual_roll(self):
        keyboard = make_digital_roll_keyboard(
            "skill", {"skill_key": "скрытность", "dc": 15, "character_id": 7}
        )
        self.assertFalse(keyboard["one_time"])
        labels = [
            button["action"]["label"]
            for row in keyboard["buttons"] for button in row
        ]
        self.assertIn("🎭 Мой герой", labels)
        self.assertIn("⚔️ Бой", labels)
        self.assertIn("🧭 Осмотреться", labels)
        self.assertIn("🎲 Автобросок d20", labels)
        button = next(
            button for row in keyboard["buttons"] for button in row
            if button["action"]["label"] == "🎲 Автобросок d20"
        )
        self.assertEqual(button["action"]["type"], "text")
        import json
        self.assertEqual(
            json.loads(button["action"]["payload"]),
            {
                "action": "digital_roll", "kind": "skill",
                "skill_key": "скрытность", "dc": 15, "character_id": 7,
            },
        )

    def test_default_navigation_keyboard_is_persistent_without_roll_button(self):
        keyboard = make_navigation_keyboard()
        self.assertFalse(keyboard["one_time"])
        labels = [
            button["action"]["label"]
            for row in keyboard["buttons"] for button in row
        ]
        self.assertIn("🎭 Мой герой", labels)
        self.assertIn("📋 Карточка", labels)
        self.assertIn("❤️ Состояние", labels)
        self.assertIn("⚔️ Бой", labels)
        self.assertIn("❔ Помощь", labels)
        self.assertIn("🗑 Удалить персонажа", labels)
        self.assertFalse(any(label.startswith("🎲 Автобросок") for label in labels))

    def test_navigation_button_payload_and_label_fallback(self):
        import json
        self.assertEqual(
            menu_command_from_message({
                "text": "⚔️ Бой",
                "payload": json.dumps({"action": "menu", "command": "/бой статус"}),
            }),
            "/бой статус",
        )
        self.assertEqual(
            menu_command_from_message({"text": "📋 Карточка"}),
            "/персонаж карточка",
        )
        self.assertEqual(
            menu_command_from_message({"text": "🗑 Удалить персонажа"}),
            "/персонаж удалить",
        )
        self.assertIsNone(
            menu_command_from_message({
                "text": "unknown",
                "payload": '{"action":"menu","command":"/admin"}',
            })
        )

    def test_payload_and_label_fallback_resolve_the_roll_kind(self):
        import json
        self.assertEqual(
            digital_roll_kind_from_message({
                "text": "🎲 Автобросок d20",
                "payload": json.dumps({"action": "digital_roll", "kind": "skill"}),
            }),
            "skill",
        )
        self.assertEqual(
            digital_roll_kind_from_message({"text": "🎲 Автобросок атаки"}),
            "attack",
        )
        self.assertIsNone(
            digital_roll_kind_from_message({
                "text": "обычный текст",
                "payload": '{"action":"digital_roll","kind":"admin"}',
            })
        )

    def test_digital_skill_roll_requires_matching_pending_character(self):
        with (
            patch("main.get_pending_check", return_value=("скрытность", 15, 7, "крадётся")),
            patch("main.characters.get_active_character", return_value={"id": 8}),
            patch("main.send_message") as send,
            patch("main.roll_dice") as dice,
            patch("main.handle_roll_command") as handle_roll,
        ):
            handle_digital_roll_command(100, 200, "skill")
        dice.assert_not_called()
        handle_roll.assert_not_called()
        self.assertIn("Активный персонаж изменился", send.call_args.args[1])

    def test_stale_skill_button_cannot_roll_a_new_check(self):
        with (
            patch("main.get_pending_check", return_value=("скрытность", 15, 7, "крадётся")),
            patch("main.characters.get_active_character", return_value={"id": 7}),
            patch("main.roll_dice") as dice,
            patch("main.handle_roll_command") as handle_roll,
            patch("main.send_message") as send,
        ):
            handle_digital_roll_command(
                100, 200, "skill",
                {"action": "digital_roll", "kind": "skill",
                 "skill_key": "восприятие", "dc": 12, "character_id": 7},
            )
        dice.assert_not_called()
        handle_roll.assert_not_called()
        self.assertIn("предыдущей проверке", send.call_args.args[1])

    def test_physical_roll_resolves_pending_saving_throw_with_sheet_bonus(self):
        active = {"id": 7, "name": "Магнус"}
        with (
            patch("main.characters.get_active_character", return_value=active),
            patch("main.get_pending_check", return_value=(
                "save:strength", 15, 7, "Спасбросок, назначенный мастером"
            )),
            patch("main.characters.get_saving_throw_bonus", return_value=4),
            patch("main.resolve_skill_check", return_value=(18, True)) as resolve,
            patch("main.clear_pending_check") as clear,
            patch("main.ask_master", return_value="Ты удерживаешься на ногах."),
            patch("main.save_history"),
            patch("main.send_message") as send,
        ):
            handle_roll_command(100, 200, "/бросок 14")

        resolve.assert_called_once_with(14, 4, 15)
        clear.assert_called_once_with(100, 200)
        self.assertIn("Спасбросок Силы", send.call_args_list[0].args[1])

    def test_manual_saving_throw_command_is_accepted(self):
        active = {"id": 7, "name": "Магнус"}
        with (
            patch("main.characters.get_active_character", return_value=active),
            patch("main.characters.get_saving_throw_bonus", return_value=2),
            patch("main.resolve_skill_check", return_value=(10, False)) as resolve,
            # Without these the roll is journalled into the real campaign.db
            # of whatever checkout the suite runs in.
            patch("main.get_pending_check", return_value=None),
            patch("main.save_history"),
            patch("main.send_message") as send,
        ):
            handle_roll_command(100, 200, "/бросок спасбросок силы 8 15")

        resolve.assert_called_once_with(8, 2, 15)
        self.assertIn("Спасбросок Силы", send.call_args.args[1])


    def test_digital_saving_throw_roll_uses_the_pending_check(self):
        pending = ("save:strength", 15, 7, "Спасбросок, назначенный мастером")
        with (
            patch("main.get_pending_check", return_value=pending),
            patch("main.characters.get_active_character", return_value={
                "id": 7, "data": {"saving_throws": {"СИЛ": "+4"}}
            }),
            patch("main.characters.get_saving_throw_bonus", return_value=4),
            patch("main.roll_dice", return_value=type("Dice", (), {"rolls": [13]})()),
            patch("main.handle_roll_command") as handle_roll,
            patch("main.send_message") as send,
        ):
            handle_digital_roll_command(
                100, 200, "skill",
                {"action": "digital_roll", "kind": "skill",
                 "skill_key": "save:strength", "dc": 15, "character_id": 7},
            )
        handle_roll.assert_called_once_with(100, 200, "/бросок 13")
        self.assertIn("Цифровой бросок d20", send.call_args.args[1])

    def test_digital_attack_roll_obeys_pending_player_and_roll_count(self):
        pending = (100, "attack", {"needs_two_rolls": True})
        with (
            patch("main.vk_combat._get_pending", return_value=pending),
            patch("main.roll_dice", side_effect=[
                type("Dice", (), {"rolls": [17]})(),
                type("Dice", (), {"rolls": [4]})(),
            ]) as dice,
            patch("main.send_message") as send,
            patch("main.handle_roll_command") as handle_roll,
        ):
            handle_digital_roll_command(100, 200, "attack")
        self.assertEqual(dice.call_count, 2)
        handle_roll.assert_called_once_with(100, 200, "/бросок атака 17 4")
        self.assertIn("2d20", send.call_args.args[1])

    def test_digital_attack_button_cannot_roll_for_another_player(self):
        with (
            patch("main.vk_combat._get_pending", return_value=(999, "attack", {})),
            patch("main.roll_dice") as dice,
            patch("main.handle_roll_command") as handle_roll,
            patch("main.send_message") as send,
        ):
            handle_digital_roll_command(100, 200, "attack")
        dice.assert_not_called()
        handle_roll.assert_not_called()
        self.assertIn("другой игрок", send.call_args.args[1])

    def test_stale_attack_button_cannot_roll_for_a_different_target(self):
        pending = (100, "attack", {
            "needs_two_rolls": False,
            "attacker": "Hero",
            "target": "Orc",
            "weapon": "Longsword",
        })
        with (
            patch("main.vk_combat._get_pending", return_value=pending),
            patch("main.roll_dice") as dice,
            patch("main.handle_roll_command") as handle_roll,
            patch("main.send_message") as send,
        ):
            handle_digital_roll_command(
                100, 200, "attack",
                {"action": "digital_roll", "kind": "attack",
                 "attacker": "Hero", "target": "Goblin", "weapon": "Longsword"},
            )
        dice.assert_not_called()
        handle_roll.assert_not_called()
        self.assertIn("предыдущей атаке", send.call_args.args[1])

    def test_digital_damage_uses_weapon_damage_expression(self):
        dice_result = type("Dice", (), {
            "rolls": [3, 5],
            "modifier": 0,
            "total": 8,
        })()
        pending = (100, "damage", {"damage_expr": "2d8"})
        with (
            patch("main.vk_combat._get_pending", return_value=pending),
            patch("main.roll_dice", return_value=dice_result) as dice,
            patch("main.send_message") as send,
            patch("main.handle_roll_command") as handle_roll,
        ):
            handle_digital_roll_command(100, 200, "damage")
        dice.assert_called_once_with("2d8")
        handle_roll.assert_called_once_with(100, 200, "/бросок урон 8")
        self.assertIn("3 + 5 = 8", send.call_args.args[1])

    def test_digital_damage_button_rolls_sneak_attack_dice_too(self):
        weapon_result = type("Dice", (), {
            "rolls": [4], "modifier": 0, "total": 4,
        })()
        sneak_result = type("Dice", (), {
            "rolls": [6, 2, 5, 3], "modifier": 0, "total": 16,
        })()
        pending = (100, "damage", {
            "attacker": "Rogue",
            "target": "Goblin",
            "weapon": "Dagger",
            "damage_expr": "1d4",
            "sneak_damage_expr": "4d6",
            "colossus_damage_expr": None,
        })
        with (
            patch("main.vk_combat._get_pending", return_value=pending),
            patch("main.roll_dice", side_effect=[weapon_result, sneak_result]) as dice,
            patch("main.send_message") as send,
            patch("main.handle_roll_command") as handle_roll,
        ):
            handle_digital_roll_command(100, 200, "damage")
        self.assertEqual(
            dice.call_args_list,
            [call("1d4"), call("4d6")],
        )
        handle_roll.assert_called_once_with(100, 200, "/бросок урон 20")
        message = send.call_args.args[1]
        self.assertIn("1d4 + 4d6", message)
        self.assertIn("Итого: 20", message)

    def test_stale_damage_button_rejected_when_sneak_attack_appeared(self):
        pending = (100, "damage", {
            "attacker": "Rogue",
            "target": "Goblin",
            "weapon": "Dagger",
            "damage_expr": "1d4",
            "sneak_damage_expr": "4d6",
        })
        with (
            patch("main.vk_combat._get_pending", return_value=pending),
            patch("main.roll_dice") as dice,
            patch("main.handle_roll_command") as handle_roll,
            patch("main.send_message") as send,
        ):
            handle_digital_roll_command(
                100, 200, "damage",
                {"action": "digital_roll", "kind": "damage",
                 "attacker": "Rogue", "target": "Goblin", "weapon": "Dagger",
                 "damage_expr": "1d4", "sneak_damage_expr": None},
            )
        dice.assert_not_called()
        handle_roll.assert_not_called()
        self.assertIn("предыдущей атаке", send.call_args.args[1])


class VKHistoryContextTests(unittest.TestCase):
    def test_past_dialogue_is_not_embedded_in_verified_scene_context(self):
        context = RealmVKService._render_vk_context(
            "Подтверждённый факт: шахта заброшена.",
            "Персонаж: Магнус",
        )
        history = RealmVKService._render_vk_history([
            ("assistant", "Гифф давит на защитный экран."),
            ("user", "Я пытаюсь выбраться."),
        ])

        self.assertIn("Подтверждённый факт", context)
        self.assertIn("Магнус", context)
        self.assertNotIn("Гифф", context)
        self.assertIn("Гифф", history)
        self.assertIn("НЕ ТЕКУЩЕЕ СОСТОЯНИЕ СЦЕНЫ", history)


class VKNPCDialogueOutputTests(unittest.TestCase):
    def test_vk_answer_includes_npc_speech_before_narrator_framing(self):
        result = SimpleNamespace(
            npc_name="Староста",
            npc_dialogue="У северных ворот снова видели следы чудовищ.",
            narrative="Староста хмурится и смотрит в сторону ворот.",
        )

        answer = _format_vk_pipeline_answer(result)

        self.assertIn("Староста:", answer)
        self.assertIn("«У северных ворот снова видели следы чудовищ.»", answer)
        self.assertIn("Староста хмурится", answer)
        self.assertLess(answer.index("У северных ворот"), answer.index("Староста хмурится"))

    def test_vk_answer_keeps_dialogue_when_narration_is_empty(self):
        result = SimpleNamespace(
            npc_name="Староста",
            npc_dialogue="Помоги закрыть ворота.",
            narrative="",
        )

        self.assertEqual(
            _format_vk_pipeline_answer(result),
            "Староста: «Помоги закрыть ворота.»",
        )

    def test_non_dialogue_pipeline_output_remains_unchanged(self):
        result = SimpleNamespace(
            npc_name=None,
            npc_dialogue=None,
            narrative="Ты осматриваешь площадь.",
        )

        self.assertEqual(
            _format_vk_pipeline_answer(result),
            "Ты осматриваешь площадь.",
        )

    def test_empty_pipeline_output_returns_none(self):
        result = SimpleNamespace(
            npc_name=None,
            npc_dialogue=" ",
            narrative=" ",
        )

        self.assertIsNone(_format_vk_pipeline_answer(result))


class VKInventoryBridgeTests(unittest.TestCase):
    def test_explicit_vk_items_are_available_to_realm_interactions(self):
        with patch(
            "app.realm_service.characters.get_game_state",
            return_value={"extra_inventory": ["Медный ключ", "Факел"]},
        ):
            inventory = _build_vk_inventory({"id": 7, "name": "Магнус"})
        names = {item.name for item in inventory.items}
        self.assertEqual(names, {"Медный ключ", "Факел"})

    def test_missing_vk_character_has_an_empty_realm_inventory(self):
        inventory = _build_vk_inventory(None)
        self.assertEqual(inventory.items, [])

    def test_dice20_inventory_is_available_to_door_key_checks(self):
        active = {
            "id": 7,
            "name": "Магнус",
            "data": {
                "dice20_export": {
                    "character": {
                        "inventory": [
                            {"name": "Медный ключ", "quantity": 1},
                            {"name": "Боевой молот", "quantity": 1},
                        ]
                    }
                }
            },
        }
        with patch(
            "app.realm_service.characters.get_game_state",
            return_value={"extra_inventory": ["Ключ из игры", "Боевой молот"]},
        ):
            inventory = _build_vk_inventory(active)
        names = [item.name for item in inventory.items]
        self.assertCountEqual(
            names,
            ["Ключ из игры", "Боевой молот", "Медный ключ"],
        )


class VKScenePickupTests(unittest.TestCase):
    def test_matches_visible_item_by_unique_specific_noun(self):
        location = SimpleNamespace(items_available=["Ржавый шестигранный ключ", "Кусок искореженного кабеля"])
        self.assertEqual(_find_visible_item(location, "Я забираю ключ"), "Ржавый шестигранный ключ")

    def test_vk_pickup_adds_character_inventory_and_removes_scene_item(self):
        session = SimpleNamespace(
            current_location=SimpleNamespace(items_available=["Ржавый шестигранный ключ"]),
            campaign=SimpleNamespace(id="campaign-1"),
        )
        active = {"id": 7, "name": "Магнус"}
        with (
            patch("app.realm_service.characters.change_inventory", return_value=(True, "Добавлено")) as change,
            patch("bot.scene_hydration.take_scene_item", return_value=object()) as take,
        ):
            result = _handle_vk_scene_pickup(
                session,
                user_id=100,
                active_character=active,
                player_message="Я забираю ключ",
                db_factory=lambda: None,
            )
        self.assertIn("Ржавый шестигранный ключ", result)
        change.assert_called_once_with(100, 7, "Ржавый шестигранный ключ")
        take.assert_called_once()

    def test_vk_pickup_rolls_back_inventory_when_scene_save_fails(self):
        session = SimpleNamespace(
            current_location=SimpleNamespace(items_available=["Ржавый шестигранный ключ"]),
            campaign=SimpleNamespace(id="campaign-1"),
        )
        active = {"id": 7, "name": "Магнус"}
        with (
            patch("app.realm_service.characters.change_inventory", side_effect=[
                (True, "Добавлено"),
                (True, "Удалено"),
            ]) as change,
            patch("bot.scene_hydration.take_scene_item", return_value=None),
        ):
            result = _handle_vk_scene_pickup(
                session,
                user_id=100,
                active_character=active,
                player_message="Я забираю ключ",
                db_factory=lambda: None,
            )
        self.assertIn("остался на месте", result)
        self.assertEqual(change.call_count, 2)
        self.assertTrue(change.call_args_list[1].kwargs["remove"])

    def test_vk_pickup_does_not_add_an_item_not_in_current_scene(self):
        session = SimpleNamespace(
            current_location=SimpleNamespace(items_available=["Ржавый шестигранный ключ"]),
            campaign=SimpleNamespace(id="campaign-1"),
        )
        with patch("app.realm_service.characters.change_inventory") as change:
            result = _handle_vk_scene_pickup(
                session,
                user_id=100,
                active_character={"id": 7, "name": "Магнус"},
                player_message="Я забираю золотую корону",
                db_factory=lambda: None,
            )
        change.assert_not_called()
        self.assertIn("Уточни, что именно", result)

    def test_reflexive_climb_is_not_a_pickup_intent(self):
        # «Поднимаюсь к руинам» climbed in the movement playtest and was
        # answered with the no-items pickup message instead of moving.
        self.assertIsNone(
            _handle_vk_scene_pickup(
                SimpleNamespace(current_location=SimpleNamespace(items_available=[])),
                user_id=100,
                active_character={"id": 7, "name": "Магнус"},
                player_message="Поднимаюсь к руинам у вершины",
                db_factory=lambda: None,
            )
        )
        # Genuine «поднимаю предмет» still counts as pickup intent (item
        # resolution then runs and reports the empty scene).
        result = _handle_vk_scene_pickup(
            SimpleNamespace(current_location=SimpleNamespace(items_available=[])),
            user_id=100,
            active_character={"id": 7, "name": "Магнус"},
            player_message="Поднимаю ключ с пола",
            db_factory=lambda: None,
        )
        self.assertIn("нет доступных для подбора предметов", result)

    def test_not_picking_up_an_item_falls_through_to_normal_pipeline(self):
        self.assertIsNone(
            _handle_vk_scene_pickup(
                SimpleNamespace(current_location=SimpleNamespace(items_available=["Ключ"])),
                user_id=100,
                active_character={"id": 7, "name": "Магнус"},
                player_message="Я смотрю на ключ",
                db_factory=lambda: None,
            )
        )


class PipelineLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_vk_pipeline_holds_session_lock_and_releases_it(self):
        session = SimpleNamespace(action_lock=asyncio.Lock())

        class FakePipeline:
            async def process(self, player_message):
                self.assertion = (
                    session.action_lock.locked(),
                    player_message,
                )
                return "done"

        pipeline = FakePipeline()
        result = await _run_pipeline_locked(pipeline, session, "проверить дверь")

        self.assertEqual(result, "done")
        self.assertEqual(pipeline.assertion, (True, "проверить дверь"))
        self.assertFalse(session.action_lock.locked())


class CombatRoutingTests(unittest.TestCase):
    def test_russian_greeting_is_not_routed_to_combat(self):
        self.assertTrue(RealmVKService.should_use_realm("Здравствуйте!"))

    def test_dragon_reference_is_not_routed_to_combat(self):
        self.assertTrue(RealmVKService.should_use_realm("Я вижу дракона у ворот."))

    def test_attack_is_routed_to_legacy_combat_handler(self):
        self.assertFalse(RealmVKService.should_use_realm("Я атакую гоблина."))

    def test_loosed_arrow_is_routed_to_legacy_combat_handler(self):
        self.assertFalse(RealmVKService.should_use_realm("Я выпускаю стрелу в орка."))

    def test_melee_brawl_phrases_are_routed_to_legacy_combat_handler(self):
        for phrase in (
            "Я начинаю бой.",
            "Я вступаю в драку.",
            "Вступаю в схватку с бандитами.",
        ):
            with self.subTest(phrase=phrase):
                self.assertFalse(RealmVKService.should_use_realm(phrase))

    def test_spell_is_routed_to_legacy_combat_handler(self):
        self.assertFalse(RealmVKService.should_use_realm("Я произношу заклинание лечения."))


class CommandParsingTests(unittest.TestCase):
    def test_bounded_integer_accepts_signed_small_values(self):
        self.assertEqual(parse_bounded_int("+7", -100, 100), 7)
        self.assertEqual(parse_bounded_int("-7", -100, 100), -7)

    def test_bounded_integer_rejects_huge_values(self):
        self.assertIsNone(parse_bounded_int("9" * 100, 0, 1000))
        self.assertIsNone(parse_bounded_int("1001", 0, 1000))

    def test_player_cannot_change_gold_with_plus_seven(self):
        with (
            patch("main.send_message") as send,
            patch("app.economy.adjust_balance") as adjust,
        ):
            handle_character_command(100, 200, "/персонаж золото +7")
        adjust.assert_not_called()
        self.assertIn("бот-мастер", send.call_args.args[1])

    def test_player_cannot_change_gold_with_minus_seven(self):
        with (
            patch("main.send_message") as send,
            patch("app.economy.adjust_balance") as adjust,
        ):
            handle_character_command(100, 200, "/персонаж золото -7")
        adjust.assert_not_called()
        self.assertIn("бот-мастер", send.call_args.args[1])


class CharacterDeleteCommandTests(unittest.TestCase):
    def test_delete_menu_lists_owned_characters_before_selecting_id(self):
        with (
            patch("main.characters.list_characters", return_value=[
                (3, "Магнус"),
                (8, "Никиква"),
            ]),
            patch("main.send_message") as send,
        ):
            handle_character_command(100, 200, "/персонаж удалить")
        message = send.call_args.args[1]
        self.assertIn("ID 3 — Магнус", message)
        self.assertIn("ID 8 — Никиква", message)
        self.assertIn("/персонаж удалить ID", message)

    def test_delete_menu_reports_when_user_has_no_characters(self):
        with (
            patch("main.characters.list_characters", return_value=[]),
            patch("main.send_message") as send,
        ):
            handle_character_command(100, 200, "/персонаж удалить")
        self.assertIn("нет активных персонажей", send.call_args.args[1])

class PaymentIntentTests(unittest.TestCase):
    def test_passing_a_note_is_not_a_payment(self):
        self.assertFalse(is_payment_intent("Я передаю записку трактирщику."))

    def test_explicit_purchase_is_intercepted(self):
        self.assertTrue(is_payment_intent("Я хочу купить зелье лечения."))

    def test_currency_transfer_is_intercepted(self):
        self.assertTrue(is_payment_intent("Я передаю торговцу 5 золотых монет."))

    def test_handing_over_a_gold_key_is_not_a_payment(self):
        self.assertFalse(is_payment_intent("Я передаю торговцу золотой ключ."))

    def test_negated_purchase_is_not_intercepted(self):
        self.assertFalse(is_payment_intent("Я не покупаю зелье, только смотрю."))


class SkillBonusCorrectionTests(unittest.TestCase):
    def test_narrator_bonus_is_replaced_with_character_sheet_bonus(self):
        character = {"id": 7}
        with patch("main.characters.get_skill_bonus", return_value=8):
            corrected = correct_skill_bonus_in_answer(
                "Для этого нужна проверка Атлетики (Сила), бонус навыка +2, сложность 13.",
                character,
                "атлетика",
            )
        self.assertIn("бонус навыка +8", corrected)
        self.assertNotIn("бонус навыка +2", corrected)


class SkillCheckTests(unittest.TestCase):
    def test_natural_one_is_not_automatic_failure(self):
        self.assertEqual(resolve_skill_check(1, 9, 10), (10, True))

    def test_natural_twenty_is_not_automatic_success(self):
        self.assertEqual(resolve_skill_check(20, 0, 21), (20, False))

    def test_check_uses_total_against_dc(self):
        self.assertEqual(resolve_skill_check(12, 4, 15), (16, True))
        self.assertEqual(resolve_skill_check(8, 2, 15), (10, False))

    def test_negated_search_does_not_request_a_check(self):
        with patch("main.characters.get_active_character", return_value={"id": 7}):
            self.assertIsNone(
                detect_required_check(100, 200, "Я не осматриваю комнату.")
            )

    def test_search_request_selects_perception(self):
        with patch("main.characters.get_active_character", return_value={"id": 7}):
            result = detect_required_check(100, 200, "Я внимательно осматриваю комнату.")
        self.assertEqual(result[0], "восприятие")

    def test_skill_check_is_detected_even_without_selected_character(self):
        with patch("main.characters.get_active_character", return_value=None):
            result = detect_required_check(100, 200, "Я крадусь мимо стражника.")
        # Пятый элемент — собеседник социальной проверки; у физической
        # проверки он пустой.
        self.assertEqual(
            result[:4], ("скрытность", 18, None, "Попытка остаться незамеченным")
        )
        self.assertEqual(main.pending_check_npc(result), "")

    def test_dm_skill_roll_request_is_saved_as_pending_check(self):
        active = {"id": 42}
        result = detect_pending_check_from_answer(
            "Проверка Восприятия, КС 15. Брось физический d20.",
            active,
        )
        self.assertEqual(
            result,
            (
                "восприятие",
                15,
                42,
                "Проверка, назначенная мастером",
            ),
        )

    def test_dm_saving_throw_request_is_saved_as_pending_check(self):
        result = detect_pending_check_from_answer(
            "Магнус бросает кубик на спасбросок Силы против КС 15.",
            {"id": 42},
        )
        self.assertEqual(
            result,
            (
                "save:strength",
                15,
                42,
                "Спасбросок, назначенный мастером",
            ),
        )

    def test_dm_saving_throw_requests_cover_all_six_abilities(self):
        cases = [
            ("спасбросок Силы", "save:strength"),
            ("спасбросок Ловкости", "save:dexterity"),
            ("спасбросок Телосложения", "save:constitution"),
            ("спасбросок Интеллекта", "save:intelligence"),
            ("спасбросок Мудрости", "save:wisdom"),
            ("спасбросок Харизмы", "save:charisma"),
        ]
        for phrase, expected_key in cases:
            with self.subTest(phrase=phrase):
                result = detect_pending_check_from_answer(
                    f"Нужен {phrase}, КС 15. Брось физический d20.",
                    {"id": 42},
                )
                self.assertIsNotNone(result)
                self.assertEqual(result[:3], (expected_key, 15, 42))

    def test_direct_saving_throw_request_is_detected(self):
        with patch("main.characters.get_active_character", return_value={"id": 7}):
            result = detect_required_check(
                100, 200, "Я бросаю спасбросок Силы."
            )
        self.assertEqual(
            result[:4],
            (
                "save:strength",
                12,
                7,
                "Спасбросок по прямому запросу игрока",
            ),
        )
        self.assertEqual(main.pending_check_npc(result), "")

    def test_saving_throw_bonus_comes_from_character_sheet(self):
        character = {
            "id": 7,
            "data": {"saving_throws": {"СИЛ": "+5", "ЛОВ": "+2"}},
        }
        self.assertEqual(get_saving_throw_bonus(character, "strength"), 5)
        self.assertEqual(get_saving_throw_bonus(character, "dexterity"), 2)
        self.assertIsNone(get_saving_throw_bonus(character, "wisdom"))

    def test_saving_throw_bonus_can_be_read_from_legacy_pdf_fields(self):
        character = {
            "data": {
                "saving_throws": {},
                "fields": {"спбрсил": "+4"},
            }
        }
        self.assertEqual(get_saving_throw_bonus(character, "strength"), 4)


    def test_dm_narrative_without_roll_request_is_not_a_check(self):
        self.assertIsNone(
            detect_pending_check_from_answer(
                "Ты замечаешь следы на земле.",
                {"id": 42},
            )
        )

    def test_dm_roll_request_without_dc_defaults_to_dc12(self):
        # Live regression: the narrator asked "Брось проверку Убеждения
        # (Харизма), " and cut off without a DC; the check must still be
        # issued (moderate tier DC 12 of the 5/8/10/12/15/18 scale)
        # instead of being silently dropped.
        result = detect_pending_check_from_answer(
            "Брось Восприятие d20.",
            {"id": 42},
        )
        self.assertEqual(
            result,
            (
                "восприятие",
                12,
                42,
                "Проверка, назначенная мастером",
            ),
        )

    def test_dm_required_check_without_explicit_dice_word_is_saved(self):
        result = detect_pending_check_from_answer(
            "Магнус поднимает боевой молот. Для этого требуется проверка "
            "Атлетика (Сила), сложность 13.",
            {"id": 42},
        )
        self.assertEqual(
            result,
            (
                "атлетика",
                13,
                42,
                "Проверка, назначенная мастером",
            ),
        )

    def test_dm_statement_that_no_check_is_required_does_not_create_pending_check(self):
        self.assertIsNone(
            detect_pending_check_from_answer(
                "Проверка Атлетики с КС 13 здесь не требуется.",
                {"id": 42},
            )
        )

    def test_dm_can_express_dc_as_difficulty(self):
        result = detect_pending_check_from_answer(
            "Проверка Скрытности. Сложность проверки — 13. Брось d20.",
            {"id": 42},
        )
        self.assertEqual(result[:3], ("скрытность", 13, 42))

    def test_dm_skill_names_are_matched_in_russian_cases(self):
        cases = [
            ("Проверка Акробатики, КС 12. Брось d20.", "акробатика", 12),
            ("Нужна проверка Выживания, сложность 14. Брось d20.", "выживание", 14),
            ("Проверка Проницательности — СЛ 11. Кинь d20.", "проницательность", 11),
        ]
        for answer, expected_skill, expected_dc in cases:
            with self.subTest(answer=answer):
                result = detect_pending_check_from_answer(answer, {"id": 42})
                self.assertIsNotNone(result)
                self.assertEqual(result[:3], (expected_skill, expected_dc, 42))

    def test_invalid_die_or_dc_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_skill_check(0, 5, 10)
        with self.assertRaises(ValueError):
            resolve_skill_check(10, 5, 31)


if __name__ == "__main__":
    unittest.main()


class PersistentKeyboardDeliveryTests(unittest.TestCase):
    def test_send_message_attaches_navigation_keyboard_by_default(self):
        from main import send_message
        with patch("main.vk_api") as api:
            send_message(2000000001, "Обычный ответ мастера")
        params = api.call_args.kwargs
        keyboard = json.loads(params["keyboard"])
        self.assertFalse(keyboard["one_time"])
        labels = [
            button["action"]["label"]
            for row in keyboard["buttons"] for button in row
        ]
        self.assertIn("🎭 Мой герой", labels)
        self.assertIn("⚔️ Бой", labels)
        self.assertIn("❔ Помощь", labels)
        self.assertFalse(any(label.startswith("🎲 Автобросок") for label in labels))

    def test_send_message_preserves_navigation_when_contextual_keyboard_is_used(self):
        from main import send_message
        contextual = make_digital_roll_keyboard(
            "skill", {"skill_key": "восприятие", "dc": 15, "character_id": 3}
        )
        with patch("main.vk_api") as api:
            send_message(2000000001, "Нужна проверка Восприятия", keyboard=contextual)
        keyboard = json.loads(api.call_args.kwargs["keyboard"])
        labels = [
            button["action"]["label"]
            for row in keyboard["buttons"] for button in row
        ]
        self.assertIn("🎭 Мой герой", labels)
        self.assertIn("⚔️ Бой", labels)
        self.assertIn("🎲 Автобросок d20", labels)
