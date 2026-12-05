"""Regression tests for the supported D&D character sheet variants."""

import unittest

from app.characters import format_character, get_skill_bonus, parse_character


class CharacterPDFVariantTests(unittest.TestCase):
    def test_semantic_acroform_fields(self):
        parsed = parse_character({
            "sha256": "semantic",
            "text": "",
            "fields": {
                "Имя персонажа": "Магнус",
                "fill_49": "Воин (Мастер боя) 7",
                "fill_1": "Солдат",
                "fill_2": "Гифф",
                "КЗ": "19",
                "МАКС,ХП": "81",
                "Иниц": "+1",
                "Скорость": "30 фт",
                "БМ": "+3",
                "СиЛ": "20",
                "ЛоВ": "12",
                "ТлС": "17",
                "ИнТ": "10",
                "МуД": "11",
                "ХаР": "8",
                "знч.Атл": "+8",
                "знч.Вос": "+3",
                "атака1": "Боевой молот (1 р.)",
                "БАБ1": "+8",
                "Урон1": "1к8+5 дроб.",
            },
            "pages": [],
        })
        self.assertEqual(parsed["name"], "Магнус")
        self.assertEqual(parsed["class"], "Воин")
        self.assertEqual(parsed["subclass"], "Мастер боя")
        self.assertEqual(parsed["level"], "7")
        self.assertEqual(parsed["background"], "Солдат")
        self.assertEqual(parsed["race"], "Гифф")
        self.assertEqual(parsed["armor_class"], "19")
        self.assertEqual(parsed["max_hp"], "81")
        self.assertEqual(parsed["hp"], "81")
        self.assertEqual(parsed["skills"]["атлетика"], "+8")
        self.assertEqual(parsed["skills"]["восприятие"], "+3")
        self.assertEqual(parsed["attacks"][0]["attack_bonus"], "+8")

    def test_legacy_generated_widget_ids(self):
        parsed = parse_character({
            "sha256": "legacy",
            "text": "",
            "fields": {
                "text_1imkp": "Магнус",
                "text_2qgox": "Солдат",
                "text_3bfkv": "Гифф",
                "text_4deth": "7",
                "text_6agjh": "19",
                "text_9efgi": "81",
                "text_13wrft": "+1",
                "text_14lvnq": "30 фт",
                "text_23ewgq": "20",
                "text_26ccgh": "12",
                "text_28owjh": "17",
                "text_24rqar": "10",
                "text_25blbj": "11",
                "text_27jhio": "8",
                "text_61knsn": "+8",
                "text_63uhiv": "+3",
                "text_95mtme": "Боевой молот",
                "text_101ohoi": "+8",
                "text_107qvwl": "1к8+5 дробящий",
            },
            "pages": [],
        })
        self.assertEqual(parsed["armor_class"], "19")
        self.assertEqual(parsed["max_hp"], "81")
        self.assertEqual(parsed["strength"], "20")
        self.assertEqual(parsed["dexterity"], "12")
        self.assertEqual(parsed["skills"]["атлетика"], "+8")
        self.assertEqual(parsed["attacks"][0]["name"], "Боевой молот")

    def test_2024_official_sheet_real_widget_ids_and_multiple_attacks(self):
        # Field names and values are taken from the uploaded 2024 Magnus sheet.
        parsed = parse_character({
            "sha256": "magnus-2024-real-fields",
            "text": "",
            "fields": {
                "text_1imkp": "Магнус",
                "text_2qgox": "Солдат",
                "text_3bfkv": "Гифф",
                "text_4deth": "7",
                "text_6agjh": "19",
                "text_9efgi": "81",
                "text_12kvai": "7к10",
                "text_13wrft": "+1",
                "text_14lvnq": "30 фт",
                "text_16wgea": "13",
                "text_17vpmg": "+5",
                "text_23ewgq": "20",
                "text_24rqar": "10",
                "text_25blbj": "11",
                "text_26ccgh": "12",
                "text_27jhio": "8",
                "text_28owjh": "17",
                "text_60zpuk": "+8",
                "text_61knsn": "+8",
                "text_63uhiv": "+3",
                "text_66djlf": "+3",
                "text_95mtme": "Боевой молот (1 рука)",
                "text_96nzoa": "Боевой молот (2 руки)",
                "text_97iydj": "Мушкет",
                "text_101ohoi": "+8",
                "text_102yibj": "+8",
                "text_103rlae": "+4",
                "text_107qvwl": "1к8+5 дробящий",
                "text_108aybq": "1к10+5 дробящий",
                "text_109slbn": "1к12+1 колющий",
                "text_2qgox_class": "Воин",
                "text_3bfkv_subclass": "Мастер боя",
                "text_427aebp": "+3",
                "text_275cexd": "Нейтрально-добрый",
                "textarea_93szqe": "Боевой стиль\\nВторое дыхание\\nВсплеск действий",
            },
            "pages": [],
        })
        self.assertEqual(parsed["name"], "Магнус")
        self.assertEqual(parsed["class"], "Воин")
        self.assertEqual(parsed["subclass"], "Мастер боя")
        self.assertEqual(parsed["level"], "7")
        self.assertEqual(parsed["armor_class"], "19")
        self.assertEqual(parsed["max_hp"], "81")
        self.assertEqual(parsed["hp"], "81")
        self.assertEqual(parsed["strength"], "20")
        self.assertEqual(parsed["dexterity"], "12")
        self.assertEqual(parsed["constitution"], "17")
        self.assertEqual(parsed["initiative"], "+1")
        self.assertEqual(parsed["speed"], "30 фт")
        self.assertEqual(parsed["proficiency_bonus"], "+3")
        self.assertEqual(len(parsed["attacks"]), 3)
        self.assertEqual(parsed["attacks"][2]["name"], "Мушкет")
        self.assertEqual(parsed["attacks"][2]["damage"], "1к12+1 колющий")
        self.assertIn("Второе дыхание", parsed["features"])

    def test_2024_sheet_hp_and_armor_fields_never_swap(self):
        parsed = parse_character({
            "sha256": "magnus-2024-hp-ac",
            "text": "КД 19\\nТекущие хиты 7\\nМакс. хиты 81",
            "fields": {"text_6agjh": "19", "text_9efgi": "81"},
            "pages": [],
        })
        self.assertEqual(parsed["armor_class"], "19")
        self.assertEqual(parsed["hp"], "7")
        self.assertEqual(parsed["max_hp"], "81")

    def test_flattened_text_sheet_with_spatial_layout(self):
        def w(x, y, text, width=8):
            return {"x0": x, "y0": y, "x1": x + width, "y1": y + 8, "text": text}

        words = [
            w(133, 84, "Никиква", 40),
            w(266, 74, "Монах", 30),
            w(292, 74, "(Уровень", 40),
            w(325, 74, "3)"),
            w(367, 74, "Мудрец", 38),
            w(266, 96, "Грунг", 35),
            w(242, 180, "КД"),
            w(235, 158, "15", 15),
            w(278, 183, "ИНИЦИАТИВА", 60),
            w(284, 158, "+3", 15),
            w(333, 183, "СКОРОСТЬ", 40),
            w(336, 158, "25", 15),
            w(231, 205, "Максимум", 50),
            w(260, 205, "хитов", 30),
            w(285, 202, "0"),
            w(282, 218, "/26", 18),
            w(71, 157, "СИЛА", 25),
            w(76, 195, "8"),
            w(64, 220, "ЛОВКОСТЬ", 44),
            w(74, 258, "17"),
            w(60, 284, "ТЕЛОСЛОЖЕНИЕ", 60),
            w(74, 320, "15"),
            w(62, 346, "ИНТЕЛЛЕКТ", 50),
            w(74, 384, "10"),
            w(63, 410, "МУДРОСТЬ", 45),
            w(74, 447, "14"),
            w(65, 473, "ХАРИЗМА", 45),
            w(74, 510, "10"),
            w(130, 212, "-1"), w(143, 210, "Сила", 20),
            w(129, 223, "+3"), w(143, 223, "Ловкость", 30),
            w(129, 236, "+2"), w(143, 236, "Телосложение", 45),
            w(131, 248, "0"), w(143, 248, "Интеллект", 35),
            w(129, 260, "+2"), w(143, 260, "Мудрость", 30),
            w(131, 272, "0"), w(143, 272, "Харизма", 30),
            w(126, 313, "+5"), w(137, 313, "Акробатика", 45),
            w(126, 337, "-1"), w(137, 337, "Атлетика", 40),
            w(126, 349, "+4"), w(137, 349, "Внимательность", 55),
            w(225, 376, "Посох", 25), w(285, 376, "5"),
            w(317, 376, "1к8+3", 30), w(342, 376, "дроб", 20),
        ]
        parsed = parse_character({
            "sha256": "flat",
            "text": "Никиква\nМонах (Уровень 3)\nМудрец\nГрунг (Зеленый)\nИстинно нейтральный 900\n0\n/26",
            "fields": {},
            "pages": [{"width": 595, "height": 842, "words": words}],
        })
        self.assertEqual(parsed["name"], "Никиква")
        self.assertEqual(parsed["class"], "Монах")
        self.assertEqual(parsed["level"], "3")
        self.assertIn("Грунг", parsed["race"])
        self.assertEqual(parsed["background"], "Мудрец")
        self.assertEqual(parsed["alignment"], "Истинно нейтральный")
        self.assertEqual(parsed["experience"], "900")
        self.assertEqual(parsed["armor_class"], "15")
        self.assertEqual(parsed["hp"], "0")
        self.assertEqual(parsed["max_hp"], "26")
        self.assertEqual(parsed["strength"], "8")
        self.assertEqual(parsed["dexterity"], "17")
        self.assertEqual(parsed["saving_throws"]["сила"], "-1")
        self.assertEqual(parsed["skills"]["акробатика"], "+5")
        self.assertEqual(parsed["attacks"][0]["name"], "Посох")
        self.assertEqual(parsed["attacks"][0]["attack_bonus"], "5")


    def test_hp_parser_ignores_spell_slot_fraction_before_labeled_hp_pair(self):
        parsed = parse_character({
            "sha256": "hp-pair-priority",
            "text": "Магнус\nЯчейки заклинаний 4/4\nХиты 23/81",
            "fields": {},
            "pages": [],
        })
        self.assertEqual(parsed["hp"], "23")
        self.assertEqual(parsed["max_hp"], "81")

    def test_skill_bonus_lookup_uses_normalized_parsed_skills(self):
        character = {
            "data": {
                "skills": {"атлетика": "+8", "восприятие": "+3"},
                "fields": {},
            }
        }
        self.assertEqual(get_skill_bonus(character, "атлетика"), 8)
        self.assertEqual(get_skill_bonus(character, "восприятие"), 3)
        self.assertIsNone(get_skill_bonus(character, "скрытность"))

    def test_skill_bonus_lookup_supports_legacy_and_semantic_fields(self):
        legacy = {"data": {"fields": {"text_61knsn": "+8"}}}
        semantic = {"data": {"fields": {"знч.Атл": "+5"}}}
        self.assertEqual(get_skill_bonus(legacy, "атлетика"), 8)
        self.assertEqual(get_skill_bonus(semantic, "атлетика"), 5)

    def test_character_card_shows_parsed_skills_and_attacks(self):
        parsed = parse_character({
            "sha256": "card",
            "text": "",
            "fields": {},
            "pages": [],
        })
        parsed.update({
            "name": "Никиква", "class": "Монах", "subclass": "",
            "race": "Грунг", "level": "3", "background": "Мудрец",
            "hp": "0", "max_hp": "26", "armor_class": "15",
            "strength": "8", "dexterity": "17", "constitution": "15",
            "intelligence": "10", "wisdom": "14", "charisma": "10",
            "initiative": "+3", "speed": "25", "proficiency_bonus": "+2",
            "passive_perception": "14", "hit_dice": "3к8",
            "languages": "Общий, Грунгский, Сильван",
            "equipment": "Посох, меч",
            "skills": {"акробатика": "+5", "скрытность": "+3"},
            "saving_throws": {"ловкость": "+3"},
            "attacks": [{"name": "Посох", "attack_bonus": "5", "damage": "1к8+3 дроб"}],
            "features": "Поступь ветра",
        })
        card = format_character({"id": 7, "name": "Никиква", "data": parsed})
        self.assertIn("❤️ Хиты: 0/26", card)
        self.assertIn("🛡 КД: 15", card)
        self.assertIn("Акробатика: +5", card)
        self.assertIn("Посох", card)
        self.assertIn("Поступь ветра", card)

    def test_raster_three_column_ability_scores_are_not_mixed(self):
        def w(x, y, text, width=8):
            return {"x0": x, "y0": y, "x1": x + width, "y1": y + 8, "text": text}

        words = [
            w(51, 191, "сил"), w(55, 227, "20"),
            w(115, 191, "лов"), w(120, 227, "12"),
            w(181, 191, "тел"), w(184, 227, "17"),
            w(52, 264, "инт"), w(55, 300, "10"),
            w(116, 264, "муд"), w(120, 300, "11"),
            w(181, 264, "хар"), w(184, 300, "8"),
        ]
        parsed = parse_character({
            "sha256": "raster-abilities",
            "text": "",
            "fields": {},
            "pages": [{"width": 595, "height": 842, "words": words}],
        })
        self.assertEqual(parsed["strength"], "20")
        self.assertEqual(parsed["dexterity"], "12")
        self.assertEqual(parsed["constitution"], "17")
        self.assertEqual(parsed["intelligence"], "10")
        self.assertEqual(parsed["wisdom"], "11")
        self.assertEqual(parsed["charisma"], "8")

    def test_raster_ocr_text_extracts_class_skills_and_attacks(self):
        ocr = """
        Магнус
        Воин (Мастер боя) 7
        РАСА ПРЕДЫСТОРИЯ МИРОВОЗЗРЕНИЕ
        Гифф Солдат Нейтрально-добрый
        19 81 +1 30 +3 13
        КД ТЕК. ХИТЫ МАКС. ХИТЫ ИНИЦИАТИВА СКОРОСТЬ МАСТЕРСТВО
        Акробатика ЛОВ +1 Медицина МУД +0
        Уход за животными МУД +3 Природа ИНТ +0
        Восприятие МУД +3 Выступление ХАР -1
        Боевой молот (1 рука) Универсальное +8 1к8+5 Дробящий
        Мушкет Дальнобойное +4 1к12+1 Колющий
        """
        parsed = parse_character({
            "sha256": "ocr",
            "text": ocr,
            "fields": {},
            "pages": [],
        })
        self.assertEqual(parsed["name"], "Магнус")
        self.assertEqual(parsed["class"], "Воин")
        self.assertEqual(parsed["subclass"], "Мастер боя")
        self.assertEqual(parsed["level"], "7")
        self.assertEqual(parsed["race"], "Гифф")
        self.assertEqual(parsed["background"], "Солдат")
        self.assertEqual(parsed["alignment"], "Нейтрально-добрый")
        self.assertEqual(parsed["armor_class"], "19")
        self.assertEqual(parsed["max_hp"], "81")
        self.assertEqual(parsed["skills"]["акробатика"], "+1")
        self.assertEqual(parsed["skills"]["восприятие"], "+3")
        self.assertGreaterEqual(len(parsed["attacks"]), 2)


    def test_text_parser_reads_skill_bonus_before_skill_name(self):
        parsed = parse_character({
            "sha256": "reverse-skill-order",
            "text": "Навыки\\n+5 Акробатика\\n+3 Восприятие\\n-1 Атлетика",
            "fields": {},
            "pages": [],
        })
        self.assertEqual(parsed["skills"]["акробатика"], "+5")
        self.assertEqual(parsed["skills"]["восприятие"], "+3")
        self.assertEqual(parsed["skills"]["атлетика"], "-1")

    def test_text_parser_reads_saving_throws_in_labeled_section(self):
        parsed = parse_character({
            "sha256": "text-saves-section",
            "text": (
                "Характеристики\\nСила 18\\nЛовкость 12\\n"
                "Спасброски\\nСила +7\\nЛовкость +1\\n"
                "Мудрость +4\\nНавыки\\nАкробатика +5"
            ),
            "fields": {},
            "pages": [],
        })
        self.assertEqual(parsed["saving_throws"]["сила"], "+7")
        self.assertEqual(parsed["saving_throws"]["ловкость"], "+1")
        self.assertEqual(parsed["saving_throws"]["мудрость"], "+4")
        self.assertNotIn("интеллект", parsed["saving_throws"])

    def test_text_parser_does_not_treat_ability_scores_as_saving_throws(self):
        parsed = parse_character({
            "sha256": "no-fake-saves",
            "text": "Сила 18\\nЛовкость 14\\nТелосложение 16",
            "fields": {},
            "pages": [],
        })
        self.assertEqual(parsed["saving_throws"], {})


if __name__ == "__main__":
    unittest.main()
