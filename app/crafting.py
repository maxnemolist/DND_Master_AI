"""Simple deterministic crafting from inventory items (Stage 10).

Recipes consume named ingredients from the character's purchased/extra
inventory and produce an item. No dice are rolled here (the VK layer can
wrap this later); success is guaranteed when ingredients and the required
tool proficiency are present, failure is reported before anything is
consumed.
"""
from __future__ import annotations

from typing import Any

from app import characters

RECIPES: tuple[dict[str, Any], ...] = (
    {
        "id": "healing_potion", "name": "Зелье лечения",
        "ingredients": {"Травы": 2}, "tool": None,
        "product": "Зелье лечения", "product_qty": 1,
    },
    {
        "id": "antitoxin", "name": "Противоядие",
        "ingredients": {"Травы": 1, "Соль": 1}, "tool": None,
        "product": "Противоядие", "product_qty": 1,
    },
    {
        "id": "arrows", "name": "Стрелы (10 шт.)",
        "ingredients": {"Дерево": 1, "Перья": 2}, "tool": "Ремесленные инструменты",
        "product": "Стрелы (10 шт.)", "product_qty": 1,
    },
    {
        "id": "torch", "name": "Факел",
        "ingredients": {"Дерево": 1, "Смола": 1}, "tool": None,
        "product": "Факел", "product_qty": 1,
    },
    {
        "id": "rope", "name": "Верёвка",
        "ingredients": {"Пенька": 2}, "tool": None,
        "product": "Верёвка (10 футов)", "product_qty": 1,
    },
)
RECIPE_BY_ID = {r["id"]: r for r in RECIPES}


def _entry_name(entry: Any) -> str:
    if isinstance(entry, dict):
        return str(entry.get("name") or "")
    return str(entry or "")


def _entry_qty(entry: Any) -> int:
    if isinstance(entry, dict):
        try:
            return max(0, int(entry.get("quantity", 1)))
        except (TypeError, ValueError):
            return 1
    return 1


