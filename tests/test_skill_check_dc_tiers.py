"""Tests for the canonical skill-check DC scale (5/8/10/12/15/18).

System-assigned DCs must come from the scale instead of always
showing a flat 15 (VK path) or arbitrary off-scale values
(contested pipeline path). Explicit caller/DM DCs still win.
"""

import unittest

from engine.character import Skill
from engine.skill_check import (
    DC_TIERS,
    DEFAULT_SKILL_DC,
    compute_skill_check_dc,
    snap_dc_to_tier,
)


class DcTierScaleTests(unittest.TestCase):
    def test_scale_is_the_six_requested_tiers(self):
        self.assertEqual(DC_TIERS, (5, 8, 10, 12, 15, 18))

    def test_default_is_moderate_12(self):
        self.assertEqual(DEFAULT_SKILL_DC, 12)
        self.assertEqual(
            compute_skill_check_dc(text="anything", skill=Skill.ATHLETICS),
            12,
        )

    def test_snap_picks_nearest_tier_and_clamps(self):
        cases = {
            -3: 5,
            1: 5,
            5: 5,
            6: 5,
            7: 8,
            9: 10,  # midpoint tie: higher tier wins
            11: 12,  # midpoint tie: higher tier wins
            13: 12,
            14: 15,
            16: 15,
            17: 18,
            25: 18,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(snap_dc_to_tier(raw), expected)

    def test_uncontested_dc_is_on_scale_for_every_skill(self):
        for skill in Skill:
            with self.subTest(skill=skill):
                dc = compute_skill_check_dc(text="", skill=skill)
                self.assertIn(dc, DC_TIERS)


if __name__ == "__main__":
    unittest.main()
