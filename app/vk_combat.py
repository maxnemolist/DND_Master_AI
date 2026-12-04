"""VK combat adapter built on RealmAI's existing combat engine.

VK uses text commands instead of Discord buttons. Players supply physical d20
and weapon-damage results; the engine applies modifiers, HP, conditions,
initiative, NPC turns, death saves and encounter finalisation.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from app import characters, party
from app.characters import DB_PATH
from engine.character import (
    AbilityScores,
    Character,
    CharacterClass,
    Race,
    Size,
    compute_proficiency_bonus,
)
from engine.character.classes import CLASS_HIT_DIE, CLASS_SAVING_THROWS
from engine.combat import (
    CombatEndReason,
    CombatSide,
    CombatState,
    advance_turn,
    attack_damage_dice,
    attack_requires_two_d20,
    check_combat_end,
    consume_action,
    get_current_combatant,
    record_combat_event,
    resolve_attack,
    resolve_attack_with_rolls,
    start_combat as engine_start_combat,
)
from bot.combat_entry import enter_combat
from engine.combat_trigger import (
    CombatTrigger,
    CombatTriggerKind,
    InitiativeSide,
)
from engine.conditions import ActiveCondition, ConditionType
from engine.dice import parse_dice
from engine.inventory import (
    ITEM_CATALOG,
    EquipmentSlot,
    Weapon,
    add_item,
    create_inventory,
    default_weapon_for_class,
    equip_item,
)
from engine.spells import create_spellcaster_state
from engine.npc_ai.scripted import decide_action_for, execute_action_plan
from bot.combat_end import finalize_combat
from bot.persistence import persist_session
from world.npc import NPCDisposition

_PENDING_TABLE = "vk_combat_pending"

_RACE_ALIASES = {
    "human": Race.HUMAN, "человек": Race.HUMAN,
    "elf": Race.ELF, "эльф": Race.ELF, "эльфий": Race.ELF,
    "dwarf": Race.DWARF, "дварф": Race.DWARF, "дворф": Race.DWARF, "карлик": Race.DWARF,
    "halfling": Race.HALFLING, "полурослик": Race.HALFLING,
    "half-orc": Race.HALF_ORC, "полуорк": Race.HALF_ORC,
    "gnome": Race.GNOME, "гном": Race.GNOME,
    "tiefling": Race.TIEFLING, "тифлинг": Race.TIEFLING,
}
_CLASS_ALIASES = {
    "fighter": CharacterClass.FIGHTER, "воин": CharacterClass.FIGHTER, "боец": CharacterClass.FIGHTER,
    "wizard": CharacterClass.WIZARD, "волшебник": CharacterClass.WIZARD, "маг": CharacterClass.WIZARD,
    "rogue": CharacterClass.ROGUE, "плут": CharacterClass.ROGUE, "вор": CharacterClass.ROGUE,
    "cleric": CharacterClass.CLERIC, "жрец": CharacterClass.CLERIC,
    "ranger": CharacterClass.RANGER, "следопыт": CharacterClass.RANGER,
    "barbarian": CharacterClass.BARBARIAN, "варвар": CharacterClass.BARBARIAN,
}


def _db() -> sqlite3.Connection:
    return sqlite3.connect(DB_PATH)


def init_combat_storage() -> None:
    with _db() as db:
        db.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_PENDING_TABLE} (
                peer_id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                stage TEXT NOT NULL,
                payload TEXT NOT NULL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )


def _set_pending(peer_id: int, user_id: int, stage: str, payload: dict[str, Any]) -> None:
    init_combat_storage()
    with _db() as db:
        db.execute(
            f"""
            INSERT INTO {_PENDING_TABLE}(peer_id, user_id, stage, payload)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(peer_id) DO UPDATE SET
                user_id=excluded.user_id,
                stage=excluded.stage,
                payload=excluded.payload,
                updated_at=CURRENT_TIMESTAMP
            """,
            (int(peer_id), int(user_id), stage, json.dumps(payload, ensure_ascii=False)),
        )


def _get_pending(peer_id: int) -> tuple[int, str, dict[str, Any]] | None:
    init_combat_storage()
    with _db() as db:
        row = db.execute(
            f"SELECT user_id, stage, payload FROM {_PENDING_TABLE} WHERE peer_id=?",
            (int(peer_id),),
        ).fetchone()
    if not row:
        return None
    try:
        payload = json.loads(row[2])
    except (TypeError, json.JSONDecodeError):
        _clear_pending(peer_id)
        return None
    return int(row[0]), str(row[1]), payload


def _clear_pending(peer_id: int) -> None:
    with _db() as db:
        db.execute(f"DELETE FROM {_PENDING_TABLE} WHERE peer_id=?", (int(peer_id),))


def _number(value: Any, label: str, minimum: int, maximum: int) -> int:
    match = re.search(r"-?\d+", str(value or ""))
    if not match:
        raise ValueError(f"В листе персонажа не распознано значение: {label}.")
    result = int(match.group(0))
    if not minimum <= result <= maximum:
        raise ValueError(f"Некорректное значение {label}: {result}.")
    return result


def _enum_from_alias(raw: Any, aliases: dict[str, Any], label: str):
    value = str(raw or "").strip().casefold()
    if value in aliases:
        return aliases[value]
    for alias, item in aliases.items():
        if alias in value and len(alias) >= 4:
            return item
    raise ValueError(
        f"Не удалось распознать {label} «{raw}». "
        "Проверь PDF-лист: VK-боевой адаптер поддерживает только классы и расы SRD-движка."
    )


def _build_player_character(member: dict[str, Any]) -> tuple[Character, Any, Any, str]:
    data = member["data"]
    fields = data.get("fields") or {}
    class_raw = fields.get("text_2qgox_class") or data.get("class")
    race = _enum_from_alias(data.get("race"), _RACE_ALIASES, "расу")
    char_class = _enum_from_alias(class_raw, _CLASS_ALIASES, "класс")
    level = _number(data.get("level"), "уровень", 1, 20)
    scores = AbilityScores(
        STR=_number(data.get("strength"), "СИЛ", 1, 30),
        DEX=_number(data.get("dexterity"), "ЛОВ", 1, 30),
        CON=_number(data.get("constitution"), "ТЕЛ", 1, 30),
        INT=_number(data.get("intelligence"), "ИНТ", 1, 30),
        WIS=_number(data.get("wisdom"), "МДР", 1, 30),
        CHA=_number(data.get("charisma"), "ХАР", 1, 30),
    )
    state = characters.get_game_state(member)
    max_hp = int(state.get("max_hp") or data.get("max_hp") or 0)
    current_hp = int(state.get("current_hp") if state.get("current_hp") is not None else 0)
    if max_hp < 1:
        max_hp = _number(data.get("hp"), "максимум ХП", 1, 999)
    if current_hp < 0 or current_hp > max_hp:
        current_hp = max_hp
    ac = _number(data.get("armor_class"), "класс защиты", 1, 40)

    char = Character(
        name=str(member["name"])[:64],
        race=race,
        char_class=char_class,
        level=level,
        ability_scores=scores,
        hp=current_hp,
        max_hp=max_hp,
        ac=ac,
        speed=25 if race in {Race.HALFLING, Race.GNOME} else 30,
        proficiency_bonus=compute_proficiency_bonus(level),
        saving_throw_proficiencies=CLASS_SAVING_THROWS[char_class],
        hit_die=CLASS_HIT_DIE[char_class],
        size=Size.SMALL if race in {Race.HALFLING, Race.GNOME} else Size.MEDIUM,
    )

    inventory = create_inventory()
    equipment_text = str(fields.get("textarea_260nudr") or "").casefold()
    extra_items = state.get("extra_inventory") or []
    equipment_text += " " + " ".join(str(x) for x in extra_items).casefold()
    weapons = [
        item for name, item in ITEM_CATALOG.items()
        if isinstance(item, Weapon) and name.casefold() in equipment_text
    ]
    weapon = max(weapons, key=lambda item: len(item.name)) if weapons else default_weapon_for_class(char_class)
    weapon = weapon.model_copy()
    add_item(inventory, weapon)
    equip_item(inventory, weapon.name, EquipmentSlot.MAIN_HAND)

    spellcaster = create_spellcaster_state(char_class, level)
    return char, inventory, spellcaster, weapon.name


def _service_session(peer_id: int):
    from app.realm_service import get_service

    service = get_service()
    session = service._load_or_create_session(int(peer_id))
    return service, session


def _load_party_into_session(peer_id: int, session) -> tuple[list[dict[str, Any]], dict[int, int]]:
    members = party.get_party(peer_id)
    if not members:
        raise ValueError(
            "В партии нет игроков с выбранными персонажами. Каждый участник должен "
            "загрузить PDF, подтвердить его и выполнить /персонаж выбрать ID."
        )
    duplicate_names: set[str] = set()
    seen: set[str] = set()
    for member in members:
        key = member["name"].casefold()
        if key in seen:
            duplicate_names.add(key)
        seen.add(key)
    if duplicate_names:
        raise ValueError("У персонажей в партии должны быть разные имена.")
    session.characters = {}
    session.inventories = {}
    session.spellcasters = {}
    character_ids: dict[int, int] = {}
    weapon_notes = []
    for member in members:
        char, inventory, spellcaster, weapon_name = _build_player_character(member)
        user_id = int(member["user_id"])
        session.characters[user_id] = char
        session.inventories[user_id] = inventory
        session.spellcasters[user_id] = spellcaster
        character_ids[user_id] = int(member["id"])
        weapon_notes.append(f"{char.name}: {weapon_name}")
    session.vk_character_ids = character_ids
    return members, character_ids


def start_combat(peer_id: int, enemy_names: list[str] | None = None) -> str:
    service, session = _service_session(peer_id)
    if session.combat_state is not None and session.combat_state.is_active:
        raise ValueError("Бой уже идёт. Используй /бой статус.")
    members, _ = _load_party_into_session(peer_id, session)

    available_npcs = {
        npc.name.casefold(): npc
        for npc in session.npcs.values()
        if hasattr(npc, "name") and getattr(npc, "is_alive", True)
    }
    if enemy_names:
        resolved = []
        for requested in enemy_names:
            npc = available_npcs.get(requested.casefold())
            if npc is None:
                raise ValueError(
                    f"В текущем мире не найден противник «{requested}». "
                    "Сначала создай NPC и помести его в текущую локацию."
                )
            resolved.append(npc.name)
        enemy_names = list(dict.fromkeys(resolved))
    else:
        enemy_names = [
            npc.name for npc in session.npcs.values()
            if getattr(npc, "is_alive", True)
            and getattr(npc, "disposition", None) == NPCDisposition.HOSTILE
        ]
    if not enemy_names:
        raise ValueError("Не нашёл противников. Укажи имена: /бой начать Гоблин, Орк.")

    trigger = CombatTrigger(
        kind=CombatTriggerKind.SCRIPTED_BEAT,
        aggressor_name=members[0]["name"],
        enemy_names=enemy_names,
        surprise_side=InitiativeSide.BOTH_READY,
        narrative_hint="Мастер объявил начало боя.",
    )
    built = enter_combat(session, trigger)
    session.combat_state = engine_start_combat(built.combatants, trigger)
    session.combat_state.is_active = True
    zones = list(getattr(session.current_location, "combat_zones", []) or [])
    if zones:
        player_zone = zones[0].name
        enemy_zone = zones[-1].name
        for combatant in session.combat_state.combatants:
            combatant.current_zone = (
                player_zone if combatant.side == CombatSide.PLAYER else enemy_zone
            )
    _persist(service, session, peer_id)
    weapon_line = "\n".join(f"• {x}" for x in _weapon_summary(session))
    return (
        "⚔️ БОЙ НАЧАЛСЯ!\n"
        + _initiative_text(session.combat_state, peer_id)
        + "\nОружие персонажей:\n"
        + weapon_line
        + "\n\nИгрок текущего хода объявляет действие: /бой атака ИМЯ_ПРОТИВНИКА"
    )


def _weapon_summary(session) -> list[str]:
    result = []
    for user_id, char in session.characters.items():
        inv = session.inventories.get(user_id)
        weapon = inv.equipped.get(EquipmentSlot.MAIN_HAND) if inv else None
        result.append(f"{char.name}: {weapon.name if isinstance(weapon, Weapon) else 'без оружия'}")
    return result


def _initiative_text(state: CombatState, peer_id: int) -> str:
    lines = [f"Раунд {state.round_number}. Очередь инициативы:"]
    owner_by_name = {
        item["name"].casefold(): item["user_id"]
        for item in party.get_party(peer_id)
    }
    for index, combatant in enumerate(state.combatants):
        marker = "▶" if index == state.current_turn_index else " "
        side = "игрок" if combatant.side == CombatSide.PLAYER else "противник"
        owner = owner_by_name.get(combatant.name.casefold())
        owner_label = f" — VK ID {owner}" if owner is not None else ""
        lines.append(
            f"{marker} {index + 1}. {combatant.name} ({side}) — "
            f"инициатива {combatant.initiative}, ХП {combatant.character.hp}/"
            f"{combatant.character.max_hp}, КЗ {combatant.character.ac}{owner_label}"
        )
    return "\n".join(lines)


def _persist(service, session, peer_id: int) -> None:
    _sync_player_hp(peer_id, session)
    persist_session(service.db_factory, session)


def _sync_player_hp(peer_id: int, session) -> None:
    # CombatState is stored in the campaign DB. Rebuild the VK ID mapping from
    # the active party every time so HP still syncs after a bot restart.
    members = {
        str(member["name"]).casefold(): member
        for member in party.get_party(peer_id)
    }
    state = session.combat_state
    if state is None:
        return
    for combatant in state.combatants:
        if combatant.side != CombatSide.PLAYER:
            continue
        member = members.get(combatant.name.casefold())
        if member is None:
            continue

        def mutate(data: dict[str, Any], current=combatant.character.hp,
                   maximum=combatant.character.max_hp) -> None:
            game_state = data.setdefault("game_state", {})
            game_state["current_hp"] = max(0, min(int(current), int(maximum)))
            game_state["max_hp"] = int(maximum)

        characters.update_character_data(
            int(member["user_id"]), int(member["id"]), mutate
        )


def _combat_state(peer_id: int):
    service, session = _service_session(peer_id)
    state = session.combat_state
    if state is None or not state.is_active:
        raise ValueError("Сейчас боя нет. Мастер может начать его: /бой начать ИМЯ_NPC.")
    return service, session, state


def _current_player_id(peer_id: int, state: CombatState) -> int | None:
    current = get_current_combatant(state)
    if current.side != CombatSide.PLAYER:
        return None
    for member in party.get_party(peer_id):
        if member["name"].casefold() == current.name.casefold():
            return int(member["user_id"])
    return None


def _require_current_player(peer_id: int, user_id: int, state: CombatState):
    current = get_current_combatant(state)
    owner = _current_player_id(peer_id, state)
    if current.side != CombatSide.PLAYER or owner != int(user_id):
        raise ValueError(f"Сейчас ход персонажа «{current.name}».")
    return current


def prepare_attack(peer_id: int, user_id: int, target_name: str, weapon_name: str | None = None) -> str:
    _, session, state = _combat_state(peer_id)
    attacker = _require_current_player(peer_id, user_id, state)
    pending = _get_pending(peer_id)
    if pending is not None:
        if pending[0] == int(user_id):
            stage_label = "бросок атаки" if pending[1] == "attack" else "бросок урона"
            raise ValueError(
                f"Сначала заверши ожидаемый {stage_label}: "
                "/бросок атака РЕЗУЛЬТАТ или /бросок урон СУММА."
            )
        _clear_pending(peer_id)
    if attacker.action_budget.action_used:
        raise ValueError("Действие уже потрачено в этом ходу.")
    target = next(
        (
            item for item in state.combatants
            if item.name.casefold() == target_name.casefold()
            and item.side == CombatSide.ENEMY and item.is_alive
        ),
        None,
    )
    if target is None:
        raise ValueError(f"Живой противник «{target_name}» не найден в этом бою.")
    equipped = attacker.inventory.equipped.get(EquipmentSlot.MAIN_HAND)
    if weapon_name:
        weapon = next(
            (
                item for item in attacker.inventory.equipped.values()
                if isinstance(item, Weapon) and item.name.casefold() == weapon_name.casefold()
            ),
            None,
        )
    else:
        weapon = equipped if isinstance(equipped, Weapon) else None
    if weapon is None:
        raise ValueError("Подходящее оружие не экипировано. Пока доступно оружие в основной руке.")
    two_rolls = attack_requires_two_d20(attacker, target)
    _set_pending(
        peer_id, user_id, "attack",
        {
            "attacker": attacker.name,
            "target": target.name,
            "weapon": weapon.name,
            "needs_two_rolls": two_rolls,
        },
    )
    dice_hint = "два d20 (преимущество/помеха)" if two_rolls else "один d20"
    return (
        f"{attacker.name} атакует {target.name} оружием {weapon.name}.\n"
        f"Брось {dice_hint} и отправь результат: /бросок атака 15"
        + (" 8" if two_rolls else "")
    )


def process_attack_roll(peer_id: int, user_id: int, rolls: list[int]) -> str:
    pending = _get_pending(peer_id)
    if not pending or pending[0] != int(user_id) or pending[1] != "attack":
        raise ValueError("Нет ожидающего броска атаки для этого игрока.")
    service, session, state = _combat_state(peer_id)
    payload = pending[2]
    attacker = _require_current_player(peer_id, user_id, state)
    if attacker.name != payload["attacker"]:
        raise ValueError("Активный участник боя изменился. Начни действие заново.")
    defender = next(c for c in state.combatants if c.name == payload["target"])
    weapon = next(
        (
            item for item in attacker.inventory.equipped.values()
            if isinstance(item, Weapon) and item.name == payload["weapon"]
        ),
        None,
    )
    if weapon is None:
        raise ValueError("Оружие больше не экипировано.")
    result = resolve_attack_with_rolls(attacker, defender, weapon, rolls)
    if not result.hit:
        consume_action(attacker)
        record_combat_event(
            state,
            f"{attacker.name} промахнулся по {defender.name} ({result.attack_total} против КЗ {result.ac}).",
        )
        _clear_pending(peer_id)
        return _finish_player_turn(
            peer_id, service, session,
            f"❌ Промах! {result.attack_roll} + {result.attack_total - result.attack_roll} "
            f"= {result.attack_total} против КЗ {result.ac}.",
        )

    damage_expr = attack_damage_dice(weapon, result.critical)
    _set_pending(
        peer_id, user_id, "damage",
        {
            **payload,
            "attack_rolls": rolls,
            "critical": result.critical,
            "attack_total": result.attack_total,
            "damage_expr": damage_expr,
        },
    )
    return (
        f"🎯 Попадание по {defender.name}! "
        f"Бросок атаки: {result.attack_total} против КЗ {result.ac}.\n"
        f"Теперь брось урон {damage_expr} и отправь сумму: /бросок урон 6"
    )


def process_damage_roll(peer_id: int, user_id: int, total: int) -> str:
    pending = _get_pending(peer_id)
    if not pending or pending[0] != int(user_id) or pending[1] != "damage":
        raise ValueError("Нет ожидающего броска урона для этого игрока.")
    service, session, state = _combat_state(peer_id)
    payload = pending[2]
    attacker = _require_current_player(peer_id, user_id, state)
    defender = next(
        (c for c in state.combatants if c.name == payload["target"]),
        None,
    )
    weapon = next(
        (
            item for item in attacker.inventory.equipped.values()
            if isinstance(item, Weapon) and item.name == payload["weapon"]
        ),
        None,
    )
    if defender is None or weapon is None:
        _clear_pending(peer_id)
        raise ValueError("Цель или оружие больше недоступны. Начни атаку заново.")
    result = resolve_attack_with_rolls(
        attacker,
        defender,
        weapon,
        [int(x) for x in payload["attack_rolls"]],
        damage_roll_total=int(total),
        state=state,
    )
    consume_action(attacker)
    record_combat_event(
        state,
        f"{attacker.name} нанёс {defender.name} {result.damage} {result.damage_type.value} урона.",
    )
    _clear_pending(peer_id)
    return _finish_player_turn(
        peer_id,
        service,
        session,
        f"⚔️ {attacker.name} наносит {defender.name} {result.damage} "
        f"{result.damage_type.value} урона. Осталось ХП: {defender.character.hp}/{defender.character.max_hp}.",
    )


def defend(peer_id: int, user_id: int) -> str:
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    if actor.action_budget.action_used:
        raise ValueError("Действие уже потрачено в этом ходу.")
    from engine.conditions import apply_condition

    consume_action(actor)
    apply_condition(
        actor.conditions,
        ActiveCondition(condition_type=ConditionType.DODGING, source="vk_combat_defend"),
    )
    record_combat_event(state, f"{actor.name} уклоняется от атак.")
    return _finish_player_turn(
        peer_id, service, session,
        f"🛡 {actor.name} принимает защитную стойку. До следующего хода атаки по нему получают помеху.",
    )


def end_combat(peer_id: int, forced: bool = False) -> str:
    service, session = _service_session(peer_id)
    state = session.combat_state
    if state is None or not state.is_active:
        raise ValueError("Активного боя нет.")
    if forced:
        state.end_reason = CombatEndReason.TRUCE
    else:
        state.end_reason = check_combat_end(state) or CombatEndReason.TRUCE
    summary = finalize_combat(session, state.end_reason)
    _clear_pending(peer_id)
    _persist(service, session, peer_id)
    return (
        "🏁 Бой завершён.\n"
        f"Раундов: {summary.rounds_taken}. "
        f"Опыт каждому выжившему: {summary.xp_earned}."
    )


def combat_status(peer_id: int) -> str:
    _, session, state = _combat_state(peer_id)
    return _initiative_text(state, peer_id)



def is_combat_active(peer_id: int) -> bool:
    try:
        _, _, state = _combat_state(peer_id)
        return bool(state.is_active)
    except Exception:
        return False


def skip_turn(peer_id: int, user_id: int) -> str:
    service, session, state = _combat_state(peer_id)
    actor = _require_current_player(peer_id, user_id, state)
    if not actor.action_budget.action_used:
        consume_action(actor)
    record_combat_event(state, f"{actor.name} пропускает ход.")
    return _finish_player_turn(
        peer_id, service, session, f"⏭ {actor.name} пропускает ход."
    )


def _finish_player_turn(peer_id: int, service, session, message: str) -> str:
    # Any pending physical roll belongs to the turn that just ended.
    _clear_pending(peer_id)
    state = session.combat_state
    if state is None:
        return message
    advance_turn(state)
    npc_messages = _run_npc_turns(session)
    save_messages = _drain_combat_messages(state)
    if not state.is_active:
        end_message = _finalize_if_needed(service, session, peer_id)
        return "\n\n".join(x for x in [message, *npc_messages, *save_messages, end_message] if x)
    current = get_current_combatant(state)
    _persist(service, session, peer_id)
    if current.side == CombatSide.PLAYER:
        turn_text = (
            f"➡️ Следующий ход: {current.name}.\n"
            f"Раунд {state.round_number}.\n"
            f"Команды: /бой атака ИМЯ_ПРОТИВНИКА, /бой защита, /бой статус."
        )
    else:
        turn_text = f"Ожидается ход противника: {current.name}."
    return "\n\n".join(x for x in [message, *npc_messages, *save_messages, turn_text] if x)


def _run_npc_turns(session) -> list[str]:
    messages: list[str] = []
    state = session.combat_state
    guard = 0
    while state is not None and state.is_active and guard < 30:
        current = get_current_combatant(state)
        if current.side == CombatSide.PLAYER:
            break
        guard += 1
        if current.stat_block is not None:
            plan = decide_action_for(current, state, session.current_location)
            summary = execute_action_plan(current, plan, state, session.current_location)
        else:
            target = min(
                (
                    c for c in state.combatants
                    if c.side == CombatSide.PLAYER and c.is_alive
                    and not c.fled and c.character.hp > 0
                ),
                key=lambda c: (c.character.hp, c.character.ac),
                default=None,
            )
            weapon = current.inventory.equipped.get(EquipmentSlot.MAIN_HAND)
            if target is not None and isinstance(weapon, Weapon) and not current.action_budget.action_used:
                result = resolve_attack(current, target, weapon)
                consume_action(current)
                if result.hit:
                    summary = (
                        f"{current.name} попадает по {target.name}: "
                        f"{result.damage} урона. ХП цели: {target.character.hp}/{target.character.max_hp}."
                    )
                else:
                    summary = f"{current.name} промахивается по {target.name}."
            else:
                summary = f"{current.name} не может совершить атаку и пропускает ход."
                if not current.action_budget.action_used:
                    consume_action(current)
        record_combat_event(state, summary)
        messages.append(f"👹 {summary}")
        advance_turn(state)
    return messages


def _drain_combat_messages(state: CombatState) -> list[str]:
    result = []
    for save in state.pending_death_saves:
        outcome = "стабилизирован" if save.stabilized else "погиб" if save.died else "выжил"
        result.append(
            f"☠️ Спасбросок от смерти {save.character_name}: d20={save.roll} — {outcome}."
        )
    state.pending_death_saves.clear()
    result.extend(state.pending_legendary_summaries)
    state.pending_legendary_summaries.clear()
    for cue in state.pending_phase_narrations:
        if not cue.consumed:
            result.append(f"⚠️ {cue.combatant_name}: {cue.narrative_cue}")
            cue.consumed = True
    return result


def _finalize_if_needed(service, session, peer_id: int) -> str:
    state = session.combat_state
    if state is None:
        return ""
    reason = state.end_reason or check_combat_end(state)
    if reason is None:
        return ""
    summary = finalize_combat(session, reason)
    _persist(service, session, peer_id)
    return (
        f"🏁 Бой завершён: {reason.value}.\n"
        f"Побеждённые противники: {', '.join(summary.killed_enemies) or 'нет'}.\n"
        f"Опыт каждому выжившему: {summary.xp_earned}."
    )
