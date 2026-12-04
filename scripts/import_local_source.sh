#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR="${1:-$HOME/DND_Master_AI}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXPECTED_REMOTE="maxnemolist/DND_Master_AI"

if [[ ! -d "$SOURCE_DIR" ]]; then
  echo "Не найдена папка исходников: $SOURCE_DIR" >&2
  exit 1
fi

if ! git -C "$REPO_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "Скрипт нужно запускать внутри клона DND_Master_AI." >&2
  exit 1
fi

REMOTE="$(git -C "$REPO_DIR" remote get-url origin)"
if [[ "$REMOTE" != *"$EXPECTED_REMOTE"* ]]; then
  echo "origin указывает не на $EXPECTED_REMOTE: $REMOTE" >&2
  exit 1
fi

if ! command -v rsync >/dev/null 2>&1; then
  echo "Установи rsync: sudo apt install rsync" >&2
  exit 1
fi

rsync -a \
  --exclude='.git/' \
  --exclude='.gitignore' \
  --exclude='.env' --include='.env.example' --exclude='.env.*' \
  --exclude='campaign.db*' --exclude='*.db' --exclude='*.sqlite' --exclude='*.sqlite3' \
  --exclude='data/' --exclude='logs/' \
  --exclude='.venv/' --exclude='.venv-*/' --exclude='venv/' \
  --exclude='__pycache__/' --exclude='*.py[cod]' --exclude='.pytest_cache/' \
  --exclude='*.pdf' \
  --exclude='*backup*' --exclude='*backup*/' --exclude='*.bak' --exclude='*.before*' \
  --exclude='.DS_Store' \
  "$SOURCE_DIR/" "$REPO_DIR/"

git -C "$REPO_DIR" add -A
echo
echo "Будут отправлены файлы:"
git -C "$REPO_DIR" status --short
echo
read -r -p "Создать коммит и отправить в GitHub? [y/N] " ANSWER
if [[ "$ANSWER" != "y" && "$ANSWER" != "Y" ]]; then
  echo "Отменено. Файлы остались подготовлены в staging; ничего не отправлено."
  exit 0
fi

if git -C "$REPO_DIR" diff --cached --quiet; then
  echo "Нет изменений для отправки."
  exit 0
fi

git -C "$REPO_DIR" commit -m "Import current DND bot source"
git -C "$REPO_DIR" push -u origin "$(git -C "$REPO_DIR" branch --show-current)"
echo "Готово: исходный код отправлен в GitHub."
