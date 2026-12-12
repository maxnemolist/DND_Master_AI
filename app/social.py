"""Социальные проверки против отношения NPC.

За столом мастер не назначает убеждению одну и ту же сложность: уговорить
дружелюбного трактирщика проще, чем враждебного стражника. В DMG это
таблица отношения (hostile / indifferent / friendly), и исход проверки
меняет само отношение — именно так растёт социальная игра.

Модуль добавляет два недостающих звена к существующему детектору проверок
(:mod:`app.checks`):

* сложность социальной проверки сдвигается по отношению конкретного NPC
  (и затем снимается на канонную шкалу 5/8/10/12/15/18);
* результат броска механически меняет отношение этого NPC — успех
  убеждения сближает, пойманный обман отталкивает, а запугивание
  работает, но портит отношения (классический размен за столом).

Никаких обращений к модели: отношение берётся из уже сохранённых данных
кампании, NPC определяется по имени в реплике игрока.
"""
from __future__ import annotations

import logging

from engine.skill_check import snap_dc_to_tier

logger = logging.getLogger(__name__)

SOCIAL_SKILLS: frozenset[str] = frozenset({
    "убеждение", "обман", "запугивание", "выступление",
})

# Сдвиг сложности по отношению NPC (DMG: шкала отношения собеседника).
DISPOSITION_DC_SHIFT: dict[str, int] = {
    "hostile": 5,
    "unfriendly": 3,
    "neutral": 0,
    "friendly": -3,
    "allied": -5,
}

# Изменение отношения за исход социальной проверки.
# Запугивание добивается своего, но отношение портит в любом случае —
# это осознанный размен, а не бесплатный успех.
RELATIONSHIP_DELTA: dict[str, tuple[int, int]] = {
    # навык: (успех, провал)
    "убеждение": (8, -3),
    "обман": (4, -10),
    "запугивание": (-4, -8),
    "выступление": (6, -2),
}


def is_social_skill(skill_key: str | None) -> bool:
    return str(skill_key or "") in SOCIAL_SKILLS


def attitude_dc(base_dc: int, disposition: str | None) -> int:
    """Сложность социальной проверки с поправкой на отношение NPC."""
    shift = DISPOSITION_DC_SHIFT.get(str(disposition or "neutral"), 0)
    return snap_dc_to_tier(int(base_dc) + shift)


def relationship_delta(skill_key: str, success: bool) -> int:
    """Насколько изменится отношение NPC после проверки."""
    deltas = RELATIONSHIP_DELTA.get(str(skill_key or ""))
    if deltas is None:
        return 0
    return deltas[0] if success else deltas[1]


def npc_disposition(peer_id: int, user_id: int, npc_name: str) -> str:
    """Отношение NPC к активному персонажу игрока.

    Берётся из сохранённого счёта отношений, а при его отсутствии — из
    расположения NPC в мире кампании. Строгий порядок важен: личная
    история с игроком важнее стартового расположения NPC.
    """
    name = str(npc_name or "").strip()
    if not name:
        return "neutral"
    try:
        from app import characters
        from app.relationships import get_relationship, init_relationships

        init_relationships()
        active = characters.get_active_character(user_id, peer_id=peer_id)
        if active is not None:
            existing = get_relationship(
                int(user_id), int(active["id"]), name, peer_id=peer_id
            )
            if existing is not None and int(existing.get("event_count") or 0) > 0:
                return str(existing["disposition"])
    except Exception:
        logger.debug("Relationship lookup failed for %r", name, exc_info=True)
    world_disposition = _world_disposition(peer_id, name)
    return world_disposition or "neutral"


def _world_disposition(peer_id: int, npc_name: str) -> str | None:
    """Расположение NPC из кампании (без создания сессии и кампании)."""
    for npc in scene_npcs(peer_id):
        if str(getattr(npc, "name", "")) == npc_name:
            disposition = getattr(npc, "disposition", None)
            return str(getattr(disposition, "value", disposition) or "") or None
    return None


def scene_npcs(peer_id: int) -> list:
    """NPC текущей сцены — только для уже привязанной кампании.

    Сессия не создаётся: загрузка сцены для беседы без кампании создала
    бы пустышку-кампанию (см. ``_combat_keyboard_rows`` в ``main``).
    """
    try:
        from app.campaign_memory import current_campaign_id

        if not current_campaign_id(int(peer_id)):
            return []
        from app.realm_service import get_service

        session = get_service()._load_or_create_session(int(peer_id))
        location = getattr(session, "current_location", None)
        present = set(getattr(location, "npcs_present", []) or [])
        npcs = getattr(session, "npcs", None) or {}
        if present:
            return [npc for name, npc in npcs.items() if name in present]
        return list(npcs.values())
    except Exception:
        logger.debug("Scene NPC lookup failed peer=%s", peer_id, exc_info=True)
        return []


def social_target(peer_id: int, player_message: str) -> str | None:
    """Имя NPC сцены, названного игроком в этой реплике.

    Сопоставление идёт по корню слова, поэтому «уговариваю Эдду» находит
    «Эдду». Если в реплике названо несколько присутствующих NPC, цель
    считается неоднозначной и социальная поправка не применяется.
    """
    message = str(player_message or "")
    if not message.strip():
        return None
    from app.quest_progress import significant_words, target_matches

    words = significant_words(message)
    if not words:
        return None
    matched: list[str] = []
    for npc in scene_npcs(peer_id):
        name = str(getattr(npc, "name", "") or "").strip()
        if not name:
            continue
        if any(target_matches(name, word) for word in words):
            matched.append(name)
    if len(matched) == 1:
        return matched[0]
    return None


def apply_social_outcome(
    *,
    peer_id: int,
    user_id: int,
    npc_name: str,
    skill_key: str,
    success: bool,
) -> str:
    """Применить исход социальной проверки к отношению NPC.

    Возвращает строку для чата («Эдда: отношение +8 → дружелюбно») либо
    пустую строку, если применить изменение не удалось.
    """
    delta = relationship_delta(skill_key, success)
    if not delta or not str(npc_name or "").strip():
        return ""
    try:
        from app import characters
        from app.relationships import adjust_relationship, init_relationships

        active = characters.get_active_character(user_id, peer_id=peer_id)
        if active is None:
            return ""
        init_relationships()
        updated = adjust_relationship(
            int(user_id), int(active["id"]), str(npc_name), delta,
            reason=f"{skill_key}: {'успех' if success else 'провал'}",
            peer_id=peer_id,
        )
    except Exception:
        logger.warning(
            "Social outcome not applied npc=%r skill=%r", npc_name, skill_key,
            exc_info=True,
        )
        return ""
    return (
        f"🤝 {updated['npc_name']}: отношение {delta:+d} → "
        f"{updated['score']:+d} ({updated['label']})."
    )


def describe_attitude(disposition: str | None) -> str:
    """Русское название отношения для текста проверки."""
    labels = {
        "hostile": "враждебно",
        "unfriendly": "недоброжелательно",
        "neutral": "нейтрально",
        "friendly": "дружелюбно",
        "allied": "союзник",
    }
    return labels.get(str(disposition or "neutral"), "нейтрально")
