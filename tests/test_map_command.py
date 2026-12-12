from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import main


# The festival artwork lives under the Git-ignored ``data/`` directory, so it
# is absent from a fresh clone.
_FESTIVAL_TOWN_MAP = Path("data/adventures/pumpkin_festival/town_map_orig.jpeg")


class CampaignMapCommandTests(unittest.TestCase):
    @unittest.skipUnless(
        _FESTIVAL_TOWN_MAP.is_file(),
        f"{_FESTIVAL_TOWN_MAP} is local campaign data, not tracked in Git.",
    )
    def test_pumpkin_festival_sends_existing_town_map_image(self):
        session = SimpleNamespace(
            campaign=SimpleNamespace(name="Фестиваль Последней Тыквы"),
            current_location=SimpleNamespace(name="Тыквенный Холлоу"),
        )
        service = SimpleNamespace(
            _load_or_create_session=lambda _peer_id: session,
        )
        image_path = Path("data/adventures/pumpkin_festival/town_map_orig.jpeg")

        with (
            patch("app.realm_service.get_service", return_value=service),
            patch.object(
                main, "_campaign_locations", return_value=([], "Тыквенный Холлоу")
            ),
            patch.object(main, "send_photo") as send_photo,
            patch("app.map_image.render_campaign_map") as render_map,
        ):
            result = main._send_campaign_map(2000000002)

        self.assertEqual(result, "Тыквенный Холлоу")
        send_photo.assert_called_once_with(
            2000000002,
            image_path.read_bytes(),
            "🗺️ Карта: Тыквенный Холлоу",
        )
        render_map.assert_not_called()

    def test_shed_uses_campaign_map_not_city_or_tavern_map(self):
        session = SimpleNamespace(
            campaign=SimpleNamespace(name="Фестиваль Последней Тыквы"),
            current_location=SimpleNamespace(name="Сарай"),
        )
        service = SimpleNamespace(
            _load_or_create_session=lambda _peer_id: session,
        )
        nodes = [SimpleNamespace(name="Сарай", connections=["Тыквенный Холлоу"])]

        with (
            patch("app.realm_service.get_service", return_value=service),
            patch.object(main, "_campaign_locations", return_value=(nodes, "Сарай")),
            patch(
                "app.map_image.render_campaign_map",
                return_value=b"shed-campaign-map",
            ) as render_map,
            patch.object(main, "send_photo") as send_photo,
        ):
            result = main._send_campaign_map(2000000002)

        self.assertEqual(result, "Сарай")
        render_map.assert_called_once_with(nodes, "Сарай")
        send_photo.assert_called_once_with(
            2000000002, b"shed-campaign-map", ""
        )

    def test_other_campaigns_keep_dynamic_map_rendering(self):
        session = SimpleNamespace(
            campaign=SimpleNamespace(name="Другая кампания"),
        )
        service = SimpleNamespace(
            _load_or_create_session=lambda _peer_id: session,
        )
        nodes = [SimpleNamespace(name="Город", connections=[])]

        with (
            patch("app.realm_service.get_service", return_value=service),
            patch.object(main, "_campaign_locations", return_value=(nodes, "Город")),
            patch(
                "app.map_image.render_campaign_map",
                return_value=b"dynamic-map",
            ) as render_map,
            patch.object(main, "send_photo") as send_photo,
        ):
            result = main._send_campaign_map(2000000002)

        self.assertEqual(result, "Город")
        render_map.assert_called_once_with(nodes, "Город")
        send_photo.assert_called_once_with(2000000002, b"dynamic-map", "")


if __name__ == "__main__":
    unittest.main()
