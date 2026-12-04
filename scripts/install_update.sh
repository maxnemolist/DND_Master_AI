#!/usr/bin/env bash
set -Eeuo pipefail

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET_DIR="${1:-$HOME/DND_Master_AI}"

if [[ ! -d "$TARGET_DIR" ]]; then
  echo "Не найдена папка существующего бота: $TARGET_DIR" >&2
  echo "Укажи путь: $0 /полный/путь/к/DND_Master_AI" >&2
  exit 1
fi

if [[ "$SOURCE_DIR" == "$TARGET_DIR" ]]; then
  echo "Скрипт нужно запускать из распакованного архива, указав папку старого бота." >&2
  exit 1
fi

STAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP_DIR="${TARGET_DIR}.backup_${STAMP}"
mkdir -p "$BACKUP_DIR"

ITEMS=(
  main.py app ai bot db engine memory world scripts tests requirements.txt README.md
  .gitignore .env.example INTEGRATION_TEST_REPORT.md
  REALMAI_ARCHITECTURE.md REALMAI_UPSTREAM_README.md REALMAI_LICENSE
)

# Backup only source items that will be overlaid. The live .env, campaign.db,
# PDFs and previous virtual environments are not copied over or modified.
for item in "${ITEMS[@]}"; do
  if [[ -e "$TARGET_DIR/$item" ]]; then
    cp -a "$TARGET_DIR/$item" "$BACKUP_DIR/"
  fi
done

for item in "${ITEMS[@]}"; do
  if [[ -e "$SOURCE_DIR/$item" ]]; then
    cp -a "$SOURCE_DIR/$item" "$TARGET_DIR/"
  fi
done

# Reuse an existing Python 3.12 venv. Never replace an older .venv; create a
# separate environment so the previous installation remains recoverable.
VENV_DIR=""
if [[ -x "$TARGET_DIR/.venv/bin/python" ]] && \
   "$TARGET_DIR/.venv/bin/python" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,12) else 1)' 2>/dev/null; then
  VENV_DIR="$TARGET_DIR/.venv"
else
  PY312="$(command -v python3.12 || true)"
  if [[ -z "$PY312" ]]; then
    echo "Нужен Python 3.12+. Исходники скопированы; старые .env и базы не затронуты." >&2
    echo "Резервная копия исходников: $BACKUP_DIR" >&2
    exit 1
  fi
  VENV_DIR="$TARGET_DIR/.venv-realm-${STAMP}"
  "$PY312" -m venv "$VENV_DIR"
fi

"$VENV_DIR/bin/python" -m pip install --upgrade pip
"$VENV_DIR/bin/python" -m pip install -r "$TARGET_DIR/requirements.txt"

cd "$TARGET_DIR"
"$VENV_DIR/bin/python" -m compileall -q main.py app ai bot db engine memory world
"$VENV_DIR/bin/python" - <<'PY'
import importlib
for module in (
    "main", "app.characters", "app.world", "app.realm_service",
    "bot.game_session", "bot.action_pipeline", "bot.pipeline.orchestrator",
    "ai.language", "ai.narrator", "db.database",
):
    importlib.import_module(module)
print("Проверка импорта: OK")
PY

"$VENV_DIR/bin/python" -m unittest discover -s tests -v

cat <<EOF

Обновление файлов завершено.
Резервная копия исходников: $BACKUP_DIR
Python-окружение: $VENV_DIR

Следующие действия:
  cd "$TARGET_DIR"
  source "$VENV_DIR/bin/activate"
  python main.py

Существующие .env и campaign.db не заменялись.
EOF
