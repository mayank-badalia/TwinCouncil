#!/usr/bin/env bash
#
# Bring the whole of TwinCouncil up, in dependency order, and optionally expose
# it publicly through a cloudflared tunnel.
#
#   ./ops/run.sh          start everything locally
#   ./ops/run.sh --tunnel start everything and publish a public URL
#   ./ops/run.sh --stop   stop everything this script started
#
# Logs land in artifacts/logs/ so a failed start can be diagnosed after the
# fact rather than only being watched live.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOGS="$ROOT/artifacts/logs"
PIDS="$ROOT/artifacts/.pids"
mkdir -p "$LOGS" "$PIDS"

say() { printf '\033[36m==>\033[0m %s\n' "$1"; }
warn() { printf '\033[33m!!\033[0m %s\n' "$1"; }

stop_all() {
  say "stopping TwinCouncil"
  for pidfile in "$PIDS"/*.pid; do
    [ -e "$pidfile" ] || continue
    pid="$(cat "$pidfile")"
    if kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      echo "    stopped $(basename "$pidfile" .pid) (pid $pid)"
    fi
    rm -f "$pidfile"
  done
  docker compose -f "$ROOT/docker-compose.yml" down
  say "stopped"
}

if [ "${1:-}" = "--stop" ]; then
  stop_all
  exit 0
fi

start_bg() {
  local name="$1"; shift
  ( cd "$ROOT" && "$@" >"$LOGS/$name.log" 2>&1 & echo $! >"$PIDS/$name.pid" )
  echo "    $name → artifacts/logs/$name.log"
}

# --- 1. data plane ----------------------------------------------------------
say "starting data plane (PostgreSQL, Redis, Neo4j, Chroma)"
if ! docker info >/dev/null 2>&1; then
  warn "Docker is not running. Start it with: colima start --cpu 4 --memory 8"
  exit 1
fi
docker compose -f "$ROOT/docker-compose.yml" up -d

say "waiting for the data plane to report healthy"
for _ in $(seq 1 60); do
  unhealthy="$(docker compose -f "$ROOT/docker-compose.yml" ps \
    --format '{{.Health}}' | grep -cv healthy || true)"
  [ "$unhealthy" -eq 0 ] && break
  sleep 2
done

# --- 2. local chain ---------------------------------------------------------
if [ -d "$ROOT/chain/node_modules" ]; then
  say "starting the local chain (decision-receipt anchors)"
  start_bg hardhat npx --prefix "$ROOT/chain" hardhat node \
    --hostname 127.0.0.1 --port 8545
else
  warn "chain/node_modules missing — receipts will record off-chain only"
  warn "run: cd chain && npm install"
fi

# --- 3. API and worker ------------------------------------------------------
say "starting the API"
start_bg api "$ROOT/backend/.venv/bin/python" -m uvicorn app.main:app \
  --app-dir "$ROOT/backend" --host 0.0.0.0 --port 8000

say "starting the Celery worker and beat schedule"
start_bg worker env PYTHONPATH="$ROOT/backend" \
  "$ROOT/backend/.venv/bin/celery" -A app.worker.tasks \
  worker --beat --loglevel=info

# --- 4. UI ------------------------------------------------------------------
if [ -d "$ROOT/frontend/node_modules" ]; then
  say "starting the UI"
  start_bg ui npm --prefix "$ROOT/frontend" run dev
else
  warn "frontend/node_modules missing — run: cd frontend && npm install"
fi

# --- 5. optional public tunnel ---------------------------------------------
if [ "${1:-}" = "--tunnel" ]; then
  if command -v cloudflared >/dev/null 2>&1; then
    say "opening a public tunnel to the UI"
    start_bg tunnel cloudflared tunnel --url http://localhost:5173
    sleep 6
    grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$LOGS/tunnel.log" | head -1 \
      || warn "tunnel URL not ready yet — check artifacts/logs/tunnel.log"
  else
    warn "cloudflared not installed. Install with: brew install cloudflared"
  fi
fi

cat <<EOF

  TwinCouncil is up.

    UI       http://localhost:5173
    API      http://localhost:8000
    Health   http://localhost:8000/api/health
    Neo4j    http://localhost:7474  (neo4j / twincouncil)

    logs     artifacts/logs/
    stop     ./ops/run.sh --stop

EOF
