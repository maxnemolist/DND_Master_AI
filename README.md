# D&D VK Bot + RealmAI Engine

This version keeps the existing VK Long Poll bot and PDF character-card workflow. RealmAI is embedded as the game service behind VK; no Discord bot is started.

## What is connected

- VK Long Poll remains the only frontend and command interface.
- RealmAI interpreter + deterministic exploration pipeline + Russian narrator handle supported non-combat actions via local Ollama (`qwen3.5:4b` by default).
- RealmAI SQLite stores the persistent game world and interaction memory in `data/realmai.db`.
- A small mapping in the existing `campaign.db` links each VK `peer_id` to its RealmAI campaign.
- Existing characters, PDF imports, `/персонаж`, `/факт`, `/бросок` and physical d20 flow are preserved.
- Persistent VK reply keyboard provides quick access to the character, character card, status, combat, scene inspection and help; a contextual digital-roll button joins the same keyboard only while a roll is pending. During combat, players not yet in the encounter see **Join combat** and roll initiative only when they opt in.
- VK combat is connected to the existing RealmAI combat engine through a text-command adapter. Players roll physical attack and damage dice; the bot controls initiative, NPC turns, damage and combat state. Full spellcasting and some class features are not yet exposed in VK.

## Requirements

- Python 3.12 or newer
- Local Ollama server with the `qwen3.5:4b` model available
- A VK community token with message access and a configured Long Poll server
- Optional for scanned/image-only character sheets: Tesseract OCR with Russian and English language data

## Install / update

The working source is the GitHub repository. To update an existing Linux Mint checkout, stop the VK bot with \`Ctrl+C\`, then pull the latest code:

\`\`\`bash
cd ~/DND_Master_AI_github
git pull --ff-only origin main
source .venv/bin/activate
python -m pip install -r requirements.txt
\`\`\`

Keep your existing \`.env\`, \`campaign.db\`, \`data/realmai.db\` and \`data/ai_provider.json\`. Do not replace \`.env\` with \`.env.example\`. API keys and VK tokens are local secrets and are excluded from Git.

Start both the web control panel and VK bot from one terminal:

\`\`\`bash
python run.py
\`\`\`

The launcher starts the local web panel and VK Long Poll bot together. Open [http://127.0.0.1:8765](http://127.0.0.1:8765). Press \`Ctrl+C\` once to stop both processes. For separate debugging, the old commands remain available: \`python admin_server.py\` and \`python main.py\`.

The AI provider/model selection is read for each model request, so changing it in the panel does not require restarting the VK bot. Database edits and a newly imported campaign are read into the bot's in-memory game sessions when those sessions are created; restart the VK bot after importing a campaign or editing NPC stats to ensure all active sessions reload the changes.

The PDF character importer supports fillable and text-based character sheets. For scanned/image-only character sheets, install optional OCR on Linux Mint:

\`\`\`bash
sudo apt install tesseract-ocr tesseract-ocr-rus
\`\`\`

Without Tesseract, form-based and text-layer PDFs still work; scanned PDFs show an OCR warning.

## Regression checks

The repository includes focused regression tests for VK action routing and D&D skill-check rules. Run them after updating:

```bash
python -m compileall -q main.py admin_server.py app ai bot db engine memory world
python -m unittest discover -s tests -v
```

GitHub Actions runs the same compile and regression checks on pushes and pull requests to `main`.

## Stateful exploration and world objects

Newly generated locations can define persistent doors, levers and mechanisms in
the existing `Location.state_flags` field. The VK/RealmAI pipeline now:

- shows the current state of registered interactive objects and blocked routes;
- blocks movement through a linked closed or locked door;
- opens or closes an unlocked door through an explicit interaction;
- requires the specifically linked key for a locked door;
- lets a lever or mechanism activate once and unlock its linked route;
- checkpoints the changed location through the existing RealmAI persistence path.
- traps and secrets are hidden interactables (`trap:`/`secret:` state flags): they appear in the scene only after a successful explicit search check (Investigation/Perception roll in the pipeline, never narrator fiat), and a discovered armed trap can be disarmed deterministically. Searching again after a failure is allowed and grants nothing twice.

No new database table or schema migration is required: state is stored in
`data/realmai.db` alongside the location. Keys explicitly added through
`/персонаж предмет добавить НАЗВАНИЕ` are made available to this interaction
logic.

This behavior is applied to locations generated with the updated world
generator. Locations already stored in an existing campaign are not
automatically re-written or populated with new doors; they keep their existing
facts until a new location is generated or its state is deliberately edited.
A locked door can also be opened without its key: lockpicking (Sleight of
Hand, DC 15, quiet, the door stays closed) and forcing it (Athletics, DC 15,
loud — the noise is reported in the outcome) are rolled as explicit checks in
the pipeline; arbitrary puzzle-state inference is not automated: the engine
only changes state when a declared mechanism has a supported interaction.

## Model configuration

The default AI provider is local Ollama (`http://localhost:11434`) and the default model is `qwen3.5:4b`. The control panel supports Ollama, VEGA and a reserved generic OpenAI-compatible provider slot. VEGA uses `https://api.vega.chat/api/v1`; its catalogue is loaded from `GET /models` and chat requests use `POST /chat/completions`. Add `VEGA_API_KEY` through the local panel or directly to the local `.env`; the key is never written to Git or returned to the browser. The selected provider/model in `data/ai_provider.json` takes precedence over legacy per-role model environment variables. Ollama remains available as a local option.

