#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.trial.yml"
ENV_FILE="${ENV_FILE:-$SCRIPT_DIR/.env.trial}"
CONTAINER_NAME="icde-trial-8613"
FIXED_COMPOSE_VOLUME="icde_trial_8613_data"
VOLUME_NAME="${ICDE_DATA_VOLUME:-$FIXED_COMPOSE_VOLUME}"
TRIAL_PORT="${ICDE_PORT:-8613}"
DOCKER_BIN="${DOCKER_BIN:-docker}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
SNAPSHOT_HELPER_IMAGE="${SNAPSHOT_HELPER_IMAGE:-python:3.11-slim-bookworm}"

PURGE_DATA=0
SNAPSHOT_BEFORE_ROLLBACK=0
SNAPSHOT_DIR="${ICDE_ROLLBACK_SNAPSHOT_DIR:-}"
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: rollback_trial.sh [OPTIONS]

Safely stop and remove the ICDE trial container while strictly RETAINING the fixed
Compose data volume (icde_trial_8613_data) by default.

Options:
  --snapshot-before-rollback   Export an exclusive read-only compressed tar.gz snapshot
                               + SHA-256 checksum of icde_trial_8613_data BEFORE
                               container rollback or any volume operation.
                               Requires --snapshot-dir <DIR>.
  --snapshot-dir <DIR>         Explicit target directory for the rollback snapshot archive
                               (must be non-empty, not '/', contain no '..' segments,
                               and have zero symlink components anywhere in its path).
  --purge-data                 Explicitly purge data volume (docker compose down -v).
                               Never enabled by default; if paired with
                               --snapshot-before-rollback, purge runs ONLY after
                               snapshot verification succeeds on the exact fixed volume.
  --dry-run                    Validate volume binding, arguments, and snapshot path rules
                               and print planned actions without touching Docker.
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

# P1-2 / P1-3: Strict volume allowlist AND mandatory strong binding to fixed Compose volume
if [[ ! "$VOLUME_NAME" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]]; then
  echo "[ERROR] Invalid volume name format: '${VOLUME_NAME}'. Must match ^[A-Za-z0-9][A-Za-z0-9_.-]*$." >&2
  exit 2
fi

if [[ ! -f "$COMPOSE_FILE" ]]; then
  echo "[ERROR] Missing Compose file: ${COMPOSE_FILE}" >&2
  exit 2
fi

if ! grep -Eq "^[[:space:]]*name:[[:space:]]*${FIXED_COMPOSE_VOLUME}[[:space:]]*$" "$COMPOSE_FILE"; then
  echo "[ERROR] Compose file ${COMPOSE_FILE} does not declare fixed volume '${FIXED_COMPOSE_VOLUME}'." >&2
  exit 2
fi

if [[ "$VOLUME_NAME" != "$FIXED_COMPOSE_VOLUME" ]]; then
  echo "[ERROR] Refusing mismatched ICDE_DATA_VOLUME='${VOLUME_NAME}': rollback/snapshot is strictly bound to fixed Compose volume '${FIXED_COMPOSE_VOLUME}'." >&2
  exit 2
fi

validate_and_normalize_snapshot_dir() {
  local raw_dir="$1"
  "$PYTHON_BIN" - "$raw_dir" <<'PY'
import os
from pathlib import Path
import stat
import sys

raw = sys.argv[1]
if not raw or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
    raise SystemExit("[ERROR] Invalid snapshot directory path.")

raw_path = Path(raw)
if ".." in raw_path.parts:
    raise SystemExit(f"[ERROR] Refusing '..' traversal in --snapshot-dir='{raw}'.")

if raw_path.is_absolute():
    candidate = Path(os.path.normpath(str(raw_path)))
else:
    candidate = Path(os.path.normpath(os.path.join(os.getcwd(), str(raw_path))))

if str(candidate) == "/" or candidate == candidate.parent:
    raise SystemExit("[ERROR] Refusing unsafe --snapshot-dir='/'.")

# Walk EVERY ancestor component from root down to candidate and reject any symlink or non-dir
parts = candidate.parts
probe = Path(parts[0])
for part in parts[1:]:
    probe = probe / part
    try:
        st = os.lstat(str(probe))
    except FileNotFoundError:
        continue
    except OSError as exc:
        raise SystemExit(f"[ERROR] Cannot inspect snapshot path component '{probe}': {exc}")
    if stat.S_ISLNK(st.st_mode):
        raise SystemExit(f"[ERROR] Refusing symlinked path component in --snapshot-dir: '{probe}'.")
    if not stat.S_ISDIR(st.st_mode):
        raise SystemExit(f"[ERROR] Path component in --snapshot-dir is not a directory: '{probe}'.")

print(str(candidate))
PY
}

NORMALIZED_SNAPSHOT_DIR=""
if [[ "$SNAPSHOT_BEFORE_ROLLBACK" == "1" ]]; then
  if [[ -z "$SNAPSHOT_DIR" ]]; then
    echo "[ERROR] --snapshot-before-rollback requires an explicit --snapshot-dir <DIR> (or ICDE_ROLLBACK_SNAPSHOT_DIR)." >&2
    exit 2
  fi
  if ! NORMALIZED_SNAPSHOT_DIR="$(validate_and_normalize_snapshot_dir "$SNAPSHOT_DIR")"; then
    exit 2
  fi
fi

