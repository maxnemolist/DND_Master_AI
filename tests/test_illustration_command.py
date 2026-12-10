"""`/мастер иллюстрация` — depict the current scene and what is happening."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import main


class IllustrationTriggerTests(unittest.TestCase):
    def test_bare_triggers(self):
        for msg in (
            "иллюстрация", "Иллюстрация", "illustration", "арт", "картинка",
            "нарисуй", "нарисовать", "сцена", "scene", "picture", "art",
        ):
            with self.subTest(msg=msg):
                self.assertEqual(main._illustration_extra(msg), "")

    def test_custom_subject(self):
        for msg, expected in (
            ("иллюстрация дракон над воротами", "дракон над воротами"),
            ("арт: битва у ворот", "битва у ворот"),
            ("нарисуй мне замок", "мне замок"),
            ("illustration a burning tower", "a burning tower"),
        ):
            with self.subTest(msg=msg):
                self.assertEqual(main._illustration_extra(msg), expected)

    def test_non_illustration_messages(self):
        for msg in ("осмотреться", "карта", "атака гоблина", "артефакт осмотреть", ""):
            with self.subTest(msg=msg):
                self.assertIsNone(main._illustration_extra(msg))

    def test_dispatch_uses_scene_handler_signature(self):
        with patch.object(main, "handle_illustration_command") as handle:
            dispatched = main._dispatch_illustration_request(
                2000000002, "иллюстрация: чучела в сарае"
            )

        self.assertTrue(dispatched)
        handle.assert_called_once_with(2000000002, "чучела в сарае")

    def test_dispatch_leaves_non_illustration_messages_alone(self):
        with patch.object(main, "handle_illustration_command") as handle:
            dispatched = main._dispatch_illustration_request(2000000002, "осмотрись")

        self.assertFalse(dispatched)
        handle.assert_not_called()


class IllustrationSubjectTests(unittest.TestCase):
    def _session(self, *, location, combat=None):
        return SimpleNamespace(current_location=location, combat_state=combat)

    def test_subject_includes_location_items(self):
        from world.location import Location

        loc = Location(
            name="Старый замок", description="обгоревший двор",
            items_available=["сторожевой колокол", "дверь башни"],
        )
        with patch("app.campaign_memory.get_history", return_value=[]):
            subject = main._build_illustration_subject(self._session(location=loc), 1)
        self.assertIn("Старый замок", subject)
        self.assertIn("сторожевой колокол", subject)

    def test_subject_includes_active_combat_events(self):
        from world.location import Location

        loc = Location(name="Двор", description="двор")
        combat = SimpleNamespace(
            is_active=True,
            recent_events=["Покусац нанёс Мэй 3 урона."],
        )
        with patch("app.campaign_memory.get_history", return_value=[]):
            subject = main._build_illustration_subject(
                self._session(location=loc, combat=combat), 1,
            )
        self.assertIn("Идёт бой", subject)
        self.assertIn("Мэй", subject)

    def test_subject_uses_last_narration_when_no_combat(self):
        from world.location import Location

        loc = Location(name="Двор", description="двор")
        history = [
            ("player", "иду во двор"),
            ("assistant", "Чучела рванули по улицам, сжимая головы."),
        ]
        with patch("app.campaign_memory.get_history", return_value=history):
            subject = main._build_illustration_subject(self._session(location=loc), 1)
        self.assertIn("Чучела рванули", subject)

    def test_extra_text_leads_the_subject(self):
        from world.location import Location

        loc = Location(name="Двор", description="двор")
        with patch("app.campaign_memory.get_history", return_value=[]):
            subject = main._build_illustration_subject(
                self._session(location=loc), 1, "дракон над воротами",
            )
        self.assertTrue(subject.startswith("дракон над воротами"))


class IllustrationHandlerTests(unittest.TestCase):
    def test_scene_handler_generates_and_sends_image(self):
        from world.location import Location

        session = SimpleNamespace(
            current_location=Location(
                name="Сарай",
                description="Старый сарай у кладбища.",
                items_available=["тыквы", "сено"],
            ),
            combat_state=None,
            characters={},
            npcs={},
        )
        service = SimpleNamespace(
            _load_or_create_session=lambda _peer_id: session,
        )
        with (
            patch("app.realm_service.get_service", return_value=service),
            patch("app.campaign_memory.get_history", return_value=[]),
            patch(
                "app.illustrations.generate_illustration",
                return_value={"provider": "fallback", "path": ""},
            ) as generate,
            patch(
                "app.illustrations.render_local_png",
                return_value=b"image-bytes",
            ) as render,
            patch.object(main, "send_photo") as send_photo,
        ):
            main.handle_illustration_command(2000000002, "чучело у люка")

        subject = generate.call_args.args[0]
        self.assertIn("чучело у люка", subject)
        self.assertIn("Сарай", subject)
        render.assert_called_once_with(subject)
        send_photo.assert_called_once_with(
            2000000002, b"image-bytes", "🎨 Сарай (локальная стилизация)"
        )


if __name__ == "__main__":
    unittest.main()