## Web control panel

The web panel is a configuration and campaign-preparation tool; the VK bot remains the AI Dungeon Master.

- **AI provider** — select Ollama, VEGA or a future OpenAI-compatible endpoint, load the available model list, save an API key locally and run a test prompt.
- **Campaigns and NPCs** — browse RealmAI campaigns, locations and NPCs/enemies; manually adjust AC, HP, ability scores, disposition, description and personality. The NPC editor also validates and stores the full combat stat block as structured JSON from `app/statblock_editor.py` (field-level errors instead of silent drops); campaign cards show each hero's reputation.
- **Player characters** — edit imported VK character identity, class, level, HP, AC and ability scores in the existing \`campaign.db\`.
- **Character builder** — a Dice20-style guided wizard (race → class → background → ability scores by point buy, standard array, rolls or manual → skills → equipment/spells → review) built on the engine's dnd.su catalogues (117 races, 31 classes with Russian names). It writes the same sheet shape as a Dice20 import, so the panel sheet, state adapter and VK combat accept builder-made heroes unchanged. The starting level can be chosen (1–20): proficiency bonus, hit points, features, resources and spell-slot progression follow it, a subclass is required from level 3, and Ability Score Improvements (`asi` in the spec) are validated against the ASI levels reached. Multiclassing is not supported. VK: `/персонаж создать` points to the panel wizard.
- **Character sheets** — open a Dice20-inspired browser sheet with HP, AC, initiative, speed, ability scores, attacks, saving throws, proficiencies, features, inventory, coins, resources, companions, level history and biography. Upload a JPG, PNG or WebP portrait (up to 8 MB) either in this panel or directly as a VK photo message after selecting the character with `/персонаж выбрать ID`; the bot validates and converts it to a 1024 px WebP thumbnail stored locally in `data/character_portraits/`. The same avatar appears in the character roster and character sheet in the web panel. Upload a Dice20 v1 `.json` export into the selected existing VK character; the import keeps the VK owner and PDF fields, stores the original export in `campaign.db`, and maps runtime counters and equipment into the sheet. Spells and optional sections appear only when present in the export. This is a local GM panel feature, not a public player link.
- **Character archive** — archive a player character from the VK bot using `/персонаж удалить`, then choose an ID and confirm with `/персонаж подтвердить удаление` (or cancel with `/персонаж отмена удаления`). The local admin sheet has a separate **В архив** action that requires the exact character name. Archiving hides the character from active lists and clears its active selection, while retaining the complete record in `character_archive`. Archived characters can be restored without losing campaign state: in VK via `/персонаж восстановить [ID]`, or in the panel's archive list (**Восстановить** button). Restoring never auto-selects the hero; choose them again with `/персонаж выбрать ID`.
- **Adventure import** — upload PDF, DOCX, TXT or Markdown, ask the selected model to extract a campaign draft, inspect extracted NPC stats and warnings, then import locations and NPCs into \`data/realmai.db\`. An optional VK \`peer_id\` binds the imported campaign to the conversation. Before importing, every NPC draft carries a structured stat-block editor (tier, archetype, AC, HP, CR, attacks JSON) backed by `POST /api/adventures/<id>/statblock`; invalid fields are reported by name. Imported blocks are normalized first (Russian/legacy key aliases, damage types) and a valid block fills missing flat HP/AC fields.
- **Turnkey adventure generation** — the same panel generates a ready-to-play draft from a theme (`POST /api/adventures/generate`, offline deterministic templates or via the selected model with offline fallback): locations with a repaired bidirectional graph, a quest-giver NPC, a merchant baseline and an enemy with a validated library stat block. The draft then flows through the usual preview → stat-block editing → import path.
- **Illustrations** — character sheets have a **🎨 Иллюстрация** action (`POST /api/characters/<id>/illustration`) that generates portrait art and adopts it as the portrait, plus a generic `POST /api/illustrations/generate` for scenes/covers served from `/illustrations/…`. The backend is chosen by `REALM_IMAGE_PROVIDER`: `comfyui` generates locally for free via a running ComfyUI (`COMFY_BASE_URL` default `http://127.0.0.1:8188`, `COMFY_MODEL` default `Juggernaut-XL_v9_RunDiffusionPhoto_v2.safetensors`); `vega` uses VEGA/Seedream (`VEGA_API_KEY`, `VEGA_BASE_URL`, `REALM_IMAGE_MODEL` default `bytedance-seed/seedream-4.5`, `REALM_IMAGE_RESOLUTION` default `2K`); `openai` uses an OpenAI-compatible `REALM_IMAGE_API_KEY`/`REALM_IMAGE_BASE_URL`/`REALM_IMAGE_MODEL` endpoint; with nothing configured (or `local`) a deterministic offline stylized render is produced. Neural output is labelled `provider: "ai"`, the offline render `provider: "local"`. External backends may return JPEG, so the bytes are re-encoded to PNG before the VK photo upload.

