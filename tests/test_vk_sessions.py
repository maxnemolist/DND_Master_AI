"""Tests for VK master access and session lifecycle."""

import os
import tempfile
import unittest
from unittest.mock import patch

from app import vk_permissions, vk_sessions


class VKMasterPermissionTests(unittest.TestCase):
    def test_master_ids_parse_commas_and_semicolons(self) -> None:
        with patch.dict(os.environ, {"VK_MASTER_IDS": "123, 456;789"}, clear=True):
            self.assertEqual(vk_permissions.configured_master_ids(), {123, 456, 789})
            self.assertTrue(vk_permissions.is_master(456))
            self.assertFalse(vk_permissions.is_master(999))

    def test_invalid_and_non_positive_ids_are_ignored(self) -> None:
        with patch.dict(os.environ, {"VK_MASTER_IDS": "abc,0,-1,42"}, clear=True):
            self.assertEqual(vk_permissions.configured_master_ids(), {42})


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


if __name__ == "__main__":
    unittest.main()
