#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.trial.yml"
ENV_FILE="${ENV_FILE:-$SCRIPT_DIR/.env.trial}"
CONTAINER_NAME="icde-trial-8613"
VOLUME_NAME="${ICDE_DATA_VOLUME:-icde_trial_8613_data}"
TRIAL_PORT="${ICDE_PORT:-8613}"
DOCKER_BIN="${DOCKER_BIN:-docker}"
SNAPSHOT_HELPER_IMAGE="${SNAPSHOT_HELPER_IMAGE:-python:3.11-slim-bookworm}"

PURGE_DATA=0
SNAPSHOT_BEFORE_ROLLBACK=0
SNAPSHOT_DIR="${ICDE_ROLLBACK_SNAPSHOT_DIR:-}"
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: rollback_trial.sh [OPTIONS]

Safely stop and remove the ICDE trial container while strictly RETAINING the named
data volume (icde_trial_8613_data) by default.

Options:
  --snapshot-before-rollback   Export a read-only compressed tar.gz snapshot + SHA-256
                               checksum of icde_trial_8613_data BEFORE container rollback
                               or any volume operation. Requires --snapshot-dir <DIR>.
  --snapshot-dir <DIR>         Explicit target directory for the rollback snapshot archive
                               (must be non-empty, not '/', and not a symlink).
  --purge-data                 Explicitly purge data volume (docker compose down -v).
                               Never enabled by default; if paired with
                               --snapshot-before-rollback, purge runs ONLY after
                               snapshot verification succeeds.
  --dry-run                    Validate arguments and snapshot path rules and print the
                               planned actions without stopping containers or touching Docker.
  -h, --help                   Show this help message and exit.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --purge-data)
      PURGE_DATA=1
      shift
      ;;
    --snapshot-before-rollback)
      SNAPSHOT_BEFORE_ROLLBACK=1
      shift
      ;;
    --snapshot-dir)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "[ERROR] --snapshot-dir requires an explicit directory path." >&2
        usage >&2
        exit 2
      fi
      SNAPSHOT_DIR="$2"
      shift 2
      ;;
    --snapshot-dir=*)
      SNAPSHOT_DIR="${1#*=}"
      if [[ -z "$SNAPSHOT_DIR" ]]; then
        echo "[ERROR] --snapshot-dir requires an explicit directory path." >&2
        usage >&2
        exit 2
      fi
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "[ERROR] Unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "$SNAPSHOT_BEFORE_ROLLBACK" == "1" ]]; then
  if [[ -z "$SNAPSHOT_DIR" ]]; then
    echo "[ERROR] --snapshot-before-rollback requires an explicit --snapshot-dir <DIR> (or ICDE_ROLLBACK_SNAPSHOT_DIR)." >&2
    exit 2
  fi
  if [[ "$SNAPSHOT_DIR" == "/" ]]; then
    echo "[ERROR] Refusing unsafe --snapshot-dir='/'." >&2
    exit 2
  fi
  if [[ -L "$SNAPSHOT_DIR" ]]; then
    echo "[ERROR] Refusing symlinked --snapshot-dir='${SNAPSHOT_DIR}'." >&2
    exit 2
  fi
fi

compute_sha256() {
  local file_path="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$file_path" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$file_path" | awk '{print $1}'
  else
    python3 -c 'import hashlib, pathlib, sys; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$file_path"
  fi
}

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

SNAPSHOT_ARCHIVE="NONE"
SNAPSHOT_SHA256="NONE"
STAMP_COMPACT="$(date -u +"%Y%m%dT%H%M%SZ")"

if [[ "$DRY_RUN" == "1" ]]; then
  if [[ "$SNAPSHOT_BEFORE_ROLLBACK" == "1" ]]; then
    SNAPSHOT_ARCHIVE="${SNAPSHOT_DIR%/}/${VOLUME_NAME}_${STAMP_COMPACT}.tar.gz"
  fi
  TIMESTAMP_UTC="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
  cat <<EOF
DRY_RUN_OK
=== ICDE_TRIAL_ROLLBACK_RECEIPT ===
timestamp_utc: ${TIMESTAMP_UTC}
dry_run: 1
container_target: ${CONTAINER_NAME}
volume_name: ${VOLUME_NAME}
purge_data_volume: ${PURGE_DATA}
snapshot_before_rollback: ${SNAPSHOT_BEFORE_ROLLBACK}
snapshot_archive: ${SNAPSHOT_ARCHIVE}
snapshot_sha256: ${SNAPSHOT_SHA256}
===================================
EOF
  exit 0
