# Safe deployment: campaign and character-state upgrade

This upgrade adds campaign-owned dialogue, facts, character progression, trade state and campaign-manager metadata. The migration is additive; existing character JSON and legacy tables are retained.

## Before updating the running bot

1. Stop the VK bot and admin panel so no writes are in flight.
2. From the repository root, create consistent backups of both SQLite databases:

   ```bash
   python scripts/backup_databases.py \
     --vk-db campaign.db \
     --realmai-db data/realmai.db \
     --output-dir backups
   ```

3. Keep the printed backup directory. Do not delete or rename the old databases.

## Update and verify

After the stacked pull requests have been merged in order, update the local checkout:

```bash
git pull
source .venv/bin/activate
pip install -r requirements.txt
python -m compileall -q main.py app ai bot db engine memory world
python -m pytest -q
```

Run the read-only shadow audit against the live database paths:

```bash
python scripts/audit_unified_state.py \
  --vk-db campaign.db \
  --realmai-db data/realmai.db \
  --output backups/campaign-state-audit.json
```

The audit creates temporary snapshots and reports campaign references, character-state ownership, campaign messages/facts and trade rows. It does not modify the source databases.

Only after backups, tests and audit are reviewed should the bot and admin panel be started again. The first startup creates new tables and nullable columns; it does not delete the old JSON or legacy tables.

## Rollback

Stop the bot and panel first. Preserve the failed-upgrade databases for diagnosis, then restore both database backups together. Do not restore only one database: VK character data and RealmAI campaign state must remain from the same backup point.
