#!/usr/bin/env bash
# Double-click to start Pécule on your real data and open it in the browser (macOS).
# Closing the Terminal window (or Ctrl+C) stops the app.
set -euo pipefail

# The Desktop shortcut is a symlink to this file: go back to the project folder.
cd "$(dirname "$(readlink "$0" || echo "$0")")"

PORT="${PORT:-8000}"
URL="http://127.0.0.1:${PORT}"

if curl -s --max-time 10 "$URL" | grep -q "Pécule"; then
  echo "Pécule tourne déjà : $URL"
  open "$URL"
  exit 0
fi

if [ ! -x .venv/bin/uvicorn ]; then
  echo "Environnement .venv introuvable : lancer d'abord ./run_demo.sh (voir README)." >&2
  exit 1
fi

# Open the browser once the server answers.
(
  for _ in $(seq 60); do
    if curl -s -o /dev/null --max-time 10 "$URL"; then
      open "$URL"
      break
    fi
    sleep 0.5
  done
) &

echo "Pécule démarre sur $URL   (Ctrl+C pour arrêter)"
exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "$PORT"
