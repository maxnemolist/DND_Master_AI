"""NPCRepository must persist the ``goal`` field (regression).

``goal`` was written by ``npc_to_db`` on INSERT but silently dropped by
``upsert``/``update``, so editing an NPC through the repository lost its
goal. Caught while enriching the «Фестиваль Последней Тыквы» campaign.
"""

from __future__ import annotations

import unittest

from db.database import get_engine, get_session_factory, init_db
from db.repositories import NPCRepository
from engine.character import AbilityScores, CharacterClass, Race
from world.npc import NPC, NPCDisposition


def _npc(name: str, goal: str = "") -> NPC:
    return NPC(
        name=name, race=Race.HUMAN, char_class=CharacterClass.WIZARD, level=3,
        ability_scores=AbilityScores(STR=10, DEX=10, CON=10, INT=14, WIS=10, CHA=10),
        hp=20, max_hp=20, ac=12, disposition=NPCDisposition.NEUTRAL,
        description="desc", personality="persona", goal=goal,
    )


class NpcGoalPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        from datetime import datetime

        from db.models import CampaignRow

        self.engine = get_engine("sqlite:///:memory:")
        init_db(self.engine)
        self.Session = get_session_factory(self.engine)
        with self.Session() as db:
            db.add(CampaignRow(id="c1", name="test", created_at=datetime.now()))
            db.commit()

    def test_insert_persists_goal(self):
        with self.Session() as db:
            NPCRepository(db).upsert(_npc("Бен", "вернуть силу рода"), "c1")
            db.commit()
        with self.Session() as db:
            loaded = NPCRepository(db).get_by_name("Бен", "c1")
        self.assertEqual(loaded.goal, "вернуть силу рода")

    def test_update_persists_goal(self):
        with self.Session() as db:
            repo = NPCRepository(db)
            repo.upsert(_npc("Бен", "старое"), "c1")
            db.commit()
            repo.upsert(_npc("Бен", "новое"), "c1")
            db.commit()
        with self.Session() as db:
            loaded = NPCRepository(db).get_by_name("Бен", "c1")
        self.assertEqual(loaded.goal, "новое")


if __name__ == "__main__":
    unittest.main()
