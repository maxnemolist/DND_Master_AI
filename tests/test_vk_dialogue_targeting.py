"""Dialogue targeting: addressing a dead/absent NPC must not be answered
by a different present character.

Playtest 2026-12-09: after Покусац killed Мэй in Тыквенный Холлоу, the
player asked «я хочу поговорить с мэй» and the present major (Мэр) answered
— the interpreter had substituted the similar-looking present name.
:func:`app.realm_service._talk_to_absent_npc_hint` intercepts such turns.
"""

from __future__ import annotations

import contextlib
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import realm_service
from engine.character import AbilityScores
from world.location import Location
from world.npc import NPC, NPCDisposition


def _npc(name: str, *, alive: bool = True, location: str | None = "Тыквенный Холлоу") -> NPC:
    return NPC(
        name=name, race="Human", ability_scores=AbilityScores(
            STR=10, DEX=10, CON=10, INT=10, WIS=10, CHA=10,
        ),
        hp=5, max_hp=5, ac=12, disposition=NPCDisposition.FRIENDLY,
        is_alive=alive, location_name=location,
    )


class _FakeNPCRepo:
    def __init__(self, db):
        self._db = db

    def list_by_campaign(self, campaign_id):
        return list(_FakeNPCRepo.rows)


class TalkToAbsentNpcHintTests(unittest.TestCase):
    def _session(self, present_names):
        location = Location(
            name="Тыквенный Холлоу", description="",
            connections=["Площадь", "Ворота"],
        )
        return SimpleNamespace(
            campaign=SimpleNamespace(id="camp-1"),
            current_location=location,
            npcs={name: _npc(name) for name in present_names},
        )

    def _call(self, session, message, registry):
        _FakeNPCRepo.rows = registry
        with patch.object(realm_service, "NPCRepository", _FakeNPCRepo):
            return realm_service._talk_to_absent_npc_hint(
                session, lambda: contextlib.nullcontext(None), message,
            )

    def test_dead_npc_is_not_impersonated_by_present_one(self):
        # Present mayor, dead baker — the «поговорить с мэй» case.
        session = self._session(["Мэр"])
        hint = self._call(
            session, "я хочу поговорить с мэй",
            [_npc("Мэй", alive=False, location=None), _npc("Мэр")],
        )
        self.assertIsNotNone(hint)
        self.assertIn("Мэй", hint)
        self.assertIn("живых", hint)

    def test_alive_elsewhere_npc_points_to_their_location(self):
        session = self._session(["Мэр"])
        hint = self._call(
            session, "поговорить с Эддой",
            [_npc("Эдда", location="Травница"), _npc("Мэр")],
        )
        self.assertIsNotNone(hint)
        self.assertIn("Травница", hint)
        self.assertIn("площадь".lower(), hint.lower())

    def test_present_npc_is_not_intercepted(self):
        session = self._session(["Мэр"])
        hint = self._call(
            session, "поговорить с мэром",
            [_npc("Мэр")],
        )
        self.assertIsNone(hint)

    def test_non_talk_message_is_ignored(self):
        session = self._session(["Мэр"])
        hint = self._call(
            session, "я вспоминаю рассказ о Мэй",
            [_npc("Мэй", alive=False, location=None)],
        )
        self.assertIsNone(hint)

    def test_unknown_name_is_ignored(self):
        session = self._session(["Мэр"])
        hint = self._call(
            session, "поговорить с драконом",
            [_npc("Мэй", alive=False, location=None)],
        )
        self.assertIsNone(hint)

    def test_present_addressee_wins_over_absent_mention(self):
        # «поговорить с Мэром о Мэй» must reach the mayor, not be hijacked.
        session = self._session(["Мэр"])
        hint = self._call(
            session, "поговорить с Мэром о Мэй",
            [_npc("Мэр"), _npc("Мэй", alive=False, location=None)],
        )
        self.assertIsNone(hint)


if __name__ == "__main__":
    unittest.main()
