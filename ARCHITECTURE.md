# Архитектура D&D Master AI

## Обзор

```text
VK Long Poll (main.py)
  -> команды персонажа/сессии/экономики/фактов (app/*)
  -> исследование: app/realm_service.py -> bot.action_pipeline -> PipelineRunner/orchestrator
  -> бой VK: app/vk_combat.py -> engine.combat (физические броски игрока)
  -> legacy fallback / combat-spell turn: record_external_turn -> memory (exchanges)

Локальная панель (admin_server.py, 127.0.0.1)
  -> кампании/NPC/локации RealmAI (data/realmai.db)
  -> персонажи/импорт Dice20/портреты (campaign.db)
  -> настройки AI-провайдера (data/ai_provider.json, ключ только в .env)

Детерминированный движок (engine/*): dice, combat, conditions, character, inventory, spells, npc_ai, npc_library (бестиарий/NPC archetypes)
LLM-слой (ai/*): interpreter, narrator, world/NPC/story генераторы, provider client
Память (memory/*): sliding window/summaries/context assembly; semantic/Chroma опционален
```

## Процессы

- `run.py` запускает `admin_server.py` и `main.py` как подпроцессы и останавливает оба по `Ctrl+C`.
- `main.py` держит VK Long Poll, инициализирует таблицы/сессии и маршрутизирует события по attachments и командам.
- `admin_server.py` — `ThreadingHTTPServer` только на localhost; HTML/JS встроены в `HTML_PAGE`.

## VK runtime

`app/characters.py` хранит исходный лист персонажа и campaign overlay; там же long/short rest и зелья лечения. `app/party.py` собирает состав по `campaign_members` и campaign-specific active character. `app/checks.py` детерминированно определяет skill checks. `app/economy.py` ведёт золото/инвентарь/торговлю: при наличии кампании — в overlay, без кампании — в legacy wallet; завершённая покупка пишется в типизированный журнал фактов. `app/vk_sessions.py` хранит флаг игровой сессии по `peer_id`. `app/world.py` и `app/campaign_memory.py` разделяют legacy peer-историю и campaign-owned messages/facts; журнал (торговля/лут/слух/квест) — категории поверх тех же фактов. `app/turn_queue.py` — outbox `pending_turns`: ход мастера пишется в очередь до вызова модели и удаляется после отправки ответа, поэтому недоступность провайдера не теряет ход; `/мастер очередь` и авто-доигрывание старых ходов перед новым. `app/relationships.py` (Этап 5) — отношения персонаж–NPC (`npc_relationships`: campaign+character+NPC, score −100..100): репутация = среднее по известным NPC, меняется событиями (покупка +2, квест ±10) и питает динамические цены экономики (`base_price_gp` × фактор репутации 0.75..1.25 × дефицитность +5%/покупку кап +50%, пересчёт при листинге). `app/adventure_generator.py` генерирует драфты приключений «под ключ» в том же формате, что и импорт загруженных файлов (офлайн-шаблоны или LLM + нормализация графа/статблоков); `app/statblock_editor.py` — структурированная нормализация/валидация/слияние правок статблоков для импорта и редакторов панели; `app/illustrations.py` — генерация иллюстраций (внешний image-API при `REALM_IMAGE_API_KEY`, иначе детерминированный локальный рендер с честной меткой `provider="local"`). Этап 6 поверх этого: `app/campaign_package.py` — переносимый дамп кампании обеих БД (основа экспорта/импорта пакета и снимков), `app/snapshots.py` — снимки перед ходами исследования (`/мастер откат`, до 10 на беседу, потребляемые при откате; в бою запрещён), `app/recap.py` — детерминированная хроника сессии с водяными знаками (`/сессия итоги`, без LLM). Этап 7: `app/character_builder.py` — конструктор персонажа 1 уровня в стиле Dice20 поверх движковых каталогов dnd.su (117 рас / 31 класс, русские имена из алиасов VK-билдера); собирает `characters.data` в форме Dice20-импорта, панельный мастер — в `admin_server` (`/api/builder/catalog`, `/api/characters/create`).

## RealmAI pipeline

`app/realm_service.py` кэширует `GameSession` по `peer_id`, но переиспользует кэш только если привязка `realm_vk_campaigns` всё ещё указывает на ту же кампанию. Исследование идёт через `ActionPipeline`/`PipelineRunner`: интерпретатор, детерминированное разрешение, нарратор, beat progression и auto-checkpoint `persist_session`. Ходы вне pipeline (legacy combat/spell) сохраняются через `record_external_turn` в exchanges и обновляют `interaction_count`. Обыск (`SEARCH`) — явная проверка Расследования/Восприятия в resolve-стадии; её результат детерминированно открывает скрытые ловушки/секреты локации (`world/interactions.resolve_search`), нарратор не может выдать находку без успешной проверки.

