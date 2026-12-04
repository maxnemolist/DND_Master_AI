# D&D VK Bot + RealmAI Engine

This version keeps the existing VK Long Poll bot and PDF character-card workflow. RealmAI is embedded as the game service behind VK; no Discord bot is started.

## What is connected

- VK Long Poll remains the only frontend and command interface.
- RealmAI interpreter + deterministic exploration pipeline + Russian narrator handle supported non-combat actions via local Ollama (`qwen3.5:4b` by default).
- RealmAI SQLite stores the persistent game world and interaction memory in `data/realmai.db`.
- A small mapping in the existing `campaign.db` links each VK `peer_id` to its RealmAI campaign.
- Existing characters, PDF imports, `/персонаж`, `/факт`, `/бросок` and physical d20 flow are preserved.
- Persistent VK reply keyboard provides quick access to the character, character card, status, combat, scene inspection and help; a contextual digital-roll button joins the same keyboard only while a roll is pending.
- VK combat is connected to the existing RealmAI combat engine through a text-command adapter. Players roll physical attack and damage dice; the bot controls initiative, NPC turns, damage and combat state. Full spellcasting and some class features are not yet exposed in VK.

## Requirements

- Python 3.12 or newer
- Local Ollama server with the `qwen3.5:4b` model available
- A VK community token with message access and a configured Long Poll server
- Optional for scanned/image-only character sheets: Tesseract OCR with Russian and English language data

## Install / update

Stop the old bot with `Ctrl+C`. Extract this archive to a temporary folder, then run the included installer from the extracted folder:

```bash
chmod +x scripts/install_update.sh
./scripts/install_update.sh "$HOME/DND_Master_AI"
```

The installer backs up the source files it replaces to a timestamped sibling folder. It preserves the existing `.env`, `campaign.db`, PDFs and old virtual environment. It uses an existing Python 3.12+ `.venv` when available; otherwise it creates a separate `.venv-realm-*` environment instead of replacing an older one. Dependencies are installed and imports are checked.

Keep the existing `.env` with `VK_TOKEN` and `VK_GROUP_ID`; add `OLLAMA_HOST=http://localhost:11434` and `OLLAMA_MODEL=qwen3.5:4b`. The file `.env.example` is only a template; do not overwrite a working `.env`. No VEGA key or paid API is needed. Make sure Ollama is running and the model is downloaded (`ollama pull qwen3.5:4b`, only if it is not already in `ollama list`).

The PDF importer now supports several fillable and text-based character sheet layouts. For raster/scanned PDFs, install the optional OCR engine on Linux Mint:

```bash
sudo apt install tesseract-ocr tesseract-ocr-rus
```

Without Tesseract, form-based and text-layer PDFs still import; scanned PDFs will show a warning that OCR is unavailable.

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

The default AI provider is local Ollama (`http://localhost:11434`) and the default model is `qwen3.5:4b`. All AI roles use `OLLAMA_MODEL` unless overridden with `REALM_INTERPRETER_MODEL`, `REALM_NARRATOR_MODEL`, `REALM_SUMMARIZER_MODEL`, `REALM_WORLD_MODEL`, `REALM_ARC_MODEL`, `REALM_DIRECTOR_MODEL` or `REALM_NPC_MODEL` in `.env`. Every selected model must already be available in the local Ollama installation.

## Commands kept from the VK bot

- `/помощь` — show all player commands
- `/сессия начать` / `/сессия завершить` — open or close the game session; any player can start or end the table session
- `/сессия статус` — show session status
- `/мастер <действие>` — send an action to the AI game master; the first action opens a session automatically
- `/бой начать NPC1, NPC2` — ask the bot to start an encounter
- `/бой статус` — show initiative, HP and AC
- `/бой атака ИМЯ_NPC` — request an attack with the equipped main-hand weapon
- `/бросок атака 15` — submit the physical d20 result (two values when advantage/disadvantage applies)
- `/бросок урон 6` — submit the physical weapon-damage dice total
- `/бой защита` / `/бой пропустить` — defend or end the current turn
- `/бой завершить` — ask the bot to end an encounter early
- `/персонаж` — list characters
- `/персонаж импорт` — import a PDF sheet
- `/персонаж выбрать ID` — select a character
- `/факт список` — show canon facts
- `/бросок 13` — submit a physical d20 result for an outstanding check