is_port_listening() {
  local port="$1"
  if command -v ss >/dev/null 2>&1; then
    ss -ltn "( sport = :${port} )" 2>/dev/null | grep -q ":${port}"
  elif command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"${port}" -sTCP:LISTEN >/dev/null 2>&1
  else
    "$PYTHON_BIN" -c "import socket, sys; s = socket.socket(); rc = s.connect_ex(('127.0.0.1', int(sys.argv[1]))); s.close(); sys.exit(0 if rc == 0 else 1)" "$port"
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
SNAPSHOT_NONCE="$("$PYTHON_BIN" -c 'import secrets; print(secrets.token_hex(8))')"

if [[ "$DRY_RUN" == "1" ]]; then
  if [[ "$SNAPSHOT_BEFORE_ROLLBACK" == "1" ]]; then
    SNAPSHOT_ARCHIVE="${NORMALIZED_SNAPSHOT_DIR%/}/${VOLUME_NAME}_${STAMP_COMPACT}_${SNAPSHOT_NONCE}.tar.gz"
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

# Step 0: Optional exclusive read-only volume snapshot BEFORE stopping container or purging volume
if [[ "$SNAPSHOT_BEFORE_ROLLBACK" == "1" ]]; then
  mkdir -p "$NORMALIZED_SNAPSHOT_DIR"
  # Re-verify no symlink was introduced during directory creation
  if ! ABS_SNAPSHOT_DIR="$(validate_and_normalize_snapshot_dir "$NORMALIZED_SNAPSHOT_DIR")"; then
    exit 2
  fi

  if ! "$DOCKER_BIN" volume inspect "$VOLUME_NAME" >/dev/null 2>&1; then
    echo "[ERROR] Cannot snapshot volume '${VOLUME_NAME}': volume does not exist. Aborting rollback before any destructive action." >&2
    exit 1
  fi

  ARCHIVE_NAME="${VOLUME_NAME}_${STAMP_COMPACT}_${SNAPSHOT_NONCE}.tar.gz"
  ARCHIVE_PATH="${ABS_SNAPSHOT_DIR}/${ARCHIVE_NAME}"
  SHA_PATH="${ARCHIVE_PATH}.sha256"

  if [[ -e "$ARCHIVE_PATH" || -L "$ARCHIVE_PATH" || -e "$SHA_PATH" || -L "$SHA_PATH" ]]; then
    echo "[ERROR] Refusing to overwrite or follow pre-existing snapshot artifact: ${ARCHIVE_PATH}" >&2
    exit 1
  fi

  echo "[rollback] Creating exclusive read-only volume snapshot ${ARCHIVE_PATH} from ${VOLUME_NAME}..."
  # Pass ARCHIVE_NAME strictly as positional argument $1 into a single-quoted constant script;
  # never interpolate VOLUME_NAME or paths into sh -c. `set -C` (noclobber) enforces O_EXCL creation.
  "$DOCKER_BIN" run --rm \
    -v "${VOLUME_NAME}:/source:ro" \
    -v "${ABS_SNAPSHOT_DIR}:/backup" \
    "$SNAPSHOT_HELPER_IMAGE" \
    sh -ceu '
      archive="$1"
      dest="/backup/${archive}"
      if [ -e "$dest" ] || [ -L "$dest" ]; then
        echo "[ERROR] Refusing to overwrite or follow existing snapshot path: $dest" >&2
        exit 1
      fi
      set -C
      tar -cz -C /source . > "$dest"
    ' _ "$ARCHIVE_NAME"

  # Verify regular non-symlink non-empty archive AND write .sha256 exclusively with O_CREAT|O_EXCL|O_NOFOLLOW
  SNAPSHOT_SHA256="$("$PYTHON_BIN" - "$ARCHIVE_PATH" "$SHA_PATH" "$ARCHIVE_NAME" <<'PY'
import hashlib
import os
import stat
import sys

archive_path, sha_path, archive_name = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    st = os.lstat(archive_path)
except OSError as exc:
    raise SystemExit(f"[ERROR] Snapshot archive missing: {exc}")

if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
    raise SystemExit(f"[ERROR] Snapshot archive is not a valid non-empty regular file: {archive_path}")

h = hashlib.sha256()
with open(archive_path, "rb") as fh:
    for chunk in iter(lambda: fh.read(65536), b""):
        h.update(chunk)
digest = h.hexdigest()

flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
if hasattr(os, "O_NOFOLLOW"):
    flags |= os.O_NOFOLLOW
try:
    fd = os.open(sha_path, flags, 0o600)
except FileExistsError:
    raise SystemExit(f"[ERROR] Refusing to overwrite existing checksum file: {sha_path}")
except OSError as exc:
    raise SystemExit(f"[ERROR] Cannot exclusively create checksum file '{sha_path}': {exc}")

try:
    os.write(fd, f"{digest}  {archive_name}\n".encode("utf-8"))
    os.fsync(fd)
finally:
    os.close(fd)

print(digest)
PY
)"
  SNAPSHOT_ARCHIVE="$ARCHIVE_PATH"
  echo "[rollback] Verified exclusive snapshot archive (${SNAPSHOT_SHA256}) -> ${SHA_PATH}"
fi

PRE_8600="$(port_snapshot 8600)"
PRE_8601="$(port_snapshot 8601)"

compose_env_args=()
if [[ -f "$ENV_FILE" ]]; then
  compose_env_args=(--env-file "$ENV_FILE")
fi

if [[ "$PURGE_DATA" == "1" ]]; then
  echo "[rollback] Stopping ${CONTAINER_NAME} and explicitly purging fixed volume ${VOLUME_NAME} (--purge-data)..."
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
