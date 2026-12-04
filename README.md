# D&D VK Bot + RealmAI Engine

This version keeps the existing VK Long Poll bot and PDF character-card workflow. RealmAI is embedded as the game service behind VK; no Discord bot is started.

## What is connected

- VK Long Poll remains the only frontend and command interface.
- RealmAI interpreter + deterministic exploration pipeline + Russian narrator handle supported non-combat actions.
- RealmAI SQLite stores the persistent game world and interaction memory in `data/realmai.db`.
- A small mapping in the existing `campaign.db` links each VK `peer_id` to its RealmAI campaign.
- Existing characters, PDF imports, `/персонаж`, `/факт`, `/бросок` and physical d20 flow are preserved.
- Combat and spell actions are deliberately routed to the original handler. This avoids applying RealmAI's automatic dice rolls or partial SRD mechanics to a 2024 character sheet.

## Requirements

- Python 3.12 or newer
- Ollama running locally
- `qwen3.5:4b` pulled in Ollama
- A VK community token with message access and a configured Long Poll server

## Install / update

Stop the old bot with `Ctrl+C`. Extract this archive to a temporary folder, then run the included installer from the extracted folder:

```bash
chmod +x scripts/install_update.sh
./scripts/install_update.sh "$HOME/DND_Master_AI"
```

The installer backs up the source files it replaces to a timestamped sibling folder. It preserves the existing `.env`, `campaign.db`, PDFs and old virtual environment. It uses an existing Python 3.12+ `.venv` when available; otherwise it creates a separate `.venv-realm-*` environment instead of replacing an older one. Dependencies are installed and imports are checked.

Keep the existing `.env` with `VK_TOKEN` and `VK_GROUP_ID`. The file `.env.example` is only a template; do not overwrite a working `.env`. Pull the model if it is not already installed:

```bash
ollama pull qwen3.5:4b
```

The installer prints the exact activation command for the Python environment it prepared. Activate that environment, then start the bot:

```bash
python main.py
```

The bot creates `data/realmai.db` for RealmAI state. Your existing `campaign.db` is kept and continues to store VK characters, messages, confirmed facts and pending physical checks.

## Commands kept from the VK bot

- `/мастер <действие>` — ask the game master
- `/персонаж` — list characters
- `/персонаж импорт` — import a PDF sheet
- `/персонаж выбрать ID` — select a character
- `/факт список` — show canon facts
- `/факт добавить категория: описание` — add a confirmed fact
- `/бросок 13` — submit a physical d20 result for an outstanding check

## Important scope boundary

This is the first safe integration pass. RealmAI's current rules modules are an SRD/5e subset, not a complete D&D 2024 implementation. The project therefore uses its AI and exploration pipeline while combat/spell actions stay on the prior VK path. It does not silently convert incomplete PDF character data into mechanical character records, and it does not replace physical dice with bot-generated rolls.

For full 2024 combat integration, the character sheet schema, weapon mastery, classes/subclasses, feats, spellcasting and external dice pause/resume need to be implemented and tested as a separate phase.

## Database safety

- Existing `campaign.db` is not migrated or replaced.
- RealmAI writes to a separate `data/realmai.db`.
- The mapping table `realm_vk_campaigns` is added to the existing SQLite database without deleting old data.
- Back up both databases before changing versions.
