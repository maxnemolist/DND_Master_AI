# Campaign-scoped character state

## Ownership

The imported `characters.data` JSON is the reusable character-sheet source: identity, race, class, ability scores, PDF/Dice20 fields and source equipment. It is not the active save slot for a particular adventure.

Mutable progression is stored in `campaign_character_states`, keyed by `(campaign_id, character_id)`. The JSON state includes current/max/temporary HP, AC overrides, level, XP, gold, additional and purchased inventory, known spells, spell slots and used slots. This lets one imported character participate in multiple campaigns without carrying damage, rewards, equipment changes or expended spell slots between them.

Active character selection is stored in `campaign_active_characters`, keyed by `(campaign_id, vk_user_id)`. The legacy `active_characters` selection is copied into a campaign on first access as a compatibility fallback. Explicit roster removal creates a `campaign_character_exclusions` row, preventing the global fallback from silently re-adding the player. Re-assigning a character removes that exclusion.

## Legacy import

When a character is first read in a campaign, the state loader creates a campaign snapshot:
- starts with the existing `game_state` from the imported card;
- normalizes HP using the existing PDF/Dice20 compatibility rules;
- imports the existing global wallet and purchased inventory if those legacy tables contain data;
- imports existing pending trade offers and ledger rows into the first campaign that materializes the character.

Legacy rows and the original character JSON are not deleted or rewritten by this migration. Later campaigns receive their own initial snapshot from the reusable source/legacy snapshot, not from another campaign's progression.

## Runtime paths

- VK character commands resolve the active character using the current `peer_id`.
- Party roster construction loads campaign-specific selection and state.
- Combat initialization and combat persistence read/write campaign state, including HP and spell-slot expenditure.
- Scene pickups write to campaign-specific additional inventory.
- Wallets, purchased inventory, offers and trade ledger are filtered by `campaign_id`.
- Campaign-specific state updates use SQLite transactions; a failed mutation does not partially update the save.

## Compatibility

Functions retain their legacy behavior when no campaign is bound or when callers omit `peer_id`. This preserves existing tests, tools and pre-campaign workflows while the VK campaign flow opts into scoped state.

## Safety boundary

The migration is additive. It creates new tables and adds nullable `campaign_id` columns to trade tables. It does not drop tables, rewrite the original PDF/Dice20 JSON, or modify live databases during CI. Production migration should be checked on backups before deployment.
