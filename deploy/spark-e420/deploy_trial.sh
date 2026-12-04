#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.trial.yml"
ENV_FILE="${ENV_FILE:-$SCRIPT_DIR/.env.trial}"
CONTAINER_NAME="icde-trial-8613"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "[ERROR] Missing ${ENV_FILE}. Copy ${SCRIPT_DIR}/.env.trial.example to ${ENV_FILE} and configure strong credentials." >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

if [[ -z "${ICDE_AUTH_PASSWORD:-}" && -z "${ICDE_AUTH_TOKEN:-}" ]]; then
  echo "[ERROR] Refusing deployment: set ICDE_AUTH_PASSWORD and/or ICDE_AUTH_TOKEN in ${ENV_FILE}." >&2
  exit 1
fi

if [[ "${ICDE_AUTH_PASSWORD:-}" == "CHANGE_ME_STRONG_RANDOM_PASSWORD" || "${ICDE_AUTH_TOKEN:-}" == "CHANGE_ME_STRONG_RANDOM_BEARER_TOKEN" ]]; then
  echo "[ERROR] Refusing deployment: placeholder credentials detected in ${ENV_FILE}." >&2
  exit 1
fi

TRIAL_PORT="${ICDE_PORT:-8613}"
GIT_SHA="$(git -C "$REPO_ROOT" rev-parse HEAD)"
GIT_SHORT_SHA="$(git -C "$REPO_ROOT" rev-parse --short=12 HEAD)"
export ICDE_IMAGE_TAG="${ICDE_IMAGE_TAG:-$GIT_SHORT_SHA}"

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

# Verify port 8613 is free unless already owned by icde-trial-8613
existing_cid="$(docker ps -q --filter "name=^/${CONTAINER_NAME}$" || true)"
if is_port_listening "$TRIAL_PORT" && [[ -z "$existing_cid" ]]; then
  echo "[ERROR] Port ${TRIAL_PORT} is already in use by a non-${CONTAINER_NAME} process. Aborting." >&2
  exit 1
fi

PRE_8600="$(port_snapshot 8600)"
PRE_8601="$(port_snapshot 8601)"

echo "[deploy] Deploying ${CONTAINER_NAME} @ git SHA ${GIT_SHA} (image icde-trial:${ICDE_IMAGE_TAG})"
echo "[deploy] Pre-deploy adjacent status: 8600=${PRE_8600}, 8601=${PRE_8601}"

docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" build
docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" up -d

echo "[deploy] Waiting for http://127.0.0.1:${TRIAL_PORT}/healthz..."
ready=0
for _ in $(seq 1 30); do
  code="$(curl -sS -m 2 -o /dev/null -w "%{http_code}" "http://127.0.0.1:${TRIAL_PORT}/healthz" 2>/dev/null || echo "000")"
  if [[ "$code" == "200" ]]; then
    ready=1
    break
  fi
  sleep 1
done

if [[ "$ready" != "1" ]]; then
  echo "[ERROR] ${CONTAINER_NAME} failed to pass /healthz within 30s." >&2
  docker logs --tail 50 "$CONTAINER_NAME" >&2 || true
  exit 1
fi

ENV_FILE="$ENV_FILE" BASE_URL="http://127.0.0.1:${TRIAL_PORT}" "$SCRIPT_DIR/smoke_trial.sh"

POST_8600="$(port_snapshot 8600)"
POST_8601="$(port_snapshot 8601)"

if [[ "$PRE_8600" == LISTENING* && "$POST_8600" == "NOT_LISTENING" ]]; then
  echo "[ERROR] Adjacent service on :8600 stopped listening after deploy!" >&2
  exit 1
fi
if [[ "$PRE_8601" == LISTENING* && "$POST_8601" == "NOT_LISTENING" ]]; then
  echo "[ERROR] Adjacent service on :8601 stopped listening after deploy!" >&2
  exit 1
fi

DEPLOYED_CID="$(docker ps -q --filter "name=^/${CONTAINER_NAME}$")"
TIMESTAMP_UTC="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

cat <<EOF
=== ICDE_TRIAL_DEPLOY_RECEIPT ===
timestamp_utc: ${TIMESTAMP_UTC}
git_sha: ${GIT_SHA}
image: icde-trial:${ICDE_IMAGE_TAG}
container: ${CONTAINER_NAME} (${DEPLOYED_CID})
trial_url: http://127.0.0.1:${TRIAL_PORT}
port_8600_before_after: ${PRE_8600} -> ${POST_8600}
port_8601_before_after: ${PRE_8601} -> ${POST_8601}
smoke_status: PASS
=================================
EOF
