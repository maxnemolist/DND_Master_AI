from __future__ import annotations

import unittest
from unittest.mock import patch

import main


class CharacterInventoryDisplayTests(unittest.TestCase):
    def test_character_state_shows_campaign_inventory_items(self):
        with (
            patch.object(
                main.characters,
                "get_active_character",
                return_value={"id": 4},
            ),
            patch.object(
                main.characters,
                "format_game_state",
                return_value="📜 Гном Гномыч\n🎒 Дополнительный инвентарь: нет",
            ),
            patch(
                "app.economy.get_or_migrate_balance",
                return_value=0,
            ),
            patch("app.economy.inventory", return_value=[]),
            patch.object(
                main,
                "_realm_inventory_lines",
                return_value=["- связка тыкв"],
            ),
            patch.object(main, "send_message") as send_message,
        ):
            main.handle_character_command(112849786, 2000000002, "/персонаж состояние")

        message = send_message.call_args.args[1]
        self.assertIn("🎒 В инвентаре кампании:", message)
        self.assertIn("- связка тыкв", message)


if __name__ == "__main__":
    unittest.main()
