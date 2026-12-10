"""VK dual-token support: long poll uses VK_TOKEN, media uploads VK_UPLOAD_TOKEN.

A community key created with the photo/document scopes can lack the Long Poll
permission (playtest 2026-12-09: the media key returns error 15/1133 on
``groups.getLongPollServer``). Keep both: the long-poll key for events and the
media key for uploads.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

import main


class VkApiTokenTests(unittest.TestCase):
    @patch("main.requests.post")
    def test_vk_api_uses_explicit_token(self, post) -> None:
        post.return_value = MagicMock()
        post.return_value.json.return_value = {"response": {"ok": True}}
        main.vk_api("some.method", token="UPLOAD_SENTINEL", peer_id=1)
        self.assertEqual(
            post.call_args.kwargs["data"]["access_token"], "UPLOAD_SENTINEL",
        )

    @patch("main.requests.post")
    def test_vk_api_defaults_to_long_poll_token(self, post) -> None:
        post.return_value = MagicMock()
        post.return_value.json.return_value = {"response": {"ok": True}}
        with patch.object(main, "TOKEN", "POLL_SENTINEL"):
            main.vk_api("messages.send", peer_id=1)
        self.assertEqual(
            post.call_args.kwargs["data"]["access_token"], "POLL_SENTINEL",
        )

    @patch("main.requests.post")
    def test_vk_api_can_use_media_api_host(self, post) -> None:
        post.return_value = MagicMock()
        post.return_value.json.return_value = {"response": {"ok": True}}

        main.vk_api(
            "photos.getMessagesUploadServer",
            token="UPLOAD_SENTINEL",
            api_url="https://api.vk.ru/method",
            peer_id=123,
        )

        self.assertEqual(
            post.call_args.args[0],
            "https://api.vk.ru/method/photos.getMessagesUploadServer",
        )


class SendPhotoTokenTests(unittest.TestCase):
    @patch("main.requests.post")
    @patch("main.vk_api")
    def test_upload_calls_use_upload_token(self, vk_api, post) -> None:
        vk_api.side_effect = [
            {"upload_url": "https://up"},          # getMessagesUploadServer
            [{"owner_id": -1, "id": 2}],           # saveMessagesPhoto
            {"ok": 1},                              # messages.send
        ]
        post.return_value = MagicMock()
        post.return_value.json.return_value = {"photo": "p", "server": "s", "hash": "h"}
        with patch.object(main, "UPLOAD_TOKEN", "UPLOAD_SENTINEL"):
            main.send_photo(123, b"png-bytes", "подпись")

        calls = vk_api.call_args_list
        self.assertEqual(calls[0].args[0], "photos.getMessagesUploadServer")
        self.assertEqual(calls[0].kwargs.get("token"), "UPLOAD_SENTINEL")
        self.assertEqual(calls[0].kwargs.get("api_url"), main.MEDIA_API_URL)
        self.assertEqual(calls[1].args[0], "photos.saveMessagesPhoto")
        self.assertEqual(calls[1].kwargs.get("token"), "UPLOAD_SENTINEL")
        self.assertEqual(calls[1].kwargs.get("api_url"), main.MEDIA_API_URL)
        # The actual send keeps using the default (long-poll) token.
        self.assertEqual(calls[2].args[0], "messages.send")
        self.assertNotIn("token", calls[2].kwargs)


if __name__ == "__main__":
    unittest.main()
