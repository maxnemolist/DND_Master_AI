from __future__ import annotations

from main import (
    combat_not_available_response,
    is_combat_action_request,
    is_new_adventure_request,
    get_history,
    save_history,
    start_new_history_epoch,
)


def test_opening_prompt_from_user_starts_new_adventure():
    assert is_new_adventure_request(
        "Начинаем новое приключение по D&D 2024. Мы находимся в пограничном городе."
    )
    assert is_new_adventure_request("новое приключение: таверна у ворот")
    assert not is_new_adventure_request("Осматриваю таверну.")


def test_combat_intent_is_recognized_before_free_form_llm():
    assert is_combat_action_request("Я атакую гоблина.")
    assert is_combat_action_request("Хочу атаковать бандита.")
    assert is_combat_action_request("Начинаю атаку по гоблину.")
    assert is_combat_action_request("Гоблин атакует меня.")
    assert is_combat_action_request("На нас напали!")
    assert not is_combat_action_request("Я осматриваю таверну.")


def test_unavailable_vk_combat_does_not_claim_a_hit():
    response = combat_not_available_response().lower()
    assert "ничего не засчитано" in response
    assert "не буду выдумывать попадание" in response


def test_new_campaign_history_does_not_include_previous_campaign(tmp_path, monkeypatch):
    monkeypatch.setattr("main.characters.DB_PATH", str(tmp_path / "campaign.db"))

    save_history(9001, "user", "Старая сцена")
    assert get_history(9001) == [("user", "Старая сцена")]

    start_new_history_epoch(9001)
    assert get_history(9001) == []

    save_history(9001, "user", "Начинаем новое приключение")
    assert get_history(9001) == [("user", "Начинаем новое приключение")]