Missing NPC stats are flagged and replaced by conservative temporary values so the database remains valid; always review warnings and correct imported values before play. Advanced stat-block fields beyond the editor's form (phases, legendary actions, signature abilities) remain editable as JSON in the NPC editor. Scanned adventure PDFs without a text layer need OCR support before import.

The panel stores non-secret model settings in ignored \`data/ai_provider.json\`. API keys remain in ignored \`.env\` with restrictive file permissions. The panel binds to \`127.0.0.1\` only and has no remote-login mechanism; do not expose its port to the internet.

## Commands kept from the VK bot

- `/помощь` — show all player commands
- `/сессия начать` / `/сессия завершить` — open or close the game session; any player can start or end the table session
- `/сессия статус` — show session status
- `/сессия итоги` — deterministic campaign chronicle since the previous recap (journal, quests, party, relationships)
- `/мастер откат` — roll the campaign back to the snapshot taken before the last exploration turn (unavailable during combat); `/мастер снимок [label]` — manual snapshot
- `/мастер <действие>` — send an action to the AI game master; the first action opens a session automatically. If the model is unavailable, the turn is saved to a persistent queue instead of being lost
- `/мастер очередь` — replay turns queued during a model outage (older queued turns also replay automatically before a new `/мастер` action)
- `/бой начать NPC1, NPC2` — ask the bot to start an encounter
- **Присоединиться к бою** — a contextual keyboard button for other party members; pressing it rolls initiative and adds only that character to the active encounter
- `/бой помощь` — the full list of combat commands, grouped by action / bonus action / movement / reaction
- `/бой статус` — show initiative, HP and AC; a dying ally is flagged with the command that saves them
- `/бой атака ИМЯ_NPC` — request an attack with the equipped main-hand weapon
- `/бой помощь ИМЯ_NPC` — the Help action: an ally's next attack on that target has advantage
- `/бой стабилизировать ИМЯ_СОЮЗНИКА` — spend your action on a Medicine (DC 10) check to stop a dying ally's death saves; a contextual **🩹 Спасти** keyboard button appears while an ally is dying
- `/бросок атака 15` — submit the physical d20 result (two values when advantage/disadvantage applies)
- `/бросок урон 6` — submit the physical weapon-damage dice total
- `/бой защита` / `/бой пропустить` — defend or end the current turn
- `/бой завершить` — ask the bot to end an encounter early
- `/персонаж` — list characters
- `/персонаж импорт` — import a PDF sheet
- `/персонаж выбрать ID` — select a character
- `/персонаж фото` — request portrait upload; then send the photo as a separate VK message. After `/персонаж фото`, the next photo sent within 10 minutes is saved as that character's avatar; ordinary photos in chat do not change portraits. You can also send a photo with `/персонаж фото` as its caption.
- `/персонаж восстановить` / `/персонаж восстановить ID` — list archived characters or restore one (campaign state is preserved; select the hero again afterwards)
- `/факт список` — show canon facts
- `/факт журнал [торговля|лут|слух|квест]` — show the typed campaign journal (completed purchases are recorded automatically)
- `/квест` — active quests with per-objective progress; `/квест выполнить ID` — report a quest in; `/квест провал ID` — mark it failed
- `/бросок 13` — submit a physical d20 result for an outstanding check

A stray space after the slash is repaired before routing: `/ мастер выкапываю сундук`
is handled as `/мастер выкапываю сундук` instead of being silently dropped (it is a
common phone typo). Only messages that already begin with `/` or `!` are touched.

Physical effort asks for an Athletics check: digging («выкапываю сундук», «раскапываю
могилу») always, and forcing a heavy object («ломаю сундук топором», «отжимаю люк»,
«сдвигаю плиту») when the object is named. Negated actions and light actions
(«ломаю печать на письме») still request no roll, and lockpicking stays Sleight of Hand.

## Quest objectives tracked by the bot

A quest handed out by an NPC is parsed deterministically into measurable
objectives, so the table does not have to self-report progress:

- `победить` — an enemy named in the quest falls in combat;
- `получить` — the item is picked up in a scene or bought from a merchant;
- `добраться` — the party reaches the named location;
- `поговорить` — the named NPC speaks to the party.

Russian wording is parsed by code, never by a model: «Убей 5 волков в лесу»
becomes one `победить` objective with a count of 5, and «Убить трёх гоблинов
и принести их знамя» becomes two. Counts accept digits and words («трёх»).
Matching tolerates Russian inflection (`волков` ↔ `Серый волк`,
`старого замка` ↔ `Старый замок`) but rejects merely similar words
(`волков` ≠ `Волшебник`).

`/квест` shows each objective with `⬜`/`✅` and a counter. When every
objective is closed, `/квест выполнить ID` pays the reward immediately —
the bot already saw the work done. When objectives are still open, the bot
shows its records and asks for an explicit confirmation instead of paying
out silently; the heuristic never permanently blocks a reward. A quest whose
wording carries no measurable objective («Помоги жителям деревни») keeps the
original two-step confirmation flow unchanged.

## Social checks against NPC attitude

Persuasion, Deception, Intimidation and Performance declared through
`/мастер` are resolved as checks whose DC depends on the NPC's attitude to
the acting character (DMG attitude scale), and whose outcome moves that
attitude:

- hostile +5, unfriendly +3, neutral 0, friendly −3, allied −5, snapped back
  onto the canonical 5/8/10/12/15/18 scale;
- a successful Persuasion warms the relationship, a caught lie costs more
  than a successful one gains, and Intimidation gets compliance while
  damaging the relationship either way;
- the relationship score already drives merchant prices and reputation, so a
  social win has mechanical consequences beyond the scene.

The NPC is identified by name among those present in the scene. If the line
names nobody present, or names two NPCs at once, the attitude modifier is not
applied and the check keeps its inferred difficulty.

## Bot as the game master

The VK community bot is the only Dungeon Master. No human VK account needs a master role, and `VK_MASTER_IDS` is not used. Players can start a session or request an encounter; the bot handles the game narrative, NPCs and supported combat mechanics. The first `/мастер <действие>` message also opens the session automatically, so players do not need to configure a human game master.

Players cannot directly set HP, maximum HP, gold, merchant prices or confirmed world facts. Those are controlled by the bot's game logic. The session flag is stored in `campaign.db` and survives bot restarts.

## VK combat adapter

VK combat uses the existing RealmAI `CombatState`, initiative, turn advancement, weapon modifiers, conditions, HP/death handling, NPC AI and combat finalisation. The player who starts an encounter is included automatically; other party members are not pulled into combat and may join using the contextual **Присоединиться к бою** keyboard button. Joining rolls initiative and inserts that character into the active order without interrupting an attack or damage roll already in progress. The interface uses text commands plus an always-visible persistent VK reply keyboard. A contextual digital-roll button is added to that keyboard while a skill check, attack or damage roll is pending. Players can use physical attack and damage dice as the default, or explicitly press the digital-roll fallback button when they do not have dice available. Digital rolls use the same dice expressions and combat resolution path as physical results; attack advantage/disadvantage rolls two d20s when required, and damage rolls use all applicable damage expressions. A digital roll is never generated until the player presses its button. NPCs use the engine's automated dice and NPC turn logic.

The first VK adapter supports initiative, main-hand weapon attacks, damage, Dodge/Defend, skipping a turn, NPC turns, death saves, HP synchronisation and combat end. It reads race, class and ability scores from the imported PDF and recognises the complete current race/class index on dnd.su, including setting-specific and Homebrew entries.

The character catalogue contains the listed published races and origins (including MPMM, Spelljammer, Planeshift, UA and Midgard entries) plus the Homebrew entries visible on dnd.su. It also contains all 13 standard classes, 3 sidekick classes and 15 Homebrew classes. Standard classes have class hit dice, saving throws, skill choices and baseline weapon support; common spellcasters use their class spell-slot progression, including Warlock pact slots.

Important limits: the catalogue is broader than the automated rules. Imported ability scores are kept as shown on the sheet; new race entries do not silently add ability bonuses. Races without a dedicated movement profile use a conservative Medium/30 ft. baseline, and source-specific traits such as swim, natural weapons, resistances or special senses are not all automated (fairy/aarakocra flight is: flying movers avoid opportunity attacks from grounded foes and are marked in combat status). Homebrew classes and sidekicks receive generic baseline combat profiles, not their complete source-specific class progression. VK combat still does not expose every spell, reaction, movement rule, subclass ability or class feature, so this is not yet a full rules adjudicator. Extra Attack (martials from 5th level, fighters three attacks from 11th and four from 20th), zone-based area spells, companions from active sheet creatures, panel-authored custom abilities with preset effects, structured homebrew spells from imported sheets, crafting, training and faction clocks are supported. Subclass mechanics beyond the first five now include Frenzy and Mindless Rage (Berserker), Cutting Words (Lore Bard), Fast Hands (Thief), Sculpt Spells/Potent Cantrip/Empowered Evocation/Overpowering Spells (Evoker), Natural Recovery (Circle of the Land), Sacred Weapon (Oath of Devotion), Open Hand Technique (Open Hand Monk) and Alchemical Savant (Alchemist); the three previously unmodelled spell riders (Toll the Dead's extra die against damaged targets, Frostbite's next-attack disadvantage, Ray of Enfeeblement's halved Strength damage) are also implemented. Weapon Mastery properties are recorded for catalog weapons, with Vex, Topple, Graze, Sap, Push (grid), Slow (−10 ft), Cleave (follow-up attack on a kill) and Nick (bonus-action light-weapon attack without the ability modifier, `/бой вторая-атака`) mechanized. Remaining subclass features (Retaliation is mechanized; Peerless Skill, Second-Story Work, Use Magic Device and a few others remain flavor records). After an enemy misses a player who knows Shield, a 60-second timed reaction window opens with contextual Shield/skip keyboard buttons. Exploration turns run background world ticks: disposition inferred from the NPC's shown reply, NPC goal rolls journalled as rumors, and faction clocks advancing on natural 20s. `/мастер карта` sends the campaign world map as a VK photo (also auto-attached when the party changes location), and `/мастер иллюстрация` sends a generated scene illustration.

## Character, wallet and trade commands

- `/персонаж состояние` — view current HP, wallet balance and purchased items
- `/персонаж предмет добавить НАЗВАНИЕ` / `убрать НАЗВАНИЕ` — manage your inventory list. A place or building is refused ("склеп Рэйвенкрофтов", "старая башня"): the decision looks at the name's head word, so "ключ от склепа", "карта города" and "вода из колодца" are still accepted. `убрать` accepts anything, so an already-stored entry can be cleaned up
- `/кошелёк` — view the wallet and overall reputation
- `/торговля список` — list merchant offers; prices are dynamic (reputation with that NPC ±25%, +5% scarcity per previous purchase of the same item, capped)
- `/торговля купить ID` — buy an offered item, debit gold and add it to the purchased-items list (completed trades warm relations with the merchant)
- `/отношение [ИМЯ]` / `/репутация` — view per-NPC relationship scores and overall reputation; scores move only from game events (trade, quest completion/failure), never from player commands

HP, maximum HP, gold and merchant offers are not manually editable by players; the bot controls those through game events.

Gold is held in one wallet table. On first access, an existing `game_state.gold` value is imported once if a wallet balance does not already exist. Character PDF data and the original `campaign.db` are preserved.

## Important scope boundary

This is the first safe integration pass. RealmAI's current rules modules remain a partial 5e implementation, not a complete D&D 2024 implementation. The expanded dnd.su catalogue makes published, setting-specific and Homebrew characters importable and mechanically constructible for basic VK combat, but it does not imply that every listed racial trait or class feature is automated. The project uses the AI and exploration pipeline and the VK combat adapter for supported weapon attacks, NPC turns, HP and death handling. Full spellcasting, movement, reactions, weapon mastery, subclass abilities and many class/race features are still not implemented in the VK interface. It does not silently convert incomplete PDF character data into mechanical character records, and it does not replace player attack/damage dice with bot-generated rolls.

For full 2024 combat integration, the character sheet schema, weapon mastery, classes/subclasses, feats, spellcasting and external dice pause/resume need to be implemented and tested as a separate phase.

## Database safety

- Existing `campaign.db` is not migrated or replaced.
- RealmAI writes to a separate `data/realmai.db`.
- The mapping table `realm_vk_campaigns` is added to the existing SQLite database without deleting old data.
- Back up both databases before changing versions, and restore with one command (integrity-checked, with a pre-restore safety copy):

```bash
python scripts/backup_databases.py --vk-db campaign.db --realmai-db data/realmai.db
python scripts/backup_databases.py restore backups/<timestamp> --vk-db campaign.db --realmai-db data/realmai.db
```

## Optional components

- The live VK runtime needs only `requirements.txt`. `discord.py` is **not** required (the `bot/cogs|views|embeds` Discord frontend is legacy upstream code and is not started), and neither is `chromadb` (semantic memory stays disabled in the VK integration).
- Tesseract OCR (Russian + English data) is optional and only needed for scanned/image-only PDF character sheets; fillable and text-layer PDFs work without it.