fi

# Step 0: Optional read-only volume snapshot BEFORE stopping container or purging volume
if [[ "$SNAPSHOT_BEFORE_ROLLBACK" == "1" ]]; then
  mkdir -p "$SNAPSHOT_DIR"
  ABS_SNAPSHOT_DIR="$(cd "$SNAPSHOT_DIR" && pwd -P)"
  if [[ "$ABS_SNAPSHOT_DIR" == "/" ]]; then
    echo "[ERROR] Resolved snapshot directory cannot be '/'." >&2
    exit 2
  fi

  if ! "$DOCKER_BIN" volume inspect "$VOLUME_NAME" >/dev/null 2>&1; then
    echo "[ERROR] Cannot snapshot volume '${VOLUME_NAME}': volume does not exist. Aborting rollback before any destructive action." >&2
    exit 1
  fi

  ARCHIVE_NAME="${VOLUME_NAME}_${STAMP_COMPACT}.tar.gz"
  ARCHIVE_PATH="${ABS_SNAPSHOT_DIR}/${ARCHIVE_NAME}"
  echo "[rollback] Creating read-only volume snapshot ${ARCHIVE_PATH} from ${VOLUME_NAME}..."
  "$DOCKER_BIN" run --rm \
    -v "${VOLUME_NAME}:/source:ro" \
    -v "${ABS_SNAPSHOT_DIR}:/backup" \
    "$SNAPSHOT_HELPER_IMAGE" \
    sh -c "tar -czf \"/backup/${ARCHIVE_NAME}\" -C /source ."

  if [[ ! -s "$ARCHIVE_PATH" ]]; then
    echo "[ERROR] Snapshot archive '${ARCHIVE_PATH}' is missing or empty. Aborting rollback!" >&2
    exit 1
  fi

  SNAPSHOT_SHA256="$(compute_sha256 "$ARCHIVE_PATH")"
  printf "%s  %s\n" "$SNAPSHOT_SHA256" "$ARCHIVE_NAME" > "${ARCHIVE_PATH}.sha256"
  SNAPSHOT_ARCHIVE="$ARCHIVE_PATH"
  echo "[rollback] Verified snapshot archive (${SNAPSHOT_SHA256}) -> ${ARCHIVE_PATH}.sha256"
fi

PRE_8600="$(port_snapshot 8600)"
PRE_8601="$(port_snapshot 8601)"

compose_env_args=()
if [[ -f "$ENV_FILE" ]]; then
  compose_env_args=(--env-file "$ENV_FILE")
fi

if [[ "$PURGE_DATA" == "1" ]]; then
  echo "[rollback] Stopping ${CONTAINER_NAME} and explicitly purging volume ${VOLUME_NAME} (--purge-data)..."
  "$DOCKER_BIN" compose -f "$COMPOSE_FILE" ${compose_env_args[@]+"${compose_env_args[@]}"} down -v --remove-orphans
else
  echo "[rollback] Stopping and removing ${CONTAINER_NAME} (strictly retaining volume ${VOLUME_NAME})..."
  "$DOCKER_BIN" compose -f "$COMPOSE_FILE" ${compose_env_args[@]+"${compose_env_args[@]}"} down --remove-orphans
fi

if "$DOCKER_BIN" ps -a --format '{{.Names}}' | grep -qx "$CONTAINER_NAME"; then
  "$DOCKER_BIN" rm -f "$CONTAINER_NAME" >/dev/null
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
volume_name: ${VOLUME_NAME}
purge_data_volume: ${PURGE_DATA}
snapshot_before_rollback: ${SNAPSHOT_BEFORE_ROLLBACK}
snapshot_archive: ${SNAPSHOT_ARCHIVE}
snapshot_sha256: ${SNAPSHOT_SHA256}
port_${TRIAL_PORT}_status: PORT_8613_FREE
port_8600_before_after: ${PRE_8600} -> ${POST_8600}
port_8601_before_after: ${PRE_8601} -> ${POST_8601}
===================================
EOF
