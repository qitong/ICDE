#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.trial.yml"
ENV_FILE="${ENV_FILE:-$SCRIPT_DIR/.env.trial}"
CONTAINER_NAME="icde-trial-8613"
TRIAL_PORT="${ICDE_PORT:-8613}"

PURGE_DATA=0
for arg in "$@"; do
  case "$arg" in
    --purge-data)
      PURGE_DATA=1
      ;;
    *)
      echo "Usage: $0 [--purge-data]" >&2
      exit 2
      ;;
  esac
done

is_port_listening() {
  local port="$1"
  if command -v ss >/dev/null 2>&1; then
    ss -ltn "( sport = :${port} )" 2>/dev/null | grep -q ":${port}"
  elif command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"${port}" -sTCP:LISTEN >/dev/null 2>&1
  else
    python3 -c "import socket, sys; s = socket.socket(); rc = s.connect_ex(('127.0.0.1', int(sys.argv[1]))); s.close(); sys.exit(0 if rc == 0 else 1)" "$port"
  fi
}

port_snapshot() {
  local port="$1"
  if is_port_listening "$port"; then
    local http_code
    http_code="$(curl -sS -m 3 -o /dev/null -w "%{http_code}" "http://127.0.0.1:${port}/" 2>/dev/null || echo "tcp-only")"
    echo "LISTENING(http=${http_code})"
  else
    echo "NOT_LISTENING"
  fi
}

PRE_8600="$(port_snapshot 8600)"
PRE_8601="$(port_snapshot 8601)"

compose_env_args=()
if [[ -f "$ENV_FILE" ]]; then
  compose_env_args=(--env-file "$ENV_FILE")
fi

if [[ "$PURGE_DATA" == "1" ]]; then
  echo "[rollback] Stopping ${CONTAINER_NAME} and purging volume icde_trial_8613_data..."
  docker compose -f "$COMPOSE_FILE" "${compose_env_args[@]}" down -v --remove-orphans
else
  echo "[rollback] Stopping and removing ${CONTAINER_NAME} (retaining volume icde_trial_8613_data)..."
  docker compose -f "$COMPOSE_FILE" "${compose_env_args[@]}" down --remove-orphans
fi

if docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER_NAME"; then
  docker rm -f "$CONTAINER_NAME" >/dev/null
fi

for _ in $(seq 1 10); do
  if ! is_port_listening "$TRIAL_PORT"; then
    break
  fi
  sleep 1
done

if is_port_listening "$TRIAL_PORT"; then
  echo "[ERROR] Port ${TRIAL_PORT} is still listening after stopping ${CONTAINER_NAME}!" >&2
  exit 1
fi

POST_8600="$(port_snapshot 8600)"
POST_8601="$(port_snapshot 8601)"

if [[ "$PRE_8600" == LISTENING* && "$POST_8600" == "NOT_LISTENING" ]]; then
  echo "[ERROR] Adjacent service on :8600 stopped listening during rollback!" >&2
  exit 1
fi
if [[ "$PRE_8601" == LISTENING* && "$POST_8601" == "NOT_LISTENING" ]]; then
  echo "[ERROR] Adjacent service on :8601 stopped listening during rollback!" >&2
  exit 1
fi

TIMESTAMP_UTC="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

cat <<EOF
PORT_8613_FREE
=== ICDE_TRIAL_ROLLBACK_RECEIPT ===
timestamp_utc: ${TIMESTAMP_UTC}
container_removed: ${CONTAINER_NAME}
purge_data_volume: ${PURGE_DATA}
port_${TRIAL_PORT}_status: PORT_8613_FREE
port_8600_before_after: ${PRE_8600} -> ${POST_8600}
port_8601_before_after: ${PRE_8601} -> ${POST_8601}
===================================
EOF
