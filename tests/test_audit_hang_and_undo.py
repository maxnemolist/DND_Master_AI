"""Regression tests for the audit fixes of 2026-12-10.

1. ``ai.client`` must never issue a request with timeouts disabled: an
   explicit ``timeout=None`` on an httpx call turns *every* timeout off, so
   a stalled provider froze the single-threaded VK Long Poll loop forever.
2. ``RealmVKService`` must snapshot the pre-turn state before the first
   path that can persist a change (deterministic move / scene pickup),
   otherwise ``/мастер откат`` rewinds the previous turn instead of this one.
3. A successful deterministic move must register the location change so the
   campaign map is auto-attached, as documented in the README.
4. ``/бросок атака <нечисло>`` must answer in Russian instead of echoing the
   raw ``int()`` error text into the chat.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

import main
from ai.client import AIClient
from app.realm_service import RealmVKService


class ProviderTimeoutTests(unittest.TestCase):
    """The client default must apply when a caller passes no timeout."""

    def _captured_timeout(self, requested: float | None) -> dict[str, float | None]:
        client = AIClient.__new__(AIClient)
        client._base_url = "http://localhost:11434"
        client._model = "test-model"
        client._simulation_mode = False
        client._keep_alive = "10m"
        client._cache = {}
        client._client = httpx.Client(
            timeout=httpx.Timeout(AIClient.DEFAULT_TIMEOUT, connect=10.0),
        )
        captured: dict[str, dict[str, float | None]] = {}

        def _post(url, **kwargs):
            request = client._client.build_request("POST", url, **kwargs)
            captured["timeout"] = request.extensions["timeout"]
            return httpx.Response(
                200,
                json={"message": {"content": "ok"}, "done_reason": "stop"},
                request=request,
            )

        with (
            patch.object(client._client, "post", side_effect=_post),
            patch.dict("os.environ", {"REALM_LLM_CACHE_TTL_SECONDS": "0"}),
        ):
            client._post_chat_once(
                {"options": {}},
                [{"role": "user", "content": "hi"}],
                "test-model",
                requested,
                False,
            )
        return captured["timeout"]

    def test_no_timeout_argument_uses_the_client_default(self):
        timeout = self._captured_timeout(None)
        self.assertEqual(timeout["read"], AIClient.DEFAULT_TIMEOUT)
        self.assertEqual(timeout["connect"], 10.0)

    def test_explicit_timeout_is_honoured(self):
        timeout = self._captured_timeout(42.0)
        self.assertEqual(timeout["read"], 42.0)
        self.assertEqual(timeout["connect"], 10.0)


def _bare_service() -> RealmVKService:
    """A service instance without the DB engine or the asyncio worker."""
    service = RealmVKService.__new__(RealmVKService)
    service._location_changes = {}
    return service


def _session_at(name: str) -> SimpleNamespace:
    return SimpleNamespace(current_location=SimpleNamespace(name=name))


class LocationChangeTests(unittest.TestCase):
    def test_move_to_a_new_location_is_recorded(self):
        service = _bare_service()
        service._record_location_change(2000000001, "Травница", _session_at("Воронец"))
        self.assertEqual(service.pop_location_change(2000000001), "Воронец")
        # Consumed exactly once.
        self.assertIsNone(service.pop_location_change(2000000001))

    def test_staying_in_place_records_nothing(self):
        service = _bare_service()
        service._record_location_change(2000000001, "Травница", _session_at("Травница"))
        self.assertIsNone(service.pop_location_change(2000000001))

    def test_unknown_previous_location_records_nothing(self):
        service = _bare_service()
        service._record_location_change(2000000001, None, _session_at("Травница"))
        self.assertIsNone(service.pop_location_change(2000000001))

    def test_missing_location_records_nothing(self):
        service = _bare_service()
        service._record_location_change(
            2000000001, "Травница", SimpleNamespace(current_location=None)
        )
        self.assertIsNone(service.pop_location_change(2000000001))


class TurnSnapshotOrderTests(unittest.TestCase):
    """The undo snapshot must precede every state-changing branch."""

    def test_snapshot_is_taken_before_move_and_pickup(self):
        import inspect

        body = inspect.getsource(RealmVKService.process)
        snapshot_at = body.index("create_snapshot(")
        move_at = body.index("self._try_deterministic_move(")
        pickup_at = body.index("_handle_vk_scene_pickup(")
        self.assertLess(snapshot_at, move_at)
        self.assertLess(snapshot_at, pickup_at)


class KeyboardIsReadOnlyTests(unittest.TestCase):
    """Rendering the persistent keyboard must not create campaign state.

    ``_combat_state`` loads (and, for an unbound peer, *creates and binds*)
    a campaign, so any bot reply in a fresh conversation used to silently
    bind that chat to an empty ``VK campaign <peer_id>`` placeholder.
    """

    def test_unbound_peer_skips_the_combat_rows(self):
        with (
            patch.object(main, "_campaign_bound_for_peer", return_value=False),
            patch.object(main.vk_combat, "_combat_state") as combat_state,
            patch.object(main.vk_combat, "get_reaction_window", return_value=None),
        ):
            keyboard = main.make_navigation_keyboard(peer_id=2000000123)
        combat_state.assert_not_called()
        labels = [
            button["action"]["label"]
            for row in keyboard["buttons"] for button in row
        ]
        self.assertIn("❔ Помощь", labels)
        self.assertNotIn("📊 Статус боя", labels)

    def test_bound_peer_still_queries_combat(self):
        with (
            patch.object(main, "_campaign_bound_for_peer", return_value=True),
            patch.object(
                main.vk_combat, "_combat_state",
                side_effect=ValueError("Сейчас боя нет"),
            ) as combat_state,
            patch.object(main.vk_combat, "get_reaction_window", return_value=None),
        ):
            main.make_navigation_keyboard(peer_id=2000000123)
        combat_state.assert_called_once_with(2000000123)


class RollCommandParsingTests(unittest.TestCase):
    def test_non_numeric_attack_roll_gets_a_russian_hint(self):
        sent: list[str] = []
        with patch.object(main, "send_message", lambda _peer, text, **_kw: sent.append(text)):
            main.handle_roll_command(1, 2000000001, "/бросок атака абв")
        self.assertEqual(len(sent), 1)
        self.assertNotIn("invalid literal", sent[0])
        self.assertIn("числами", sent[0])

    def test_out_of_range_attack_roll_is_rejected(self):
        sent: list[str] = []
        with patch.object(main, "send_message", lambda _peer, text, **_kw: sent.append(text)):
            main.handle_roll_command(1, 2000000001, "/бросок атака 21")
        self.assertEqual(len(sent), 1)
        self.assertIn("от 1 до 20", sent[0])


if __name__ == "__main__":
    unittest.main()
