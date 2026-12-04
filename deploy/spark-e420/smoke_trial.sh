#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${ENV_FILE:-$SCRIPT_DIR/.env.trial}"

if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

BASE_URL="${BASE_URL:-http://127.0.0.1:${ICDE_PORT:-8613}}"
BASE_URL="${BASE_URL%/}"
AUTH_USER="${ICDE_AUTH_USER:-icde-trial}"
AUTH_PASSWORD="${ICDE_AUTH_PASSWORD:-}"
AUTH_TOKEN="${ICDE_AUTH_TOKEN:-}"

if [[ -z "$AUTH_PASSWORD" && -z "$AUTH_TOKEN" ]]; then
  echo "[FAIL] Neither ICDE_AUTH_PASSWORD nor ICDE_AUTH_TOKEN is set for smoke verification." >&2
  exit 1
fi

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/icde_smoke_XXXXXX")"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

PYTHON_BIN="${PYTHON_BIN:-python3}"

auth_curl() {
  if [[ -n "$AUTH_PASSWORD" ]]; then
    curl -sS -u "${AUTH_USER}:${AUTH_PASSWORD}" "$@"
  else
    curl -sS -H "Authorization: Bearer ${AUTH_TOKEN}" "$@"
  fi
}

echo "=== ICDE Synthetic Trial Smoke Verification (${BASE_URL}) ==="

# 1. Unauthenticated /healthz -> 200
healthz_code="$(curl -sS -o "$TMP_DIR/healthz.json" -w "%{http_code}" "${BASE_URL}/healthz")"
if [[ "$healthz_code" != "200" ]]; then
  echo "[FAIL] Expected 200 on GET /healthz, got ${healthz_code}" >&2
  exit 1
fi
echo "[PASS] 1/7 GET /healthz returned 200 without credentials"

# 2. Unauthenticated /, /api/projects, POST /api/harness/mcp -> 401 + WWW-Authenticate
for route_spec in "GET:/" "GET:/api/projects" "POST:/api/harness/mcp"; do
  method="${route_spec%%:*}"
  route="${route_spec#*:}"
  hdr_file="$TMP_DIR/unauth_hdr.txt"
  body_file="$TMP_DIR/unauth_body.txt"
  if [[ "$method" == "POST" ]]; then
    code="$(curl -sS -D "$hdr_file" -o "$body_file" -w "%{http_code}" -X POST \
      -H "Content-Type: application/json" \
      -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' \
      "${BASE_URL}${route}")"
  else
    code="$(curl -sS -D "$hdr_file" -o "$body_file" -w "%{http_code}" "${BASE_URL}${route}")"
  fi
  if [[ "$code" != "401" ]]; then
    echo "[FAIL] Expected 401 on unauthenticated ${method} ${route}, got ${code}" >&2
    exit 1
  fi
  if ! grep -qi '^www-authenticate:' "$hdr_file"; then
    echo "[FAIL] Missing WWW-Authenticate header on unauthenticated ${method} ${route}" >&2
    exit 1
  fi
done
echo "[PASS] 2/7 Unauthenticated /, /api/projects, POST /api/harness/mcp returned 401 + WWW-Authenticate"

# 3. Invalid credentials -> 401
bad_basic_code="$(curl -sS -u "invalid-user:invalid-password" -o /dev/null -w "%{http_code}" "${BASE_URL}/api/projects")"
bad_bearer_code="$(curl -sS -H "Authorization: Bearer invalid-token-smoke-check" -o /dev/null -w "%{http_code}" "${BASE_URL}/api/projects")"
if [[ "$bad_basic_code" != "401" || "$bad_bearer_code" != "401" ]]; then
  echo "[FAIL] Expected 401 on invalid credentials, got basic=${bad_basic_code} bearer=${bad_bearer_code}" >&2
  exit 1
fi
echo "[PASS] 3/7 Invalid Basic & Bearer credentials rejected with 401"

