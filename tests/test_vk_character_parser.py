from __future__ import annotations

import pytest

from app import characters, world, party
from app.checks import infer_skill_check, resolve_ability_check


MAGNUS_FIELDS = {
    "text_1imkp": "Магнус",
    "text_2qgox": "Солдат",
    "text_3bfkv": "Гифф",
    "text_4deth": "7",
    "text_6agjh": "19",
    "text_9efgi": "81",
    "text_16wgea": "13",
    "text_23ewgq": "20",
    "text_24rqar": "10",
    "text_25blbj": "11",
    "text_26ccgh": "12",
    "text_27jhio": "8",
    "text_28owjh": "17",
    "text_427aebp": "+3",
    "text_2qgox_class": "Воин",
    "text_3bfkv_subclass": "Мастер боя",
    "text_64odvk": "+0",
}


def test_magnus_sheet_fields_map_hp_and_ac_correctly():
    parsed = characters.parse_character({"fields": MAGNUS_FIELDS, "text": "", "sha256": "abc"})

    assert parsed["name"] == "Магнус"
    assert parsed["race"] == "Гифф"
    assert parsed["class"] == "Воин"
    assert parsed["subclass"] == "Мастер боя"
    assert parsed["level"] == "7"
    assert parsed["hp"] == "19"
    assert parsed["max_hp"] == "81"
    assert parsed["armor_class"] == "13"
    assert parsed["proficiency_bonus"] == "+3"
    assert parsed["strength"] == "20"
    assert characters.validate_character_import(parsed)[0] is True


def test_incomplete_or_unrecognized_sheet_is_not_valid():
    parsed = characters.parse_character({"fields": {}, "text": "", "sha256": "empty"})
    valid, message = characters.validate_character_import(parsed)

    assert valid is False
    assert "имя персонажа" in message
    assert "класс персонажа" in message
    assert "Ничего не сохранено" in message


def test_legacy_card_uses_original_ac_field_and_max_hp():
    character = {
        "id": 2,
        "name": "Магнус",
        "data": {
            "race": "Гифф",
            "level": "7",
            "hp": "19",
            "max_hp": "",
            "armor_class": "81",
            "fields": {
                "text_9efgi": "81",
                "text_16wgea": "13",
                "text_2qgox_class": "Воин",
            },
        },
    }

    state = characters.get_game_state(character)
    card = characters.format_character(character)

    assert state["current_hp"] == 19
    assert state["max_hp"] == 81
    assert "Хиты: 19/81" in card
    assert "Класс защиты: 13" in card


def test_hp_commands_and_party_roster_use_live_hp_and_correct_ac(tmp_path, monkeypatch):
    db_path = str(tmp_path / "campaign.db")
    monkeypatch.setattr(characters, "DB_PATH", db_path)
    monkeypatch.setattr(party, "DB_PATH", db_path)
    characters.init_characters()
    characters.init_active_characters()
    party.init_party()

    parsed = characters.parse_character({
        "fields": MAGNUS_FIELDS,
        "text": "",
        "sha256": "magnus-test",
    })
    character_id, _ = characters.save_character(101, parsed)
    assert character_id is not None
    assert characters.select_character(101, character_id)

    ok, message = characters.set_current_hp(101, character_id, 12)
    assert ok is True
    assert "12/81" in message

    active = characters.get_active_character(101)
    assert active["data"]["game_state"]["current_hp"] == 12
    card = characters.format_character({
        "id": character_id,
        "name": active["name"],
        "data": active["data"],
    })
    assert "Хиты: 12/81" in card
    assert "Класс защиты: 13" in card

    party.register_member(501, 101)
    context = party.format_party_context(501)
    assert "HP 12/81" in context
    assert "КЗ 13" in context


def test_pending_character_imports_are_isolated_by_vk_user(tmp_path, monkeypatch):
    db_path = str(tmp_path / "campaign.db")
    monkeypatch.setattr(characters, "DB_PATH", db_path)
    characters.init_characters()

    characters.save_pending(101, {"name": "Магнус"})
    characters.save_pending(202, {"name": "Лара"})

    assert characters.get_pending(101)["name"] == "Магнус"
    assert characters.get_pending(202)["name"] == "Лара"


def test_skill_inference_handles_more_than_perception_and_survival():
    assert infer_skill_check("Я крадусь мимо стражника").skill_key == "скрытность"
    assert infer_skill_check("Пытаюсь запугать стражника").skill_key == "запугивание"
    assert infer_skill_check("Ищу следы возле ворот").skill_key == "выживание"


@pytest.mark.parametrize(
    ("die", "bonus", "dc", "expected_total", "expected_success"),
    [
        (1, 8, 10, 9, False),
        (20, -1, 20, 19, False),
        (20, 0, 20, 20, True),
        (12, 3, 15, 15, True),
    ],
)
def test_dnd_2024_ability_check_has_no_automatic_nat_one_or_twenty(
    die, bonus, dc, expected_total, expected_success
):
    assert resolve_ability_check(die, bonus, dc) == (expected_total, expected_success)


@pytest.mark.parametrize("die,bonus,dc", [(0, 0, 10), (21, 0, 10), (10, 0, 0), (10, 0, 31)])
def test_ability_check_rejects_out_of_range_values(die, bonus, dc):
    with pytest.raises(ValueError):
        resolve_ability_check(die, bonus, dc)


def test_new_campaign_world_journal_starts_after_old_facts(tmp_path, monkeypatch):
    db_path = str(tmp_path / "world.db")
    monkeypatch.setattr(world, "DB_PATH", db_path)
    world.init_world_facts()

    world.add_world_fact("место", "Старая крепость", 777)
    assert "Старая крепость" in world.get_world_facts(777)

    world.start_new_campaign_facts(777)
    assert "Старая крепость" not in world.get_world_facts(777)

    world.add_world_fact("место", "Пограничная таверна", 777)
    facts = world.get_world_facts(777)
    assert "Пограничная таверна" in facts
    assert "Старая крепость" not in facts
