#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.trial.yml"
ENV_FILE="${ENV_FILE:-$SCRIPT_DIR/.env.trial}"
CONTAINER_NAME="icde-trial-8613"

# Preserve explicit caller environment overrides over .env.trial
CLI_BIND_SET="${ICDE_BIND_IP+yes}"
CLI_BIND_VAL="${ICDE_BIND_IP-}"
CLI_ALLOW_PUBLIC_SET="${ICDE_ALLOW_PUBLIC_BIND+yes}"
CLI_ALLOW_PUBLIC_VAL="${ICDE_ALLOW_PUBLIC_BIND-}"
CLI_PORT_SET="${ICDE_PORT+yes}"
CLI_PORT_VAL="${ICDE_PORT-}"

if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

if [[ "$CLI_BIND_SET" == "yes" ]]; then
  ICDE_BIND_IP="$CLI_BIND_VAL"
elif [[ -z "${ICDE_BIND_IP+yes}" ]]; then
  ICDE_BIND_IP="100.121.92.1"
fi

if [[ "$CLI_ALLOW_PUBLIC_SET" == "yes" ]]; then
  ICDE_ALLOW_PUBLIC_BIND="$CLI_ALLOW_PUBLIC_VAL"
else
  ICDE_ALLOW_PUBLIC_BIND="${ICDE_ALLOW_PUBLIC_BIND:-0}"
fi

if [[ "$CLI_PORT_SET" == "yes" ]]; then
  ICDE_PORT="$CLI_PORT_VAL"
else
  ICDE_PORT="${ICDE_PORT:-8613}"
fi

