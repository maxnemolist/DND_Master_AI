from __future__ import annotations

import main
import admin_server


PEER_ID = 2_000_000_123
ADMIN_ID = 12345
CAMPAIGN = {
    "id": "campaign-1",
    "name": "Пепел и Корона",
    "status": "active",
    "current_location": "Пограничная крепость",
    "location_count": 28,
    "npc_count": 64,
    "vk_peer_id": None,
}


def _reset_pending():
    main._pending_campaign_switches.clear()


def test_vk_conversation_admin_uses_vk_member_roles(monkeypatch):
    monkeypatch.setattr(
        main,
        "vk_api",
        lambda method, **params: {
            "items": [
                {"member_id": ADMIN_ID, "is_admin": True},
                {"member_id": ADMIN_ID + 1, "is_admin": False},
            ]
        },
    )

    assert main.is_vk_conversation_admin(PEER_ID, ADMIN_ID)
    assert not main.is_vk_conversation_admin(PEER_ID, ADMIN_ID + 1)
    assert not main.is_vk_conversation_admin(ADMIN_ID, ADMIN_ID)


def test_vk_campaign_admin_allowlist_is_fallback(monkeypatch):
    monkeypatch.setenv("VK_CAMPAIGN_ADMIN_IDS", f"777,{ADMIN_ID}")
    monkeypatch.setattr(
        main,
        "vk_api",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("VK API unavailable")),
    )

    assert main.is_vk_conversation_admin(PEER_ID, ADMIN_ID)


def test_campaign_switch_requires_confirmation_and_reuses_binding_helper(monkeypatch):
    _reset_pending()
    monkeypatch.setattr(main, "is_vk_conversation_admin", lambda peer, user: True)
    monkeypatch.setattr(admin_server, "list_campaigns", lambda: [dict(CAMPAIGN)])
    bound = []
    monkeypatch.setattr(
        admin_server,
        "bind_campaign_to_peer",
        lambda campaign_id, peer_id: bound.append((campaign_id, peer_id)) or {
            "ok": True,
            "campaign_id": campaign_id,
            "campaign_name": CAMPAIGN["name"],
            "peer_id": peer_id,
            "context_reset": True,
        },
    )
    messages = []
    monkeypatch.setattr(main, "send_message", lambda peer, message, keyboard=None: messages.append(message))

    main.handle_campaign_command(ADMIN_ID, PEER_ID, "/кампания выбрать 1")
    assert not bound
    assert "Подключить" in messages[-1]
    assert PEER_ID in main._pending_campaign_switches

    main.handle_campaign_command(ADMIN_ID, PEER_ID, "/кампания подтвердить")
    assert bound == [("campaign-1", PEER_ID)]
    assert "подключена" in messages[-1]
    assert PEER_ID not in main._pending_campaign_switches
    _reset_pending()


def test_campaign_bound_to_another_peer_cannot_be_stolen(monkeypatch):
    _reset_pending()
    monkeypatch.setattr(main, "is_vk_conversation_admin", lambda peer, user: True)
    campaign = dict(CAMPAIGN, vk_peer_id=PEER_ID + 1)
    monkeypatch.setattr(admin_server, "list_campaigns", lambda: [campaign])
    messages = []
    monkeypatch.setattr(main, "send_message", lambda peer, message, keyboard=None: messages.append(message))

    main.handle_campaign_command(ADMIN_ID, PEER_ID, "/кампания выбрать 1")

    assert PEER_ID not in main._pending_campaign_switches
    assert "уже подключена к другой беседе" in messages[-1]
    _reset_pending()


def test_only_the_admin_who_started_switch_can_confirm(monkeypatch):
    _reset_pending()
    monkeypatch.setattr(main, "is_vk_conversation_admin", lambda peer, user: True)
    monkeypatch.setattr(admin_server, "list_campaigns", lambda: [dict(CAMPAIGN)])
    bound = []
    monkeypatch.setattr(
        admin_server,
        "bind_campaign_to_peer",
        lambda *args: bound.append(args),
    )
    messages = []
    monkeypatch.setattr(main, "send_message", lambda peer, message, keyboard=None: messages.append(message))

    main.handle_campaign_command(ADMIN_ID, PEER_ID, "/кампания выбрать 1")
    main.handle_campaign_command(ADMIN_ID + 1, PEER_ID, "/кампания подтвердить")

    assert not bound
    assert "Нет ожидающего выбора кампании от тебя" in messages[-1]
    _reset_pending()


def test_campaign_command_lists_campaigns_without_admin_mutation(monkeypatch):
    _reset_pending()
    monkeypatch.setattr(admin_server, "list_campaigns", lambda: [dict(CAMPAIGN)])
    messages = []
    monkeypatch.setattr(main, "send_message", lambda peer, message, keyboard=None: messages.append(message))

    main.handle_campaign_command(ADMIN_ID + 1, PEER_ID, "/кампания")

    assert "Пепел и Корона" in messages[-1]
    assert "28 локац." in messages[-1]
    assert not main._pending_campaign_switches
    _reset_pending()
