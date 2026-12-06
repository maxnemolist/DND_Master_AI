# Состояние проекта D&D Master AI

Дата среза: 2026-12-06. Ветка: `main`.

## Назначение

Локальный D&D-бот для VK: игровой мастер — бот сообщества. Поддерживаются импорт карточек персонажей (PDF, Dice20 JSON), кампания с изолированным состоянием по `peer_id`/campaign, исследование через RealmAI pipeline, пошаговый бой VK-адаптером поверх детерминированного движка и локальная веб-панель GM.

## Точки входа

- `run.py` — старт веб-панели и VK-бота одним процессом-обёрткой.
- `main.py` — VK Long Poll бот, маршрутизация команд, импорт PDF/Dice20, pending checks/rolls.
- `admin_server.py` — локальная панель на `127.0.0.1:8765` (порт можно задать аргументом).

## Стек и данные

- Python 3.12, `.venv`, зависимости в `requirements.txt`.
- AI по умолчанию: локальный Ollama (`qwen3.5:4b`); также поддерживаются VEGA и OpenAI-compatible провайдеры через `data/ai_provider.json` и ключи в локальном `.env`.
- `campaign.db` — legacy/VK слой: персонажи, campaign overlay состояния, кошелёк/торговля, сообщения и факты, привязки VK↔campaign.
- `data/realmai.db` — RealmAI: кампании, локации, NPC, exchanges/summaries, story arcs, combat state.
- Секреты и базы в Git не трекаются; `.env`, `*.db`, `data/`, `backups/` игнорируются.

## Что исправлено в аудите 2026-12-06

- `find_pdf_attachment` стал null-safe для `ext/title/doc`.
- NPC `DEFEND` теперь накладывает `DODGING`.
- Сигнатурный урон NPC учитывает тип урона и сопротивления/иммунитеты цели.
- Порог фаз босса сравнивается без целочисленного усечения процента.
- Temp HP пишется под обоими ключами (`temp_hp` и `temporary_hp`) в импорте Dice20 и синхронизации боя.
- Повторный Dice20-импорт обновляет уже материализованные campaign overlay состояния персонажа.
- Legacy-ходы (`record_external_turn`) увеличивают и сохраняют `campaigns.interaction_count`.
- Удалён пустой `app/vk_bot.py` и неиспользуемые хелперы surprise-пересортировки инициативы.
- Добавлены индексы для legacy hot paths (`characters`, `messages`, `world_facts`).
- VK NPC-turn guard масштабируется от числа combatants.
- P1: prone учитывает melee/ranged и дистанцию зоны; POST панели требует корректный Origin; локации отбрасывают action-phrase выходы и валидируются на dangling-ссылки; legacy global fallback больше не создаёт campaign selection автоматически.

## Проверка

После правок выполнены:

```bash
python -m compileall -q main.py admin_server.py app ai bot db engine memory world scripts tests
python -m pytest tests -q
```

Результат: **328 passed, 164 subtests passed**.

## Известные ограничения

См. `TODO.md`. Коротко: полный набор заклинаний/реакций/движения в VK ещё не покрыт; Discord-слой в `bot/cogs|views|embeds` является legacy и не запускается живым VK-ботом; ChromaDB/semantic memory опциональна и отключена в VK-интеграции; веб-панель намеренно только локальная и без удалённой авторизации.
