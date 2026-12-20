#!/usr/bin/env bash
# =====================================================================
# Jarvis — mise à jour sur le serveur
#
#   cd /opt/jarvis && sudo bash scripts/update-server.sh
#
# Récupère la dernière version de main, met à jour les dépendances,
# règle Ollama (scripts/ollama-setup.sh), redémarre le service et
# vérifie qu'il répond.
# =====================================================================

set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
BRANCH="${BRANCH:-main}"

[ "$(id -u)" -eq 0 ] || { echo "Lancez avec sudo : sudo bash scripts/update-server.sh" >&2; exit 1; }
cd "$APP_DIR"

PORT=$(grep -E '^JARVIS_PORT=' .env 2>/dev/null | cut -d= -f2)
PORT="${PORT:-8765}"

BEFORE="${JARVIS_UPDATE_FROM:-$(git rev-parse --short HEAD)}"
git fetch --quiet origin "$BRANCH"
git checkout --quiet "$BRANCH"
git merge --quiet --ff-only "origin/$BRANCH"
AFTER=$(git rev-parse --short HEAD)

# Ce script a changé avec la mise à jour : la suite se fait avec la nouvelle version
if [ -z "${JARVIS_UPDATE_FROM:-}" ] && [ "$BEFORE" != "$AFTER" ] \
   && ! git diff --quiet "$BEFORE" "$AFTER" -- scripts/update-server.sh; then
  JARVIS_UPDATE_FROM="$BEFORE" exec bash "$APP_DIR/scripts/update-server.sh" "$@"
fi

if [ "$BEFORE" = "$AFTER" ]; then
  echo "Déjà à jour ($AFTER)."
else
  echo "Mise à jour $BEFORE → $AFTER"
  git log --oneline "$BEFORE..$AFTER" | sed 's/^/  /'
fi

.venv/bin/pip install -q -r requirements-server.txt
# Ollama : plusieurs questions à la fois + modèle d'embeddings (mémoire par le sens)
bash "$APP_DIR/scripts/ollama-setup.sh"
systemctl restart jarvis

for _ in $(seq 1 30); do
  curl -fsS "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && break
  sleep 1
done
if HEALTH=$(curl -fsS "http://127.0.0.1:$PORT/health" 2>/dev/null); then
  echo "✅ Jarvis $AFTER répond : $HEALTH"
else
  echo "✘ Jarvis ne répond pas. Journal : journalctl -u jarvis -n 50" >&2
  exit 1
fi