is_allowed_private_bind_ip() {
  local ip="$1"
  if [[ "$ip" == "127.0.0.1" ]]; then
    return 0
  fi
  if [[ "$ip" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]]; then
    local o1=$((10#${BASH_REMATCH[1]}))
    local o2=$((10#${BASH_REMATCH[2]}))
    local o3=$((10#${BASH_REMATCH[3]}))
    local o4=$((10#${BASH_REMATCH[4]}))
    if (( o1 <= 255 && o2 <= 255 && o3 <= 255 && o4 <= 255 )); then
      # Tailscale CGNAT 100.64.0.0/10 (includes spark-e420 100.121.92.1)
      if (( o1 == 100 && o2 >= 64 && o2 <= 127 )); then
        return 0
      fi
    fi
  fi
  return 1
}

# Mandatory Tailscale CGNAT / loopback allowlist: reject 60.205.249.103, 192.168.*, 0.0.0.0, ::, *, empty, etc.
if [[ "$ICDE_ALLOW_PUBLIC_BIND" != "1" ]]; then
  if ! is_allowed_private_bind_ip "$ICDE_BIND_IP"; then
    echo "[SECURITY ERROR] Refusing non-allowlisted host bind ICDE_BIND_IP='${ICDE_BIND_IP}'." >&2
    echo "[SECURITY ERROR] Only Tailscale CGNAT (100.64.0.0/10, e.g. 100.121.92.1) or loopback (127.0.0.1) is allowed without explicit owner override." >&2
    echo "[SECURITY ERROR] Binding 0.0.0.0 or public IP 60.205.249.103 exposes port ${ICDE_PORT} publicly and requires explicit owner approval (ICDE_ALLOW_PUBLIC_BIND=1)." >&2
    exit 1
  fi
fi

export ICDE_BIND_IP
export ICDE_PORT
export ICDE_ALLOW_PUBLIC_BIND

if [[ ! -f "$ENV_FILE" ]]; then
  echo "[ERROR] Missing ${ENV_FILE}. Copy ${SCRIPT_DIR}/.env.trial.example to ${ENV_FILE} and configure strong credentials." >&2
  exit 1
fi

if [[ -z "${ICDE_AUTH_PASSWORD:-}" && -z "${ICDE_AUTH_TOKEN:-}" ]]; then
  echo "[ERROR] Refusing deployment: set ICDE_AUTH_PASSWORD and/or ICDE_AUTH_TOKEN in ${ENV_FILE}." >&2
  exit 1
fi

if [[ "${ICDE_AUTH_PASSWORD:-}" == "CHANGE_ME_STRONG_RANDOM_PASSWORD" || "${ICDE_AUTH_TOKEN:-}" == "CHANGE_ME_STRONG_RANDOM_BEARER_TOKEN" ]]; then
  echo "[ERROR] Refusing deployment: placeholder credentials detected in ${ENV_FILE}." >&2
  exit 1
fi

TRIAL_PORT="$ICDE_PORT"
PROBE_HOST="$ICDE_BIND_IP"
if [[ "$PROBE_HOST" == "0.0.0.0" || "$PROBE_HOST" == "::" || "$PROBE_HOST" == "[::]" || "$PROBE_HOST" == "*" ]]; then
  PROBE_HOST="127.0.0.1"
fi

GIT_SHA="$(git -C "$REPO_ROOT" rev-parse HEAD)"
GIT_SHORT_SHA="$(git -C "$REPO_ROOT" rev-parse --short=12 HEAD)"
export ICDE_IMAGE_TAG="${ICDE_IMAGE_TAG:-$GIT_SHORT_SHA}"

is_port_listening() {
  local port="$1"
  if command -v ss >/dev/null 2>&1; then
    ss -tlnH "( sport = :${port} )" 2>/dev/null | grep -q ":${port}"
  elif command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"${port}" -sTCP:LISTEN >/dev/null 2>&1
  else
    python3 -c "import socket, sys; s = socket.socket(); rc = s.connect_ex((sys.argv[1], int(sys.argv[2]))); s.close(); sys.exit(0 if rc == 0 else 1)" "$PROBE_HOST" "$port"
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

echo "[deploy] Deploying ${CONTAINER_NAME} @ git SHA ${GIT_SHA} on ${ICDE_BIND_IP}:${TRIAL_PORT} (image icde-trial:${ICDE_IMAGE_TAG})"
echo "[deploy] Pre-deploy adjacent status: 8600=${PRE_8600}, 8601=${PRE_8601}"

docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" build
docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" up -d

# Verify host socket bind strictly matches ICDE_BIND_IP and never wildcard 0.0.0.0/[::]
if command -v ss >/dev/null 2>&1; then
  ss_listeners="$(ss -tlnH "( sport = :${TRIAL_PORT} )" || true)"
  if [[ "$ICDE_ALLOW_PUBLIC_BIND" != "1" ]]; then
    if echo "$ss_listeners" | grep -Eq "(^|[[:space:]])(0\.0\.0\.0|\*|\[::\]):${TRIAL_PORT}([[:space:]]|$)"; then
      echo "[SECURITY ERROR] Wildcard listener detected on :${TRIAL_PORT}!" >&2
      echo "$ss_listeners" >&2
      docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" down --remove-orphans || true
      exit 1
    fi
    if ! echo "$ss_listeners" | grep -Fq "${ICDE_BIND_IP}:${TRIAL_PORT}"; then
      echo "[SECURITY ERROR] Expected strict listener ${ICDE_BIND_IP}:${TRIAL_PORT}, got:" >&2
      echo "$ss_listeners" >&2
      exit 1
    fi
    echo "[deploy] Verified strict Tailscale/non-wildcard host bind: ${ICDE_BIND_IP}:${TRIAL_PORT}"
  fi
fi

echo "[deploy] Waiting for http://${PROBE_HOST}:${TRIAL_PORT}/healthz..."
ready=0
for _ in $(seq 1 30); do
  code="$(curl -sS -m 2 -o /dev/null -w "%{http_code}" "http://${PROBE_HOST}:${TRIAL_PORT}/healthz" 2>/dev/null || echo "000")"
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

ENV_FILE="$ENV_FILE" ICDE_BIND_IP="$ICDE_BIND_IP" ICDE_PORT="$TRIAL_PORT" BASE_URL="http://${PROBE_HOST}:${TRIAL_PORT}" "$SCRIPT_DIR/smoke_trial.sh"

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
host_bind: ${ICDE_BIND_IP}:${TRIAL_PORT}
trial_url: http://${PROBE_HOST}:${TRIAL_PORT}
port_8600_before_after: ${PRE_8600} -> ${POST_8600}
port_8601_before_after: ${PRE_8601} -> ${POST_8601}
smoke_status: PASS
=================================
EOF