# 4. Valid credentials -> 200 on / (HTML) and /assets/*.js
root_code="$(auth_curl -o "$TMP_DIR/index.html" -w "%{http_code}" "${BASE_URL}/")"
if [[ "$root_code" != "200" ]]; then
  echo "[FAIL] Expected 200 on authenticated GET /, got ${root_code}" >&2
  exit 1
fi
if ! grep -qi '<html' "$TMP_DIR/index.html"; then
  echo "[FAIL] Authenticated GET / did not return HTML content" >&2
  exit 1
fi

asset_path="$("$PYTHON_BIN" -c 'import re, sys, pathlib; html = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace"); m = re.search(r"(/assets/[^\x22\x27\s>]+\.js)", html); sys.exit(1) if not m else print(m.group(1))' "$TMP_DIR/index.html")"
asset_code="$(auth_curl -o /dev/null -w "%{http_code}" "${BASE_URL}${asset_path}")"
if [[ "$asset_code" != "200" ]]; then
  echo "[FAIL] Expected 200 on authenticated GET ${asset_path}, got ${asset_code}" >&2
  exit 1
fi

if [[ -n "$AUTH_PASSWORD" && -n "$AUTH_TOKEN" ]]; then
  token_code="$(curl -sS -H "Authorization: Bearer ${AUTH_TOKEN}" -o /dev/null -w "%{http_code}" "${BASE_URL}/api/projects")"
  if [[ "$token_code" != "200" ]]; then
    echo "[FAIL] Expected 200 with valid Bearer token on /api/projects, got ${token_code}" >&2
    exit 1
  fi
fi
echo "[PASS] 4/7 Authenticated SPA index.html and ${asset_path} returned 200"

# 5. Verify SYN-ONCO-2026 project, SYN_ADSL_v2 dataset, and SYN-* SUBJID preview rows
auth_curl "${BASE_URL}/api/projects" > "$TMP_DIR/projects.json"
auth_curl "${BASE_URL}/api/datasets" > "$TMP_DIR/datasets.json"
auth_curl "${BASE_URL}/api/scripts" > "$TMP_DIR/scripts.json"

"$PYTHON_BIN" - "$TMP_DIR/projects.json" "$TMP_DIR/datasets.json" "$TMP_DIR/scripts.json" > "$TMP_DIR/ids.txt" <<'PY'
import json
import sys
from pathlib import Path

projects = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
datasets = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
scripts = json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))

if not any(p.get("name") == "SYN-ONCO-2026" for p in projects):
    raise SystemExit("SYN-ONCO-2026 project missing")

adsl_v2 = next((d for d in datasets if d.get("name") == "SYN_ADSL_v2"), None)
if not adsl_v2 or not adsl_v2.get("files"):
    raise SystemExit("SYN_ADSL_v2 dataset or file missing")

fas_script = next((s for s in scripts if s.get("name") == "syn_fas_population_filter"), None)
if not fas_script:
    raise SystemExit("syn_fas_population_filter script missing")

print(adsl_v2["id"], adsl_v2["files"][0]["id"], fas_script["id"])
PY

read -r adsl_v2_id adsl_v2_file_id fas_script_id < "$TMP_DIR/ids.txt"

preview_code="$(auth_curl -o "$TMP_DIR/adsl_preview.json" -w "%{http_code}" "${BASE_URL}/api/datasets/${adsl_v2_id}/files/${adsl_v2_file_id}/preview")"
if [[ "$preview_code" != "200" ]]; then
  echo "[FAIL] Expected 200 on SYN_ADSL_v2 preview, got ${preview_code}" >&2
  exit 1
fi

"$PYTHON_BIN" - "$TMP_DIR/adsl_preview.json" <<'PY'
import json
import sys
from pathlib import Path

preview = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
rows = preview.get("sample_rows") or []
if not rows:
    raise SystemExit("SYN_ADSL_v2 preview has zero sample_rows")
