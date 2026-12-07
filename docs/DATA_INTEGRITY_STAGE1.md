# Целостность данных между БД (Этап 1 аудита)

В проекте две SQLite-базы, и полной атомарности между ними нет: `campaign.db`
пишется через `sqlite3`-модуль (`app/characters.py` и др.), `data/realmai.db` —
через SQLAlchemy. Этот документ фиксирует, **какая база — источник истины для
каждой сущности** и что происходит при сбое между записями. Полностью атомарный
вариант (один коннект + `ATTACH DATABASE`) — отдельная задача вне Этапа 1.

## Источники истины

| Сущность | Источник истины | Зеркало / производное |
|---|---|---|
| Кампания RealmAI, локации, NPC, story arc, exchanges/summaries | `data/realmai.db` | — |
| Боевое состояние (`combat_state_json`) | `data/realmai.db`, колонка `campaigns.combat_state_json` + `combat_state_version` (CAS при записи) | кэш сессии в памяти бота |
| HP/КЗ персонажа **в бою** | `combat_state_json` (HP комбатантов внутри) | `campaign_character_states.state_json` в `campaign.db` (синхронизируется на каждом persist) |
| HP/КЗ/ресурсы **вне боя** | `campaign_character_states.state_json` (per-campaign overlay) | `characters.data` — исходный лист (PDF/Dice20), в бою не мутируется |
| Временные HP | канонический ключ `temporary_hp` в обоих хранилищах; `temp_hp` — только legacy-алиас при чтении | миграция campaign.db v1→v2 нормализует старые блобы |
| Экономика (кошелёк, инвентарь, сделки) | `campaign.db` (`character_wallets`, `character_inventory`, `trade_*`) | — |
| Привязка VK-беседы к кампании | `realm_vk_campaigns` (в `campaign.db`, зеркало в `campaign_memory`) | — |
| Журнал фактов и история сообщений VK | `campaign.db` (`campaign_messages`, `campaign_world_facts`) | summaries в realmdb |
| Очередь ходов при недоступном провайдере | `campaign.db` (`pending_turns`, outbox) | — |

## Порядок записи боя (`app/vk_combat._persist`)

1. `_sync_player_hp` — абсолютные значения HP пишет в overlay `campaign.db`
   (идемпотентно: повторная запись тех же чисел безопасна).
2. `_journal_pending_combat_events` — дописывает события боя в журнал
   кампании; прогресс хранится в `CombatState.journaled_event_count`.
3. `persist_session` — одна SQLAlchemy-транзакция в realmdb: кампания
   (compare-and-swap по `combat_state_version`), локация, персонажи, NPC,
   story arc. При конфликте версий — `OptimisticLockError`, транзакция
   откатывается целиком.

## Семантика сбоя

- Если шаг 3 упал после шагов 1–2: исключение пробрасывается вызывающему,
  сессия в памяти остаётся авторитетной, а следующее успешное действие
  повторно синхронизирует абсолютные HP и пересохраняет боевое состояние.
  Отката уже записанного в шагах 1–2 нет и не требуется (записи идемпотентны),
  кроме остаточного окна «краш процесса ровно между шагами 2 и 3»: после
  рестарта `journaled_event_count` в realmdb окажется старым, и события,
  уже попавшие в журнал, могут дописаться повторно.
- Если процесс упал до шага 3: бой восстанавливается из `combat_state_json`
  в realmdb, HP персонажей — из overlay (шаг 1 мог успеть записать более
  свежее значение; при загрузке боя значения overlay имеют приоритет для
  билда комбатантов, см. `app/vk_combat._build_player_combatant`).

## Версионирование схем

- `campaign.db`: `schema_meta.schema_version`, миграции в
  `app/characters.init_characters` (forward-only, отказ при более новой
  версии БД). Текущая версия — 2 (нормализация `temp_hp` → `temporary_hp`).
- `data/realmai.db`: `db/migrations.ensure_schema` (создание таблиц,
  добавление недостающих колонок, штамп версии; текущая — 1, колонка
  `campaigns.combat_state_version` добавлена автоматом).