## Бой

VK-бой — текстовый адаптер поверх `engine/combat.py`: игрок бросает физические d20/урон или жмёт цифровую кнопку; бот ведёт инициативу, ходы NPC, HP/death saves и финализацию. NPC-атаки используют stat block (`resolve_npc_attack`), сигнатуры фильтруются через сопротивления цели, DEFEND накладывает `DODGING`, а prone даёт преимущество только melee-атаке в радиусе 5 футов (ranged и melee вне зоны получают disadvantage). Отход доступен командой `/бой отход` и ставит флаг непровоцирования атак по возможности; перемещение по зонам — `/бой идти ЗОНА`, зональные теги cover/elevated/obscured учитываются движком, Help/Grapple/Shove/Escape/Stand up и ручная реакция Shield доступны как боевые команды VK. Состояние персонажа после боя пишется обратно в campaign overlay по стабильным `vk_user_id + character_id`.

## Изоляция кампаний и владение состоянием

- Привязка транспорта к доменной кампании: `campaign.db.realm_vk_campaigns(peer_id -> campaign_id)`, целевой объект живёт в `data/realmai.db.campaigns`.
- Исходная карточка персонажа глобальна по `vk_user_id`; изменяемое состояние в кампании хранится в `campaign_character_states` и накладывается поверх карточки.
- Campaign active character хранится в `campaign_active_characters`; legacy `active_characters` остаётся read-only fallback-миграцией для старых выборов и больше не превращается в campaign selection автоматически.
- История и факты: authoritative store в campaign-контексте — `campaign_messages`/`campaign_world_facts`; legacy peer-таблицы — только миграционный источник (копируются один раз при первой привязке, дальше кампания владеет своими строками), `exchanges` RealmAI — внутренняя история пайплайна. Дедупликация повторных ходов при ретрансляции VK-событий остаётся открытым пунктом TODO.
- Экономика в campaign-контексте пишется в overlay (`gold`, inventory, offers/ledger с `campaign_id`), legacy wallet — только recovery/fallback источник.

## Базы данных

- `campaign.db`: SQLite ad-hoc таблицы из `app/*` и `main.py`; `schema_meta.schema_version` — bootstrap-штамп текущей схемы; FK-объявлений нет, есть индексы под горячие запросы (messages/facts/offers/ledger/inventory), целостность ссылок проверяется read-only `audit_character_db()` (в т.ч. на backup-копиях).
- `data/realmai.db`: SQLAlchemy-модели (`db/models.py`), репозитории, `schema_version=1`, FK с каскадом при включённой pragma в engine-соединениях.
- Междокументная связь campaign.db → realmai.db не является настоящим FK; целостность поддерживается кодом и аудитами.

## Конфигурация и провайдеры

- Секреты: локальный `.env` (`VK_TOKEN`, `VK_GROUP_ID`, ключи провайдеров) — не коммитится.
- Несекретные настройки AI: `data/ai_provider.json` (игнорируется Git).
- Провайдеры: Ollama по умолчанию; VEGA и generic OpenAI-compatible — через `ai/provider_config.py` и `ai/client.py`. Настройки перечитываются перед запросами модели.
- Надёжность/скорость: `ai/client.py` ведёт процессные метрики (вызовы/ошибки/средняя латентность/кэш-хиты, отдаются в `/api/health` как `ai_metrics` — панель и бот отдельные процессы, счётчики локальны для процесса) и TTL-кэш идентичных запросов на клиент (`REALM_LLM_CACHE_TTL_SECONDS`, по умолчанию 300, до 256 записей). Недоступность модели в VK-пути не теряет ход благодаря outbox-очереди `app/turn_queue.py`.
- Backup/restore: `scripts/backup_databases.py` (backup по умолчанию, `restore <папка>` — integrity-check, страховочная pre-restore копия, атомарная замена).

## Legacy и опциональные части

- Discord `bot/bot.py`, `bot/cogs/*`, `bot/views/*`, `bot/embeds/*`, `combat_turn_manager` не стартуют живым VK-ботом; нужен только если поднимать старый Discord frontend.
- `memory/semantic.py` требует `chromadb`; в VK-интеграции семантика намеренно отключена, импорты защищены.
- `party_adventure/` не подключён к живому runtime.
- OCR Tesseract опционален для image-only PDF.
