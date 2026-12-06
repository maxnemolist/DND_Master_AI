"""Regression tests for chunked web adventure import."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import admin_server
from admin_server import _split_adventure_text, parse_adventure


class AdventureImportChunkTests(unittest.TestCase):
    def test_split_preserves_all_source_text(self):
        source = "\n".join(f"Paragraph {i}: " + ("lore " * 250) for i in range(8))
        chunks = _split_adventure_text(source, max_chars=1200)
        self.assertGreater(len(chunks), 1)
        self.assertEqual("\n".join(chunks).replace("\n", ""), source.replace("\n", ""))

    def test_parse_merges_entities_from_multiple_chunks(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            adventure_id = "a" * 32
            folder = root / adventure_id
            folder.mkdir()
            source_text = "\n".join(
                f"Раздел {i}: " + ("Описание мира и истории. " * 80)
                for i in range(5)
            )
            (folder / "source.json").write_text(
                json.dumps({"filename": "Пепел и Корона.docx", "text": source_text}, ensure_ascii=False),
                encoding="utf-8",
            )
            responses = [
                {
                    "name": "Пепел и Корона",
                    "summary": "Северное фэнтези",
                    "starting_location": "Воронец",
                    "locations": [{"name": "Воронец", "description": "Пограничный город"}],
                    "npcs": [{"name": "Эдда", "category": "npc"}],
                    "review_notes": [],
                },
                {
                    "locations": [{"name": "Каменный Зуб", "description": "Крепость"}],
                    "npcs": [{"name": "Хальвер", "category": "npc"}],
                    "review_notes": [],
                },
            ]
            response_index = 0

            def chat_json_side_effect(*args, **kwargs):
                nonlocal response_index
                # The source may produce more than two chunks. Return the
                # first response once, then keep returning the second response
                # for all remaining chunks instead of exhausting the mock.
                response = responses[min(response_index, len(responses) - 1)]
                response_index += 1
                return response

            with patch.object(admin_server, "ADVENTURES_DIR", root), patch.object(
                admin_server.AIClient, "chat_json", side_effect=chat_json_side_effect
            ) as mocked:
                draft = parse_adventure(adventure_id)

            self.assertGreaterEqual(mocked.call_count, 2)
            self.assertEqual(draft["name"], "Пепел и Корона")
            self.assertEqual(
                {item["name"] for item in draft["locations"]},
                {"Воронец", "Каменный Зуб"},
            )
            self.assertEqual(
                {item["name"] for item in draft["npcs"]},
                {"Эдда", "Хальвер"},
            )
            self.assertTrue((folder / "draft.json").is_file())


if __name__ == "__main__":
    unittest.main()