## Bot as the game master

The VK community bot is the only Dungeon Master. No human VK account needs a master role, and `VK_MASTER_IDS` is not used. Players can start a session or request an encounter; the bot handles the game narrative, NPCs and supported combat mechanics. The first `/мастер <действие>` message also opens the session automatically, so players do not need to configure a human game master.

Players cannot directly set HP, maximum HP, gold, merchant prices or confirmed world facts. Those are controlled by the bot's game logic. The session flag is stored in `campaign.db` and survives bot restarts.

## VK combat adapter

VK combat uses the existing RealmAI `CombatState`, initiative, turn advancement, weapon modifiers, conditions, HP/death handling, NPC AI and combat finalisation. The interface uses text commands plus an always-visible persistent VK reply keyboard. A contextual digital-roll button is added to that keyboard while a skill check, attack or damage roll is pending. Players can use physical attack and damage dice as the default, or explicitly press the digital-roll fallback button when they do not have dice available. Digital rolls use the same dice expressions and combat resolution path as physical results; attack advantage/disadvantage rolls two d20s when required, and damage rolls use the weapon's actual damage expression. A digital roll is never generated until the player presses its button. NPCs use the engine's automated dice and NPC turn logic.

The first VK adapter supports initiative, main-hand weapon attacks, damage, Dodge/Defend, skipping a turn, NPC turns, death saves, HP synchronisation and combat end. It reads race, class and ability scores from the imported PDF and recognises the complete current race/class index on dnd.su, including setting-specific and Homebrew entries.

The character catalogue contains the listed published races and origins (including MPMM, Spelljammer, Planeshift, UA and Midgard entries) plus the Homebrew entries visible on dnd.su. It also contains all 13 standard classes, 3 sidekick classes and 15 Homebrew classes. Standard classes have class hit dice, saving throws, skill choices and baseline weapon support; common spellcasters use their class spell-slot progression, including Warlock pact slots.

Important limits: the catalogue is broader than the automated rules. Imported ability scores are kept as shown on the sheet; new race entries do not silently add ability bonuses. Races without a dedicated movement profile use a conservative Medium/30 ft. baseline, and source-specific traits such as flight, swim, natural weapons, resistances or special senses are not all automated. Homebrew classes and sidekicks receive generic baseline combat profiles, not their complete source-specific class progression. VK combat still does not expose every spell, reaction, movement rule, subclass ability or class feature, so this is not yet a full rules adjudicator.

## Character, wallet and trade commands

- `/персонаж состояние` — view current HP, wallet balance and purchased items
- `/персонаж предмет добавить НАЗВАНИЕ` / `убрать НАЗВАНИЕ` — manage your inventory list
- `/кошелёк` — view the wallet
- `/торговля список` — list merchant offers created by the game
- `/торговля купить ID` — buy an offered item, debit gold and add it to the purchased-items list

HP, maximum HP, gold and merchant offers are not manually editable by players; the bot controls those through game events.

Gold is held in one wallet table. On first access, an existing `game_state.gold` value is imported once if a wallet balance does not already exist. Character PDF data and the original `campaign.db` are preserved.

## Important scope boundary

This is the first safe integration pass. RealmAI's current rules modules remain a partial 5e implementation, not a complete D&D 2024 implementation. The expanded dnd.su catalogue makes published, setting-specific and Homebrew characters importable and mechanically constructible for basic VK combat, but it does not imply that every listed racial trait or class feature is automated. The project uses the AI and exploration pipeline and the VK combat adapter for supported weapon attacks, NPC turns, HP and death handling. Full spellcasting, movement, reactions, weapon mastery, subclass abilities and many class/race features are still not implemented in the VK interface. It does not silently convert incomplete PDF character data into mechanical character records, and it does not replace player attack/damage dice with bot-generated rolls.

For full 2024 combat integration, the character sheet schema, weapon mastery, classes/subclasses, feats, spellcasting and external dice pause/resume need to be implemented and tested as a separate phase.

## Database safety

- Existing `campaign.db` is not migrated or replaced.
- RealmAI writes to a separate `data/realmai.db`.
- The mapping table `realm_vk_campaigns` is added to the existing SQLite database without deleting old data.
- Back up both databases before changing versions.
