"""Tests for the bot-owned game-master role and VK session lifecycle."""

import os
import tempfile
import unittest
from unittest.mock import patch

from app import vk_sessions
from main import handle_battle_command, handle_help_command, handle_session_command


class VKSessionLifecycleTests(unittest.TestCase):
    def test_start_status_and_end_survive_database_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            db_path = os.path.join(folder, "campaign.db")
            with patch.object(vk_sessions, "DB_PATH", db_path):
                self.assertFalse(vk_sessions.is_session_active(2000000001))
                vk_sessions.start_session(2000000001, 12345)
                active, started_by, started_at = vk_sessions.session_status(2000000001)
                self.assertTrue(active)
                self.assertEqual(started_by, 12345)
                self.assertTrue(started_at)
                self.assertTrue(vk_sessions.end_session(2000000001, 12345))
                self.assertFalse(vk_sessions.is_session_active(2000000001))
                self.assertFalse(vk_sessions.end_session(2000000001, 12345))

    def test_any_player_can_open_a_session_with_the_bot_dm(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            db_path = os.path.join(folder, "campaign.db")
            with (
                patch.object(vk_sessions, "DB_PATH", db_path),
                patch("main.send_message") as send,
            ):
                handle_session_command(777, 2000000002, "/сессия начать")
                self.assertTrue(vk_sessions.is_session_active(2000000002))
                self.assertIn("Я — мастер игры", send.call_args.args[1])

    def test_player_can_ask_bot_to_start_combat_without_human_master_id(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            db_path = os.path.join(folder, "campaign.db")
            with (
                patch.object(vk_sessions, "DB_PATH", db_path),
                patch("main.vk_combat.start_combat", return_value="Бой начался") as start,
                patch("main.send_message"),
            ):
                handle_battle_command(888, 2000000003, "/бой начать Гоблин")
                self.assertTrue(vk_sessions.is_session_active(2000000003))
                start.assert_called_once_with(
                    2000000003, ["Гоблин"], user_id=888
                )

    def test_help_shows_the_bot_as_the_only_game_master(self) -> None:
        with patch("main.send_message") as send:
            handle_help_command(111, 2000000004, "/помощь")
        help_text = send.call_args.args[1]
        self.assertIn("ИИ-бот сообщества", help_text)
        self.assertIn("/сессия начать", help_text)
        self.assertNotIn("КОМАНДЫ МАСТЕРА", help_text)


if __name__ == "__main__":
    unittest.main()
