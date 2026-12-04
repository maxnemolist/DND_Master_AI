# D&D VK Bot + RealmAI Engine

This version keeps the existing VK Long Poll bot and PDF character-card workflow. RealmAI is embedded as the game service behind VK; no Discord bot is started.

## What is connected

- VK Long Poll remains the only frontend and command interface.
- RealmAI interpreter + deterministic exploration pipeline + Russian narrator handle supported non-combat actions via VEGA and AionLabs Aion 3.5 Mini.
- RealmAI SQLite stores the persistent game world and interaction memory in `data/realmai.db`.
- A small mapping in the existing `campaign.db` links each VK `peer_id` to its RealmAI campaign.
- Existing characters, PDF imports, `/персонаж`, `/факт`, `/бросок` and physical d20 flow are preserved.
- Combat and spell actions are deliberately routed to the original handler. This avoids applying RealmAI's automatic dice rolls or partial SRD mechanics to a 2024 character sheet.

## Requirements

- Python 3.12 or newer
- VEGA API key (`VEGA_API_KEY`) with access to `aion-labs/aion-3.5-mini`
- A VK community token with message access and a configured Long Poll server

## Install / update

Stop the old bot with `Ctrl+C`. Extract this archive to a temporary folder, then run the included installer from the extracted folder:

```bash
chmod +x scripts/install_update.sh
./scripts/install_update.sh "$HOME/DND_Master_AI"
```

The installer backs up the source files it replaces to a timestamped sibling folder. It preserves the existing `.env`, `campaign.db`, PDFs and old virtual environment. It uses an existing Python 3.12+ `.venv` when available; otherwise it creates a separate `.venv-realm-*` environment instead of replacing an older one. Dependencies are installed and imports are checked.

Keep the existing `.env` with `VK_TOKEN`, `VK_GROUP_ID` and your `VEGA_API_KEY`. The file `.env.example` is only a template; do not overwrite a working `.env`. Set `VEGA_BASE_URL=https://api.vega.chat/api/v1` and `VEGA_MODEL=aion-labs/aion-3.5-mini`; the model runs remotely through VEGA, so no local Ollama installation or model download is required.

The installer prints the exact activation command for the Python environment it prepared. Activate that environment, then start the bot:

```bash
python main.py
```

The bot creates `data/realmai.db` for RealmAI state. Your existing `campaign.db` is kept and continues to store VK characters, messages, confirmed facts and pending physical checks.

## Regression checks

The repository includes focused regression tests for VK action routing and D&D skill-check rules. Run them after updating:

```bash
python -m compileall -q main.py app ai bot db engine memory world
python -m unittest discover -s tests -v
```

GitHub Actions runs the same compile and regression checks on pushes and pull requests to `main`.

## Model configuration

The default AI provider is VEGA (`https://api.vega.chat/api/v1`) and the default model is `aion-labs/aion-3.5-mini`. All AI roles use this model unless overridden with `REALM_INTERPRETER_MODEL`, `REALM_NARRATOR_MODEL`, `REALM_SUMMARIZER_MODEL`, `REALM_WORLD_MODEL`, `REALM_ARC_MODEL`, `REALM_DIRECTOR_MODEL` or `REALM_NPC_MODEL` in `.env`. Model identifiers must be available in the VEGA model catalogue.

## Commands kept from the VK bot

- `/мастер <действие>` — ask the game master
- `/персонаж` — list characters
- `/персонаж импорт` — import a PDF sheet
- `/персонаж выбрать ID` — select a character
- `/факт список` — show canon facts
- `/факт добавить категория: описание` — add a confirmed fact
- `/бросок 13` — submit a physical d20 result for an outstanding check

## Character, wallet and trade commands

- `/персонаж состояние` — view current HP, wallet balance and purchased items
- `/персонаж хп ЧИСЛО` — set current HP
- `/персонаж хпмакс ЧИСЛО` — set maximum HP
- `/кошелёк` — view the wallet
- `/кошелёк установить СУММА` — set the starting balance
- `/торговля предложение NPC|предмет|цена` — create a pending offer
- `/торговля список` — list pending offers
- `/торговля купить ID` — buy an item, debit gold and add it to the purchased-items list

Gold is held in one wallet table. On first access, an existing `game_state.gold` value is imported once if a wallet balance does not already exist. Character PDF data and the original `campaign.db` are preserved.

## Important scope boundary

This is the first safe integration pass. RealmAI's current rules modules are an SRD/5e subset, not a complete D&D 2024 implementation. The project therefore uses its AI and exploration pipeline while combat/spell actions stay on the prior VK path. It does not silently convert incomplete PDF character data into mechanical character records, and it does not replace physical dice with bot-generated rolls.

For full 2024 combat integration, the character sheet schema, weapon mastery, classes/subclasses, feats, spellcasting and external dice pause/resume need to be implemented and tested as a separate phase.

## Database safety

- Existing `campaign.db` is not migrated or replaced.
- RealmAI writes to a separate `data/realmai.db`.
- The mapping table `realm_vk_campaigns` is added to the existing SQLite database without deleting old data.
- Back up both databases before changing versions.
