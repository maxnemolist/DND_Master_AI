from __future__ import annotations

import os
import unittest
from unittest.mock import patch

import admin_server
import main


PEER_ID = 2_000_000_123
ADMIN_ID = 12345
CAMPAIGN = {
    "id": "campaign-1",
    "name": "Пепел и Корона",
    "status": "active",
    "current_location": "Пограничная крепость",
    "location_count": 28,
    "npc_count": 64,
    "vk_peer_id": None,
}


class VKCampaignCommandTests(unittest.TestCase):
    def setUp(self):
        main._pending_campaign_switches.clear()

    def tearDown(self):
        main._pending_campaign_switches.clear()

    def test_vk_conversation_admin_uses_vk_member_roles(self):
        with patch.object(main, "vk_api", return_value={
            "items": [
                {"member_id": ADMIN_ID, "is_admin": True},
                {"member_id": ADMIN_ID + 1, "is_admin": False},
            ]
        }):
            self.assertTrue(main.is_vk_conversation_admin(PEER_ID, ADMIN_ID))
            self.assertFalse(main.is_vk_conversation_admin(PEER_ID, ADMIN_ID + 1))
            self.assertFalse(main.is_vk_conversation_admin(ADMIN_ID, ADMIN_ID))

    def test_vk_campaign_admin_allowlist_is_fallback(self):
        with patch.dict(os.environ, {"VK_CAMPAIGN_ADMIN_IDS": f"777,{ADMIN_ID}"}):
            with patch.object(main, "vk_api", side_effect=RuntimeError("VK API unavailable")):
                self.assertTrue(main.is_vk_conversation_admin(PEER_ID, ADMIN_ID))

    def test_campaign_switch_requires_confirmation_and_reuses_binding_helper(self):
        bound = []
        binding_result = {
            "ok": True,
            "campaign_id": "campaign-1",
            "campaign_name": CAMPAIGN["name"],
            "peer_id": PEER_ID,
            "context_reset": True,
        }
        with (
            patch.object(main, "is_vk_conversation_admin", return_value=True),
            patch.object(admin_server, "list_campaigns", return_value=[dict(CAMPAIGN)]),
            patch.object(
                admin_server,
                "bind_campaign_to_peer",
                side_effect=lambda campaign_id, peer_id: (
                    bound.append((campaign_id, peer_id)) or binding_result
                ),
            ),
            patch.object(main, "send_message") as send,
        ):
            main.handle_campaign_command(ADMIN_ID, PEER_ID, "/кампания выбрать 1")
            self.assertFalse(bound)
            self.assertIn("Подключить", send.call_args.args[1])
            self.assertIn(PEER_ID, main._pending_campaign_switches)

            main.handle_campaign_command(ADMIN_ID, PEER_ID, "/кампания подтвердить")

        self.assertEqual(bound, [("campaign-1", PEER_ID)])
        self.assertIn("подключена", send.call_args.args[1])
        self.assertNotIn(PEER_ID, main._pending_campaign_switches)

    def test_campaign_bound_to_another_peer_cannot_be_stolen(self):
        campaign = dict(CAMPAIGN, vk_peer_id=PEER_ID + 1)
        with (
            patch.object(main, "is_vk_conversation_admin", return_value=True),
            patch.object(admin_server, "list_campaigns", return_value=[campaign]),
            patch.object(main, "send_message") as send,
        ):
            main.handle_campaign_command(ADMIN_ID, PEER_ID, "/кампания выбрать 1")

        self.assertNotIn(PEER_ID, main._pending_campaign_switches)
        self.assertIn("уже подключена к другой беседе", send.call_args.args[1])

    def test_only_the_admin_who_started_switch_can_confirm(self):
        with (
            patch.object(main, "is_vk_conversation_admin", return_value=True),
            patch.object(admin_server, "list_campaigns", return_value=[dict(CAMPAIGN)]),
            patch.object(admin_server, "bind_campaign_to_peer") as bind,
            patch.object(main, "send_message") as send,
        ):
            main.handle_campaign_command(ADMIN_ID, PEER_ID, "/кампания выбрать 1")
            main.handle_campaign_command(ADMIN_ID + 1, PEER_ID, "/кампания подтвердить")

        bind.assert_not_called()
        self.assertIn("Нет ожидающего выбора кампании от тебя", send.call_args.args[1])

    def test_campaign_command_lists_campaigns_without_admin_mutation(self):
        with (
            patch.object(admin_server, "list_campaigns", return_value=[dict(CAMPAIGN)]),
            patch.object(main, "send_message") as send,
        ):
            main.handle_campaign_command(ADMIN_ID + 1, PEER_ID, "/кампания")

        self.assertIn("Пепел и Корона", send.call_args.args[1])
        self.assertIn("28 локац.", send.call_args.args[1])
        self.assertFalse(main._pending_campaign_switches)

    def test_campaign_list_hides_empty_placeholder_campaigns(self):
        stub = {
            "id": "campaign-stub",
            "name": "VK campaign 2000000001",
            "status": "active",
            "current_location": "",
            "location_count": 0,
            "npc_count": 0,
            "vk_peer_id": None,
        }
        with (
            patch.object(admin_server, "list_campaigns", return_value=[dict(CAMPAIGN), stub]),
            patch.object(main, "send_message") as send,
        ):
            main.handle_campaign_command(ADMIN_ID + 1, PEER_ID, "/кампания")

        text = send.call_args.args[1]
        self.assertIn("Пепел и Корона", text)
        self.assertNotIn("VK campaign 2000000001", text)

    def test_vk_message_dedup_mark_and_check(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "campaign.db")
            with patch.object(main.characters, "DB_PATH", db_path):
                self.assertFalse(main._vk_message_already_processed(PEER_ID, 777))
                main._mark_vk_message_processed(PEER_ID, 777, ADMIN_ID)
                self.assertTrue(main._vk_message_already_processed(PEER_ID, 777))
                self.assertFalse(main._vk_message_already_processed(PEER_ID, 778))
                self.assertFalse(main._vk_message_already_processed(PEER_ID, None))

    def test_split_vk_message_chunks_long_text_at_line_boundaries(self):
        text = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
        chunks = main._split_vk_message(text, limit=400)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 400 for chunk in chunks))
        self.assertIn("line 0", chunks[0])
        self.assertIn("line 199", chunks[-1])


if __name__ == "__main__":
    unittest.main()