def _inventory_counts(state: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for key in ("purchased_inventory", "extra_inventory"):
        for entry in state.get(key) or []:
            name = _entry_name(entry).strip().casefold()
            if name:
                counts[name] = counts.get(name, 0) + _entry_qty(entry)
    return counts


def _consume(state: dict[str, Any], ingredient: str, qty: int) -> bool:
    remaining = qty
    for key in ("purchased_inventory", "extra_inventory"):
        entries = state.get(key)
        if not isinstance(entries, list):
            continue
        kept: list[Any] = []
        for entry in entries:
            if remaining > 0 and _entry_name(entry).strip().casefold() == ingredient.casefold():
                have = _entry_qty(entry)
                if have > remaining:
                    if isinstance(entry, dict):
                        entry = {**entry, "quantity": have - remaining}
                        kept.append(entry)
                    else:
                        kept.extend([entry] * (have - remaining))
                    remaining = 0
                else:
                    remaining -= have
                    # entry fully consumed: drop it
            else:
                kept.append(entry)
        state[key] = kept
        if remaining <= 0:
            return True
    return remaining <= 0


def _add_product(state: dict[str, Any], product: str, qty: int, *, campaign: bool) -> None:
    if campaign:
        items = state.get("purchased_inventory") if isinstance(state.get("purchased_inventory"), list) else []
        for entry in items:
            if isinstance(entry, dict) and _entry_name(entry).casefold() == product.casefold():
                entry["quantity"] = _entry_qty(entry) + qty
                break
        else:
            items.append({"name": product, "quantity": qty})
        state["purchased_inventory"] = items
    else:
        extra = state.get("extra_inventory") if isinstance(state.get("extra_inventory"), list) else []
        extra.append(product if qty == 1 else {"name": product, "quantity": qty})
        state["extra_inventory"] = extra


def _tool_satisfied(data: dict[str, Any], recipe: dict[str, Any]) -> bool:
    tool = recipe.get("tool")
    if not tool:
        return True
    haystacks = [
        str(data.get("feats") or ""),
        str((data.get("dice20_sheet") or {}).get("feats") or "") if isinstance(data.get("dice20_sheet"), dict) else "",
    ]
    # Builder backgrounds record "Инструмент: X" in feats; also accept a
    # generic mention of the tool category in the sheet text.
    blob = " ".join(haystacks).casefold()
    return tool.casefold() in blob or "инструмент" in blob


def resolve_recipe(recipe_id: str) -> dict[str, Any]:
    cleaned = str(recipe_id or "").strip()
    recipe = RECIPE_BY_ID.get(cleaned)
    if recipe is None:
        recipe = next(
            (r for r in RECIPES if r["name"].casefold() == cleaned.casefold()),
            None,
        )
    if recipe is None:
        raise ValueError(f"Рецепт «{recipe_id}» не найден. Доступно: {', '.join(r['name'] for r in RECIPES)}.")
    return recipe


def apply_craft(
    vk_user_id: int, character_id: int, recipe_id: str, *, peer_id: int | None = None
) -> tuple[bool, str]:
    """Craft one item: consume ingredients, add product, journal it."""
    try:
        recipe = resolve_recipe(recipe_id)
    except ValueError as exc:
        return False, str(exc)

    row = characters.get_character(vk_user_id, character_id, peer_id=peer_id)
    if not row:
        return False, "Персонаж не найден."
    try:
        import json

        data = json.loads(row[2])
    except (TypeError, ValueError):
        return False, "Лист персонажа повреждён."
    if not _tool_satisfied(data, recipe):
        return False, f"Нужен инструмент: {recipe['tool']} (владение должно быть в листе персонажа)."

    in_campaign = bool(peer_id) and characters.has_campaign_binding(peer_id)

    def mutate_state(state: dict[str, Any]) -> None:
        counts = _inventory_counts(state)
        for ingredient, qty in recipe["ingredients"].items():
            if counts.get(ingredient.casefold(), 0) < int(qty):
                raise ValueError(
                    f"Не хватает ингредиента «{ingredient}»: нужно {qty}, есть {counts.get(ingredient.casefold(), 0)}."
                )
        for ingredient, qty in recipe["ingredients"].items():
            if not _consume(state, ingredient, int(qty)):
                raise ValueError(f"Не удалось списать ингредиент «{ingredient}».")

    def mutate_legacy(legacy: dict[str, Any]) -> None:
        state = legacy.get("game_state") if isinstance(legacy.get("game_state"), dict) else {}
        mutate_state(state)
        _add_product(state, str(recipe["product"]), int(recipe.get("product_qty", 1)), campaign=False)
        legacy["game_state"] = state

    try:
        if in_campaign:
            def mutate_campaign(state: dict[str, Any]) -> None:
                mutate_state(state)
                _add_product(state, str(recipe["product"]), int(recipe.get("product_qty", 1)), campaign=True)

            ok, result = characters.update_campaign_character_state(
                peer_id, vk_user_id, character_id, mutate_campaign
            )
        else:
            ok, result = characters.update_character_data(vk_user_id, character_id, mutate_legacy)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, "Не удалось выполнить крафт (персонаж не найден или состояние повреждено)."

    if peer_id:
        try:
            from app.campaign_memory import add_journal_entry

            add_journal_entry(
                int(peer_id), "лут",
                f"Сделано: {recipe['product']} ({recipe['name']}).",
            )
        except Exception:
            pass
    return True, f"🧪 Сделано: {recipe['product']} ×{int(recipe.get('product_qty', 1))} ({recipe['name']})."


def format_recipes(vk_user_id: int, character_id: int, *, peer_id: int | None = None) -> str:
    row = characters.get_character(vk_user_id, character_id, peer_id=peer_id)
    if not row:
        return "Персонаж не найден."
    try:
        import json

        data = json.loads(row[2])
    except (TypeError, ValueError):
        return "Лист персонажа повреждён."
    state = data if peer_id and characters.has_campaign_binding(peer_id) else (data.get("game_state") or {})
    # get_character merges campaign overlay state into data when peer given;
    # purchased_inventory then lives at top level merged by the overlay.
    counts = _inventory_counts(state)
    if peer_id and characters.has_campaign_binding(peer_id):
        merged = dict(data)
        merged.setdefault("purchased_inventory", state.get("purchased_inventory") or [])
        counts = _inventory_counts(merged)
    lines = ["🧪 Рецепты крафта (команда: /ремесло создать <название>):"]
    for recipe in RECIPES:
        have = all(counts.get(name.casefold(), 0) >= int(qty) for name, qty in recipe["ingredients"].items())
        tool_ok = _tool_satisfied(data, recipe)
        status = "доступно" if have and tool_ok else "нет ингредиентов" if not have else f"нужен инструмент: {recipe['tool']}"
        ings = ", ".join(f"{name} ×{qty}" for name, qty in recipe["ingredients"].items())
        lines.append(f"- {recipe['name']}: {ings} → {recipe['product']} ({status})")
    return "\n".join(lines)
