#!/usr/bin/env bash
# Автоматический PR: ветка → коммит → push → PR → auto-merge после зелёного CI.
# Использование: scripts/ship.sh "сообщение коммита" [имя ветки]
set -euo pipefail

message="${1:?usage: scripts/ship.sh \"commit message\" [branch]}"
branch="${2:-auto/$(date -u +%Y%m%d-%H%M%S)}"
root="$(git rev-parse --show-toplevel)"
cd "$root"

if ! gh auth status >/dev/null 2>&1; then
  echo "Нужна авторизация GitHub: gh auth login --web" >&2
  exit 1
fi

current="$(git branch --show-current)"
if [ "$current" != "main" ]; then
  echo "Переключитесь на main (сейчас: $current)" >&2
  exit 1
fi

if [ -z "$(git status --porcelain)" ]; then
  echo "Нет изменений для коммита" >&2
  exit 1
fi

git fetch --quiet origin main
git switch -c "$branch"
git add -A
git commit -m "$message"
git push -u origin "$branch"

pr_url="$(gh pr create --base main --head "$branch" \
  --title "$message" \
  --body "Автоматический PR: $message. Проверки запущены CI/CodeQL.")"
pr="${pr_url##*/}"
case "$pr" in
  ''|*[!0-9]*) echo "Не удалось определить номер PR: $pr_url" >&2; exit 1 ;;
esac
gh pr merge "$pr" --squash --delete-branch --auto

echo "PR #$pr создан, auto-merge включён."
echo "Статус: gh pr checks $pr --watch"
