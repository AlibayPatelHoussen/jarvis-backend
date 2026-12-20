#!/usr/bin/env bash
# =====================================================================
# Jarvis — réglages d'Ollama (lancé par install-server.sh et update-server.sh)
#
#   cd /opt/jarvis && sudo bash scripts/ollama-setup.sh
#
#   1. Batching : Ollama traite plusieurs questions à la fois, regroupées
#      dans le même passage du modèle (OLLAMA_NUM_PARALLEL : 4 dès 16 Go de
#      RAM, 2 dès 8 Go, sinon 1). Réglé par un fichier à part
#      (/etc/systemd/system/ollama.service.d/jarvis.conf) ; Ollama n'est
#      redémarré que si ce réglage change.
#   2. Mémoire par le sens : télécharge le modèle d'embeddings, sauf avec
#      JARVIS_SEMANTIC=off dans .env. OLLAMA_EMBED_MODEL=auto : bge-m3
#      (≈ 1,2 Go) dès 12 Go de RAM, sinon granite-embedding:278m (≈ 560 Mo).
#      Sur une machine de moins de 12 Go, un ancien « bge-m3 » est remplacé
#      par auto (bge-m3:latest pour le garder).
#
# Options : PARALLEL=N (forcer le nombre), EMBED_MODEL=nom
# Peut être relancé sans risque. Un échec ici n'empêche jamais Jarvis de
# marcher : sans modèle d'embeddings, il retrouve les notes par mots.
# =====================================================================

set -uo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
[ "$(id -u)" -eq 0 ] || { echo "Lancez avec sudo : sudo bash scripts/ollama-setup.sh" >&2; exit 1; }

ok()   { printf '    \033[32m✔\033[0m %s\n' "$*"; }
warn() { printf '    \033[33m!\033[0m %s\n' "$*"; }
env_value() { grep -E "^$1=" "$APP_DIR/.env" 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d "\"'"; }

# ─── 1. Plusieurs questions à la fois ──────────────────────────────
RAM_GB=$(awk '/MemTotal/ {printf "%d", $2/1024/1024 + 0.5}' /proc/meminfo)
if [ -z "${PARALLEL:-}" ]; then
  if [ "$RAM_GB" -ge 16 ]; then PARALLEL=4; elif [ "$RAM_GB" -ge 8 ]; then PARALLEL=2; else PARALLEL=1; fi
fi
DROPIN_DIR=/etc/systemd/system/ollama.service.d
DROPIN="$DROPIN_DIR/jarvis.conf"
WANT="# Écrit par Jarvis (scripts/ollama-setup.sh) : questions traitées ensemble
[Service]
Environment=\"OLLAMA_NUM_PARALLEL=$PARALLEL\""
if systemctl cat ollama >/dev/null 2>&1; then
  if [ "$(cat "$DROPIN" 2>/dev/null)" != "$WANT" ]; then
    install -d "$DROPIN_DIR" && printf '%s\n' "$WANT" > "$DROPIN"
    systemctl daemon-reload
    if systemctl restart ollama; then
      ok "Ollama : $PARALLEL questions à la fois (RAM : ${RAM_GB} Go)"
    else
      warn "Ollama n'a pas redémarré (systemctl status ollama)"
    fi
  else
    ok "Ollama : $PARALLEL questions à la fois"
  fi
else
  warn "Ollama n'est pas un service systemd : OLLAMA_NUM_PARALLEL non réglé"
fi

for _ in $(seq 1 30); do
  curl -fsS http://127.0.0.1:11434/api/tags >/dev/null 2>&1 && break
  sleep 1
done

# ─── 2. Modèle d'embeddings ────────────────────────────────────────
SEMANTIC="${JARVIS_SEMANTIC:-$(env_value JARVIS_SEMANTIC)}"
case "${SEMANTIC,,}" in
  off|0|non|false) ok "Mémoire par le sens désactivée (JARVIS_SEMANTIC=off)"; exit 0 ;;
esac
if [ -z "${EMBED_MODEL:-}" ] && [ "$RAM_GB" -lt 12 ] && [ "$(env_value OLLAMA_EMBED_MODEL)" = "bge-m3" ]; then
  # bge-m3 + le modèle de discussion + Nexus : trop juste sous 12 Go
  sed -i 's/^OLLAMA_EMBED_MODEL=bge-m3$/OLLAMA_EMBED_MODEL=auto/' "$APP_DIR/.env"
  ok "Moins de 12 Go de RAM : modèle d'embeddings plus léger (OLLAMA_EMBED_MODEL=auto)"
fi
EMBED_MODEL="${EMBED_MODEL:-$(env_value OLLAMA_EMBED_MODEL)}"
case "${EMBED_MODEL,,}" in
  ""|auto) if [ "$RAM_GB" -ge 12 ]; then EMBED_MODEL=bge-m3; else EMBED_MODEL=granite-embedding:278m; fi ;;
esac
case "$EMBED_MODEL" in *:*) TAGGED="$EMBED_MODEL" ;; *) TAGGED="$EMBED_MODEL:latest" ;; esac
if ollama list 2>/dev/null | awk 'NR>1 {print $1}' | grep -qxF -e "$EMBED_MODEL" -e "$TAGGED"; then
  ok "Modèle d'embeddings $EMBED_MODEL déjà présent"
else
  echo "    Téléchargement de $EMBED_MODEL (mémoire par le sens)…"
  if ollama pull "$EMBED_MODEL"; then
    ok "Modèle d'embeddings $EMBED_MODEL téléchargé"
  else
    warn "Échec du téléchargement de $EMBED_MODEL : Jarvis retrouvera les notes par mots."
  fi
fi
exit 0
