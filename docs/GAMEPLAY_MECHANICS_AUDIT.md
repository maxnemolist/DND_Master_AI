# Gameplay mechanics audit

## Corrected in the campaign-state branch

- **HP vs AC:** imported current/max HP and AC remain separate fields. Campaign runtime overrides are stored in `campaign_character_states`; combat no longer writes current HP back into the reusable PDF/Dice20 JSON.
- **Initiative:** a character-sheet initiative value is treated as the total initiative modifier. If the card does not provide one, the engine falls back to the DEX modifier. DEX is not double-counted.
- **Surprise:** surprise applies the `SURPRISED` condition but does not reorder initiative. All combatants retain their rolled initiative order, as in 5e. Surprised NPCs automatically skip their first turn; a surprised player is told to use `/бой пропустить`.
- **XP and level:** the combatant is initialized from campaign XP/level, and combat synchronization persists XP/level back to the active campaign save.
- **Spell slots:** combat synchronization persists known spells, maximum slots and spent slots per campaign.
- **Inventory and economy:** purchased inventory, gold, trade offers and ledger entries are campaign-scoped. Scene pickups write to the active campaign inventory.

## Compatibility and migration

The original imported card remains the reusable base sheet. On first campaign access, the campaign state is initialized from the existing card and legacy wallet/inventory. New changes are written to campaign-owned state only. Legacy tables and source JSON remain available for recovery.

## Known limitations to address in a later rules pass

- Short-rest and long-rest workflows are not yet a complete 5e rest implementation.
- Hit dice, class-feature resources, exhaustion and other non-spell resource pools are not yet represented in the campaign character state.
- Death-save counters and some temporary combat conditions are held in the combat session; a complete between-encounter death-save workflow still needs a dedicated persistence pass.
- Opportunity attacks and reaction timing are not yet a complete general-purpose reaction engine.
- Spell coverage and class-specific feature automation remain partial; unsupported features must be resolved by the DM rather than silently inferred.

These limitations are explicit so the current implementation is not mistaken for complete 5e automation.