for row in rows:
    subjid = str(row.get("SUBJID", ""))
    if not subjid.startswith("SYN-"):
        raise SystemExit(f"Non-synthetic SUBJID detected: {subjid}")
PY
echo "[PASS] 5/7 Verified SYN-ONCO-2026, SYN_ADSL_v2, and 100% SYN-* SUBJID preview rows"

# 6. Derive fresh SYN_SMOKE_DERIVED_*, verify preview & lineage, then clean up
smoke_name="SYN_SMOKE_DERIVED_$(date +%s)"
derive_code="$(auth_curl -o "$TMP_DIR/derived.json" -w "%{http_code}" -X POST \
  -H "Content-Type: application/json" \
  -d "{\"script_id\":\"${fas_script_id}\",\"output_name\":\"${smoke_name}\"}" \
  "${BASE_URL}/api/datasets/${adsl_v2_id}/derive")"

if [[ "$derive_code" != "201" && "$derive_code" != "200" ]]; then
  echo "[FAIL] Expected 201 on POST /api/datasets/${adsl_v2_id}/derive, got ${derive_code}" >&2
  cat "$TMP_DIR/derived.json" >&2 || true
  exit 1
fi

"$PYTHON_BIN" - "$TMP_DIR/derived.json" > "$TMP_DIR/derived_ids.txt" <<'PY'
import json
import sys
from pathlib import Path

derived = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
files = derived.get("files") or []
if not files:
    raise SystemExit("Derived dataset missing DatasetFile entry")
print(derived["id"], files[0]["id"])
PY

read -r derived_id derived_file_id < "$TMP_DIR/derived_ids.txt"

derived_preview_code="$(auth_curl -o "$TMP_DIR/derived_preview.json" -w "%{http_code}" "${BASE_URL}/api/datasets/${derived_id}/files/${derived_file_id}/preview")"
lineage_code="$(auth_curl -o "$TMP_DIR/derived_lineage.json" -w "%{http_code}" "${BASE_URL}/api/datasets/${derived_id}/lineage")"
delete_code="$(auth_curl -o /dev/null -w "%{http_code}" -X DELETE "${BASE_URL}/api/datasets/${derived_id}")"

if [[ "$derived_preview_code" != "200" || "$lineage_code" != "200" || "$delete_code" != "204" ]]; then
  echo "[FAIL] Derived verification/cleanup failed: preview=${derived_preview_code} lineage=${lineage_code} delete=${delete_code}" >&2
  exit 1
fi
echo "[PASS] 6/7 Derived ${smoke_name}, verified CSV preview + lineage (200), and cleaned up (204)"

# 7. Check adjacent port 8600 status when running on spark-e420 (or when port 8600 is active)
host_short="$(hostname -s 2>/dev/null || hostname || echo unknown)"
if [[ "${REQUIRE_ADJACENT_8600:-0}" == "1" || "$host_short" == *"spark-e420"* ]]; then
  adj_code="$(curl -sS -m 5 -o /dev/null -w "%{http_code}" "http://127.0.0.1:8600/" || echo "000")"
  if [[ "$adj_code" == "000" ]]; then
    echo "[FAIL] Adjacent service on 127.0.0.1:8600 is unreachable on ${host_short}" >&2
    exit 1
  fi
  echo "[PASS] 7/7 Adjacent service on :8600 healthy/reachable (HTTP ${adj_code}) on ${host_short}"
else
  adj_code="$(curl -sS -m 2 -o /dev/null -w "%{http_code}" "http://127.0.0.1:8600/" 2>/dev/null || echo "000")"
  echo "[PASS] 7/7 Host=${host_short} (adjacent :8600 probe HTTP=${adj_code}; non-spark-e420 host)"
fi

echo "=== SMOKE_TRIAL_PASS (${BASE_URL}) ==="
