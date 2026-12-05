from __future__ import annotations

from app import world


def test_new_campaign_hides_old_world_facts_without_deleting_them(tmp_path, monkeypatch):
    db_path = str(tmp_path / "campaign.db")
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

    # Starting another campaign must preserve both older records in storage.
    import sqlite3
    with sqlite3.connect(db_path) as db:
        count = db.execute(
            "SELECT COUNT(*) FROM world_facts WHERE peer_id = 777"
        ).fetchone()[0]
    assert count == 2


def test_new_campaign_history_isolated_but_old_messages_retained(tmp_path, monkeypatch):
    import main

    monkeypatch.setattr(main.characters, "DB_PATH", str(tmp_path / "messages.db"))
    main.save_history(9001, "user", "Старая сцена")
    assert main.get_history(9001) == [("user", "Старая сцена")]

    main.start_new_history_epoch(9001)
    assert main.get_history(9001) == []

    main.save_history(9001, "user", "Начинаем новое приключение")
    assert main.get_history(9001) == [("user", "Начинаем новое приключение")]


def test_new_adventure_intent_requires_explicit_new_campaign_phrase():
    import main

    assert main.is_new_adventure_request("новое приключение: город у моря")
    assert main.is_new_adventure_request("Начинаем новую кампанию по D&D 2024")
    assert not main.is_new_adventure_request("Осматриваю таверну")
    assert not main.is_new_adventure_request("Продолжаем наше приключение")


def test_free_text_attack_resolves_only_a_unique_enemy():
    from main import resolve_free_text_attack_target

    assert resolve_free_text_attack_target("Я атакую гоблина", ["Гоблин"]) == (
        "resolved", "Гоблин"
    )
    assert resolve_free_text_attack_target(
        "Я атакую гоблина", ["Гоблин-разведчик", "Гоблин-лучник"]
    )[0] == "ambiguous"


def test_free_text_attack_does_not_infer_target_when_multiple_enemies():
    from main import resolve_free_text_attack_target

    assert resolve_free_text_attack_target(
        "Я атакую его", ["Гоблин", "Орк"]
    ) == ("ambiguous", None)


def test_negated_attack_is_not_treated_as_combat_action():
    from main import resolve_free_text_attack_target

    assert resolve_free_text_attack_target(
        "Я не атакую гоблина", ["Гоблин"]
    ) == ("not_attack", None)


def test_negated_attack_intentions_are_not_intercepted_as_combat():
    from main import _is_negated_free_text_attack, handle_free_text_combat_action

    for message in (
        "Я не хочу атаковать гоблина",
        "Я не буду атаковать гоблина",
        "Я не собираюсь стрелять в орка",
        "Я не стану наносить удар по стражнику",
    ):
        with __import__("unittest").TestCase().subTest(message=message):
            assert _is_negated_free_text_attack(message)
            assert handle_free_text_combat_action(1, 2, message) is False


def test_positive_natural_language_attack_is_not_marked_as_negated():
    from main import _is_negated_free_text_attack

    assert not _is_negated_free_text_attack("Я хочу атаковать гоблина")
    assert not _is_negated_free_text_attack("Я стреляю в орка")
