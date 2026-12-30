#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${ENV_FILE:-$SCRIPT_DIR/.env.trial}"

# Preserve explicit caller overrides before sourcing .env.trial
CLI_BASE_URL="${BASE_URL-}"
CLI_BIND_IP="${ICDE_BIND_IP-}"
CLI_PORT="${ICDE_PORT-}"
CLI_USER="${ICDE_AUTH_USER-}"
CLI_PASS="${ICDE_AUTH_PASSWORD-}"
CLI_TOKEN="${ICDE_AUTH_TOKEN-}"
CLI_ALLOW_PUBLIC="${ICDE_ALLOW_PUBLIC_BIND-}"

LOCAL_MODE=0
NO_AUTH=0
SKIP_SPA=0
SKIP_EXT=0

usage() {
  cat <<'EOF'
Usage: smoke_trial.sh [OPTIONS]

Run positive and negative end-to-end synthetic smoke verification against an ICDE instance.
Supports both authenticated remote/container trial deployments and offline/local dev checks.

Options:
  --local, --offline     Local/offline verification mode (defaults host to 127.0.0.1,
                         skips host wildcard bind and adjacent :8600 checks).
  --base-url <URL>       Explicit target base URL (e.g. http://127.0.0.1:8613).
  --no-auth              Target server has trial auth disabled (skips 401 auth checks).
  --skip-spa             Skip SPA index.html and /assets/*.js checks (API-only local run).
  --skip-ext             Run only core 1/9..9/9 checks (skip EXT 1/6..6/6 v2 workflow checks).
  -h, --help             Show this help message and exit.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --local|--offline)
      LOCAL_MODE=1
      shift
      ;;
    --base-url)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "[FAIL] --base-url requires a non-empty URL argument." >&2
        exit 2
      fi
      CLI_BASE_URL="$2"
      shift 2
      ;;
    --base-url=*)
      CLI_BASE_URL="${1#*=}"
      if [[ -z "$CLI_BASE_URL" ]]; then
        echo "[FAIL] --base-url requires a non-empty URL argument." >&2
        exit 2
      fi
      shift
      ;;
    --no-auth)
      NO_AUTH=1
      shift
      ;;
    --skip-spa)
      SKIP_SPA=1
      shift
      ;;
    --skip-ext)
      SKIP_EXT=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "[FAIL] Unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "$LOCAL_MODE" != "1" && -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

if [[ "$LOCAL_MODE" == "1" ]]; then
  ICDE_BIND_IP="${CLI_BIND_IP:-127.0.0.1}"
else
  ICDE_BIND_IP="${CLI_BIND_IP:-${ICDE_BIND_IP:-100.121.92.1}}"
fi
ICDE_PORT="${CLI_PORT:-${ICDE_PORT:-8613}}"
ICDE_ALLOW_PUBLIC_BIND="${CLI_ALLOW_PUBLIC:-${ICDE_ALLOW_PUBLIC_BIND:-0}}"
BASE_URL="${CLI_BASE_URL:-http://${ICDE_BIND_IP}:${ICDE_PORT}}"
BASE_URL="${BASE_URL%/}"
AUTH_USER="${CLI_USER:-${ICDE_AUTH_USER:-icde-trial}}"
AUTH_PASSWORD="${CLI_PASS:-${ICDE_AUTH_PASSWORD:-}}"
AUTH_TOKEN="${CLI_TOKEN:-${ICDE_AUTH_TOKEN:-}}"

PYTHON_BIN="${PYTHON_BIN:-python3}"

# P2-2: Reject userinfo (@), query (?), or fragment (#) in BASE_URL without echoing raw input,
# and derive sanitized scheme://host[:port] for all log output.
if ! DISPLAY_BASE_URL="$("$PYTHON_BIN" - "$BASE_URL" <<'PY'
import sys
from urllib.parse import urlsplit

raw = sys.argv[1]
if not raw or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in raw):
    sys.stderr.write("[FAIL] Invalid --base-url/BASE_URL: must be a clean http(s)://host[:port] URL without whitespace.\n")
    raise SystemExit(2)

parsed = urlsplit(raw)
if parsed.scheme not in {"http", "https"} or not parsed.hostname:
    sys.stderr.write("[FAIL] Invalid --base-url/BASE_URL: only http:// or https:// URLs with an explicit host are permitted.\n")
    raise SystemExit(2)

if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
    sys.stderr.write("[FAIL] Refusing --base-url/BASE_URL containing embedded credentials/userinfo ('@'); pass credentials via ICDE_AUTH_* env vars.\n")
    raise SystemExit(2)

if parsed.query or "?" in raw or parsed.fragment or "#" in raw:
    sys.stderr.write("[FAIL] Refusing --base-url/BASE_URL containing query ('?') or fragment ('#') parameters.\n")
    raise SystemExit(2)

host = parsed.hostname
if ":" in host and not host.startswith("["):
    host = f"[{host}]"
port_part = f":{parsed.port}" if parsed.port is not None else ""
print(f"{parsed.scheme}://{host}{port_part}")
PY
)"; then
  exit 2
fi

if [[ "$NO_AUTH" != "1" && -z "$AUTH_PASSWORD" && -z "$AUTH_TOKEN" ]]; then
  echo "[FAIL] Neither ICDE_AUTH_PASSWORD nor ICDE_AUTH_TOKEN is set for smoke verification (use --no-auth only for unauthenticated local dev servers)." >&2
  exit 1
fi

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/icde_smoke_XXXXXX")"
TEMP_SCRIPT_ID=""
syn_project_id=""

auth_curl() {
  if [[ "$NO_AUTH" == "1" ]]; then
    curl -sS "$@"
  elif [[ -n "$AUTH_PASSWORD" ]]; then
    curl -sS -u "${AUTH_USER}:${AUTH_PASSWORD}" "$@"
  else
    curl -sS -H "Authorization: Bearer ${AUTH_TOKEN}" "$@"
  fi
}

cleanup() {
  if [[ -n "$TEMP_SCRIPT_ID" && -n "$syn_project_id" ]]; then
    auth_curl -o /dev/null -X DELETE "${BASE_URL}/api/scripts/${TEMP_SCRIPT_ID}?project_id=${syn_project_id}" 2>/dev/null || true
  fi
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

echo "=== ICDE Synthetic Trial Positive & Negative Smoke Verification (${DISPLAY_BASE_URL}) ==="

# 1. Positive: Unauthenticated /healthz -> 200
healthz_code="$(curl -sS -o "$TMP_DIR/healthz.json" -w "%{http_code}" "${BASE_URL}/healthz")"
if [[ "$healthz_code" != "200" ]]; then
  echo "[FAIL] Expected 200 on GET /healthz, got ${healthz_code}" >&2
  exit 1
fi
echo "[PASS] 1/9 GET /healthz returned 200 without credentials"

# 2. Negative: Unauthenticated /, /api/projects, POST /api/harness/mcp -> 401 + WWW-Authenticate
if [[ "$NO_AUTH" == "1" ]]; then
  echo "[PASS] 2/9 Negative auth check skipped (--no-auth local dev mode)"
else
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

  bad_basic_code="$(curl -sS -u "invalid-user:invalid-password" -o /dev/null -w "%{http_code}" "${BASE_URL}/api/projects")"
  bad_bearer_code="$(curl -sS -H "Authorization: Bearer invalid-token-smoke-check" -o /dev/null -w "%{http_code}" "${BASE_URL}/api/projects")"
  if [[ "$bad_basic_code" != "401" || "$bad_bearer_code" != "401" ]]; then
    echo "[FAIL] Expected 401 on invalid credentials, got basic=${bad_basic_code} bearer=${bad_bearer_code}" >&2
    exit 1
  fi
  echo "[PASS] 2/9 Negative auth check: unauthenticated & invalid Basic/Bearer rejected with 401 + WWW-Authenticate"
fi

# 3. Negative: Host wildcard bind check on spark-e420 (or when CHECK_HOST_BIND=1)
host_short="$(hostname -s 2>/dev/null || hostname || echo unknown)"
if [[ "$LOCAL_MODE" == "1" ]]; then
  echo "[PASS] 3/9 Host wildcard bind check skipped (--local/--offline mode)"
elif [[ "${CHECK_HOST_BIND:-0}" == "1" || "$host_short" == *"spark-e420"* ]]; then
  if [[ "$ICDE_ALLOW_PUBLIC_BIND" != "1" ]] && command -v ss >/dev/null 2>&1; then
    ss_out="$(ss -tlnH "( sport = :${ICDE_PORT} )" || true)"
    if echo "$ss_out" | grep -Eq "(^|[[:space:]])(0\.0\.0\.0|\*|\[::\]):${ICDE_PORT}([[:space:]]|$)"; then
      echo "[FAIL] Wildcard public listener detected on :${ICDE_PORT}:" >&2
      echo "$ss_out" >&2
      exit 1
    fi
    if ! echo "$ss_out" | grep -Fq "${ICDE_BIND_IP}:${ICDE_PORT}"; then
      echo "[FAIL] Expected strict Tailscale listener ${ICDE_BIND_IP}:${ICDE_PORT}, got:" >&2
      echo "$ss_out" >&2
      exit 1
    fi
    echo "[PASS] 3/9 Negative wildcard bind check: strictly bound to ${ICDE_BIND_IP}:${ICDE_PORT} (zero 0.0.0.0/[::])"
  else
    echo "[PASS] 3/9 Host bind check skipped (ICDE_ALLOW_PUBLIC_BIND=${ICDE_ALLOW_PUBLIC_BIND})"
  fi
else
  echo "[PASS] 3/9 Host wildcard bind check skipped on non-spark-e420 host (${host_short})"
fi

# 4. Positive: Valid credentials -> 200 on / (HTML) and /assets/*.js
if [[ "$SKIP_SPA" == "1" ]]; then
  echo "[PASS] 4/9 SPA index.html and asset check skipped (--skip-spa)"
else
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

  if [[ "$NO_AUTH" != "1" && -n "$AUTH_PASSWORD" && -n "$AUTH_TOKEN" ]]; then
    token_code="$(curl -sS -H "Authorization: Bearer ${AUTH_TOKEN}" -o /dev/null -w "%{http_code}" "${BASE_URL}/api/projects")"
    if [[ "$token_code" != "200" ]]; then
      echo "[FAIL] Expected 200 with valid Bearer token on /api/projects, got ${token_code}" >&2
      exit 1
    fi
  fi
  echo "[PASS] 4/9 Authenticated SPA index.html and ${asset_path} returned 200"
fi

# 5. Positive: Verify SYN-ONCO-2026 project, SYN_ADSL_v2 dataset, and SYN-* SUBJID preview rows
auth_curl "${BASE_URL}/api/projects" > "$TMP_DIR/projects.json"
syn_project_id="$("$PYTHON_BIN" - "$TMP_DIR/projects.json" <<'PY'
import json
import sys
from pathlib import Path

projects = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
syn_proj = next((p for p in projects if p.get("name") == "SYN-ONCO-2026"), None)
if not syn_proj:
    raise SystemExit("SYN-ONCO-2026 project missing")
print(syn_proj["id"])
PY
)"

auth_curl "${BASE_URL}/api/datasets?project_id=${syn_project_id}" > "$TMP_DIR/datasets.json"
auth_curl "${BASE_URL}/api/scripts?project_id=${syn_project_id}" > "$TMP_DIR/scripts.json"

"$PYTHON_BIN" - "$TMP_DIR/projects.json" "$TMP_DIR/datasets.json" "$TMP_DIR/scripts.json" > "$TMP_DIR/ids.txt" <<'PY'
import json
import sys
from pathlib import Path

projects = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
datasets = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
scripts = json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))

syn_proj = next((p for p in projects if p.get("name") == "SYN-ONCO-2026"), None)
if not syn_proj:
    raise SystemExit("SYN-ONCO-2026 project missing")

adsl_v2 = next((d for d in datasets if d.get("name") == "SYN_ADSL_v2"), None)
if not adsl_v2 or not adsl_v2.get("files"):
    raise SystemExit("SYN_ADSL_v2 dataset or file missing")

fas_script = next((s for s in scripts if s.get("name") == "syn_fas_population_filter"), None)
if not fas_script:
    raise SystemExit("syn_fas_population_filter script missing")

print(syn_proj["id"], adsl_v2["id"], adsl_v2["files"][0]["id"], fas_script["id"], len(datasets))
PY

read -r syn_project_id adsl_v2_id adsl_v2_file_id fas_script_id baseline_ds_count < "$TMP_DIR/ids.txt"

preview_code="$(auth_curl -o "$TMP_DIR/adsl_preview.json" -w "%{http_code}" "${BASE_URL}/api/datasets/${adsl_v2_id}/files/${adsl_v2_file_id}/preview?project_id=${syn_project_id}")"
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
echo "[PASS] 5/9 Verified SYN-ONCO-2026, SYN_ADSL_v2, and 100% SYN-* SUBJID preview rows"

# 6. Positive: Derive fresh SYN_SMOKE_DERIVED_*, verify preview & lineage, then clean up
smoke_name="SYN_SMOKE_DERIVED_$(date +%s)"
derive_code="$(auth_curl -o "$TMP_DIR/derived.json" -w "%{http_code}" -X POST \
  -H "Content-Type: application/json" \
  -d "{\"script_id\":\"${fas_script_id}\",\"output_name\":\"${smoke_name}\",\"project_id\":\"${syn_project_id}\"}" \
  "${BASE_URL}/api/datasets/${adsl_v2_id}/derive?project_id=${syn_project_id}")"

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

derived_preview_code="$(auth_curl -o "$TMP_DIR/derived_preview.json" -w "%{http_code}" "${BASE_URL}/api/datasets/${derived_id}/files/${derived_file_id}/preview?project_id=${syn_project_id}")"
lineage_code="$(auth_curl -o "$TMP_DIR/derived_lineage.json" -w "%{http_code}" "${BASE_URL}/api/datasets/${derived_id}/lineage?project_id=${syn_project_id}")"
delete_code="$(auth_curl -o /dev/null -w "%{http_code}" -X DELETE "${BASE_URL}/api/datasets/${derived_id}?project_id=${syn_project_id}")"

if [[ "$derived_preview_code" != "200" || "$lineage_code" != "200" || "$delete_code" != "204" ]]; then
  echo "[FAIL] Derived verification/cleanup failed: preview=${derived_preview_code} lineage=${lineage_code} delete=${delete_code}" >&2
  exit 1
fi
echo "[PASS] 6/9 Derived ${smoke_name}, verified CSV preview + lineage (200), and cleaned up (204)"

# 7. Negative: Malicious scripts (`import os`, `numpy.ctypeslib`, `pd.read_csv`, `np._core`, `__reduce__`) rejected with 400 SecurityPolicyError
for idx in 1 2 3 4 5; do
  mal_script_name="syn_smoke_malicious_${idx}_$(date +%s)"
  if [[ "$idx" == "1" ]]; then
    mal_payload="{\"project_id\":\"${syn_project_id}\",\"name\":\"${mal_script_name}\",\"display_name\":\"Smoke Escape 1\",\"description\":\"Negative check import os\",\"code\":\"import os\\ndef transform(df):\\n    os.system('id')\\n    return df\\n\"}"
  elif [[ "$idx" == "2" ]]; then
    mal_payload="{\"project_id\":\"${syn_project_id}\",\"name\":\"${mal_script_name}\",\"display_name\":\"Smoke Escape 2\",\"description\":\"Negative check ctypeslib\",\"code\":\"from numpy.ctypeslib import ctypes\\ndef transform(df):\\n    ctypes.CDLL(None).system(b'id')\\n    return df\\n\"}"
  elif [[ "$idx" == "3" ]]; then
    mal_payload="{\"project_id\":\"${syn_project_id}\",\"name\":\"${mal_script_name}\",\"display_name\":\"Smoke Escape 3\",\"description\":\"Negative check pandas read_csv\",\"code\":\"import pandas as pd\\ndef transform(df):\\n    return pd.read_csv('/etc/passwd')\\n\"}"
  elif [[ "$idx" == "4" ]]; then
    mal_payload="{\"project_id\":\"${syn_project_id}\",\"name\":\"${mal_script_name}\",\"display_name\":\"Smoke Escape 4\",\"description\":\"Negative check np._core gadget\",\"code\":\"import numpy as np\\ndef transform(df):\\n    s = np._core.numeric.sys\\n    return df\\n\"}"
  else
    mal_payload="{\"project_id\":\"${syn_project_id}\",\"name\":\"${mal_script_name}\",\"display_name\":\"Smoke Escape 5\",\"description\":\"Negative check __reduce__ cell gadget\",\"code\":\"class CellObj:\\n    def __reduce__(self):\\n        return (str, ('x',))\\ndef transform(df):\\n    out = df.copy()\\n    out['OBJ'] = [CellObj()] * len(out)\\n    return out\\n\"}"
  fi

  mal_create_code="$(auth_curl -o "$TMP_DIR/mal_script.json" -w "%{http_code}" -X POST \
    -H "Content-Type: application/json" \
    -d "$mal_payload" \
    "${BASE_URL}/api/scripts")"

  if [[ "$mal_create_code" != "201" ]]; then
    echo "[FAIL] Failed to register temporary negative-check script #${idx} (HTTP ${mal_create_code})" >&2
    exit 1
  fi

  TEMP_SCRIPT_ID="$("$PYTHON_BIN" -c 'import json, sys, pathlib; print(json.loads(pathlib.Path(sys.argv[1]).read_text())["id"])' "$TMP_DIR/mal_script.json")"

  mal_derive_code="$(auth_curl -o "$TMP_DIR/mal_derive.json" -w "%{http_code}" -X POST \
    -H "Content-Type: application/json" \
    -d "{\"script_id\":\"${TEMP_SCRIPT_ID}\",\"output_name\":\"SYN_SHOULD_NEVER_EXIST_${idx}\",\"project_id\":\"${syn_project_id}\"}" \
    "${BASE_URL}/api/datasets/${adsl_v2_id}/derive?project_id=${syn_project_id}")"

  if [[ "$mal_derive_code" != "400" ]]; then
    echo "[FAIL] Expected HTTP 400 blocking malicious script #${idx}, got ${mal_derive_code}" >&2
    cat "$TMP_DIR/mal_derive.json" >&2 || true
    exit 1
  fi

  if ! grep -q "SecurityPolicyError" "$TMP_DIR/mal_derive.json"; then
    echo "[FAIL] Expected SecurityPolicyError in malicious derive response #${idx}, got:" >&2
    cat "$TMP_DIR/mal_derive.json" >&2
    exit 1
  fi

  mal_del_code="$(auth_curl -o /dev/null -w "%{http_code}" -X DELETE "${BASE_URL}/api/scripts/${TEMP_SCRIPT_ID}?project_id=${syn_project_id}")"
  if [[ "$mal_del_code" != "204" ]]; then
    echo "[FAIL] Expected 204 deleting temporary negative-check script #${idx}, got ${mal_del_code}" >&2
    exit 1
  fi
  TEMP_SCRIPT_ID=""
done

auth_curl "${BASE_URL}/api/datasets?project_id=${syn_project_id}" > "$TMP_DIR/datasets_after_mal.json"
"$PYTHON_BIN" - "$TMP_DIR/datasets_after_mal.json" "$baseline_ds_count" <<'PY'
import json
import sys
from pathlib import Path

datasets = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
expected_count = int(sys.argv[2])
if any(str(d.get("name", "")).startswith("SYN_SHOULD_NEVER_EXIST") for d in datasets) or len(datasets) != expected_count:
    raise SystemExit(f"Unexpected dataset mutation after rejected scripts (count={len(datasets)}, expected={expected_count})")
PY
echo "[PASS] 7/9 Negative script escape checks: 'import os', 'numpy.ctypeslib', and 'pd.read_csv' rejected with HTTP 400 SecurityPolicyError"

# 8. Negative: Chat zero-mock check on POST /api/chat/stream when provider is unconfigured
chat_code="$(auth_curl -N -m 15 -o "$TMP_DIR/chat_stream.txt" -w "%{http_code}" -X POST \
  -H "Content-Type: application/json" \
  -d "{\"message\":\"Summarize demographic baseline and efficacy endpoint\",\"provider\":\"unconfigured_smoke_provider\",\"mode\":\"chat\",\"project_id\":\"${syn_project_id}\"}" \
  "${BASE_URL}/api/chat/stream")"

if [[ "$chat_code" != "200" ]]; then
  echo "[FAIL] Expected HTTP 200 SSE stream on /api/chat/stream, got ${chat_code}" >&2
  exit 1
fi

"$PYTHON_BIN" - "$TMP_DIR/chat_stream.txt" <<'PY'
import sys
from pathlib import Path

stream_text = Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace")
if '"type": "error"' not in stream_text and '"type":"error"' not in stream_text:
    raise SystemExit(f"Expected truthful SSE error event for unconfigured provider, got: {stream_text[:300]}")

forbidden_mock_phrases = [
    "450 subjects",
    "58.3 years",
    "1,234 adverse events",
    "312 subjects",
    "p < 0.001",
    "p = 0.003",
    "150 patients",
    "-2.45",
]
for phrase in forbidden_mock_phrases:
    if phrase in stream_text:
        raise SystemExit(f"Fabricated mock clinical phrase '{phrase}' detected in /api/chat/stream!")
PY
echo "[PASS] 8/9 Negative zero-mock chat check: unconfigured /api/chat/stream returned truthful error with zero fabricated clinical numbers"

# 9. Adjacent port 8600 status check when running on spark-e420
if [[ "$LOCAL_MODE" == "1" ]]; then
  echo "[PASS] 9/9 Adjacent :8600 check skipped (--local/--offline mode)"
elif [[ "${REQUIRE_ADJACENT_8600:-0}" == "1" || "$host_short" == *"spark-e420"* ]]; then
  adj_code="$(curl -sS -m 5 -o /dev/null -w "%{http_code}" "http://127.0.0.1:8600/" || echo "000")"
  if [[ "$adj_code" == "000" ]]; then
    echo "[FAIL] Adjacent service on 127.0.0.1:8600 is unreachable on ${host_short}" >&2
    exit 1
  fi
  echo "[PASS] 9/9 Adjacent service on :8600 healthy/reachable (HTTP ${adj_code}) on ${host_short}"
else
  adj_code="$(curl -sS -m 2 -o /dev/null -w "%{http_code}" "http://127.0.0.1:8600/" 2>/dev/null || echo "000")"
  echo "[PASS] 9/9 Host=${host_short} (adjacent :8600 probe HTTP=${adj_code}; non-spark-e420 host)"
fi

if [[ "$SKIP_EXT" == "1" ]]; then
  echo "=== SMOKE_TRIAL_PASS (${DISPLAY_BASE_URL}) ==="
  exit 0
fi

# ==============================================================================
# Extended Feature Smoke Suite (T142-GAP-03):
# v2 Synthetic Seeding -> Codebook -> F06 Confirmed Cohort -> F07-R2 Recall ->
# F08 Table 1 -> F10-R1a Verified Report & DOCX/PDF Export (Positive + Negative)
# ==============================================================================

# EXT 1/6: Negative reset=true 422 + Idempotent POST /api/projects/seed-synthetic-demo-v2
v2_reset_code="$(auth_curl -o /dev/null -w "%{http_code}" -X POST "${BASE_URL}/api/projects/seed-synthetic-demo-v2?reset=true")"
if [[ "$v2_reset_code" != "422" ]]; then
  echo "[FAIL] Expected HTTP 422 on POST /api/projects/seed-synthetic-demo-v2?reset=true, got ${v2_reset_code}" >&2
  exit 1
fi

v2_seed1_code="$(auth_curl -o "$TMP_DIR/v2_seed1.json" -w "%{http_code}" -X POST "${BASE_URL}/api/projects/seed-synthetic-demo-v2")"
if [[ "$v2_seed1_code" != "200" ]]; then
  echo "[FAIL] Expected HTTP 200 on POST /api/projects/seed-synthetic-demo-v2, got ${v2_seed1_code}" >&2
  cat "$TMP_DIR/v2_seed1.json" >&2 || true
  exit 1
fi

v2_seed2_code="$(auth_curl -o "$TMP_DIR/v2_seed2.json" -w "%{http_code}" -X POST "${BASE_URL}/api/projects/seed-synthetic-demo-v2" -H "Content-Type: application/json" -d '{}')"
if [[ "$v2_seed2_code" != "200" ]]; then
  echo "[FAIL] Expected HTTP 200 on idempotent POST /api/projects/seed-synthetic-demo-v2, got ${v2_seed2_code}" >&2
  exit 1
fi

"$PYTHON_BIN" - "$TMP_DIR/v2_seed1.json" "$TMP_DIR/v2_seed2.json" > "$TMP_DIR/v2_ids.txt" <<'PY'
import json
import sys
from pathlib import Path

s1 = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
s2 = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
if s1.get("status") not in {"seeded", "already_seeded"}:
    raise SystemExit(f"Unexpected v2 seed1 status: {s1.get('status')}")
if s2.get("status") != "already_seeded":
    raise SystemExit(f"Expected v2 seed2 status=already_seeded, got {s2.get('status')}")
if s1["project"]["id"] != s2["project"]["id"]:
    raise SystemExit("v2 project ID changed across idempotent seed calls")
if s1["project"]["name"] != "SYN-ONCO-2026-V2":
    raise SystemExit(f"Unexpected v2 project name: {s1['project']['name']}")
print(
    s1["project"]["id"],
    s1["baseline_dataset_id"],
    s1["baseline_file_id"],
    s1["notes_dataset_id"],
    s1["notes_file_id"],
    s1["confirmed_cohort_draft_id"],
    s1["confirmed_dataset_id"],
    s1["confirmed_file_id"],
)
PY
read -r v2_proj_id v2_base_ds v2_base_fid v2_notes_ds v2_notes_fid v2_draft_id v2_conf_ds v2_conf_fid < "$TMP_DIR/v2_ids.txt"
echo "[PASS] [EXT 1/6] Seeded & verified idempotent SYN-ONCO-2026-V2 (negative reset=true -> 422)"

# EXT 2/6: Variable Dictionary (#17 codebook) verification on SYN_NOTES_V2 & SYN_ADSL_V2_FAS_CONFIRMED
notes_cb_code="$(auth_curl -o "$TMP_DIR/notes_cb.json" -w "%{http_code}" "${BASE_URL}/api/datasets/${v2_notes_ds}/variables?project_id=${v2_proj_id}&file_id=${v2_notes_fid}")"
conf_cb_code="$(auth_curl -o "$TMP_DIR/conf_cb.json" -w "%{http_code}" "${BASE_URL}/api/datasets/${v2_conf_ds}/variables?project_id=${v2_proj_id}&file_id=${v2_conf_fid}")"
if [[ "$notes_cb_code" != "200" || "$conf_cb_code" != "200" ]]; then
  echo "[FAIL] Codebook fetch failed: notes=${notes_cb_code} confirmed=${conf_cb_code}" >&2
  exit 1
fi

"$PYTHON_BIN" - "$TMP_DIR/notes_cb.json" "$TMP_DIR/conf_cb.json" <<'PY'
import json
import sys
from pathlib import Path

notes_cb = {v["column_name"]: v for v in json.loads(Path(sys.argv[1]).read_text())["variables"]}
conf_cb = {v["column_name"]: v for v in json.loads(Path(sys.argv[2]).read_text())["variables"]}
if notes_cb.get("CLINICAL_NOTE", {}).get("effective_data_type") != "text":
    raise SystemExit("SYN_NOTES_V2.CLINICAL_NOTE must have effective_data_type='text'")
if notes_cb.get("NOTE_DT", {}).get("effective_data_type") != "date":
    raise SystemExit("SYN_NOTES_V2.NOTE_DT must have effective_data_type='date'")
if conf_cb.get("SUBJID", {}).get("effective_data_type") != "identifier":
    raise SystemExit("Confirmed cohort SUBJID must have effective_data_type='identifier'")
if conf_cb.get("ARM", {}).get("effective_data_type") != "categorical":
    raise SystemExit("Confirmed cohort ARM must have effective_data_type='categorical'")
if conf_cb.get("AGE", {}).get("effective_data_type") != "numeric":
    raise SystemExit("Confirmed cohort AGE must have effective_data_type='numeric'")
PY
echo "[PASS] [EXT 2/6] Verified #17 variable codebooks (CLINICAL_NOTE=text, NOTE_DT=date, ARM=categorical, AGE=numeric)"

# EXT 3/6: Legal F06 Confirmed Demo Cohort & F10 Report Source Chain
draft_code="$(auth_curl -o "$TMP_DIR/v2_draft.json" -w "%{http_code}" "${BASE_URL}/api/cohorts/drafts/${v2_draft_id}?project_id=${v2_proj_id}")"
sources_code="$(auth_curl -o "$TMP_DIR/v2_sources.json" -w "%{http_code}" "${BASE_URL}/api/projects/${v2_proj_id}/report-sources?dataset_id=${v2_conf_ds}")"
if [[ "$draft_code" != "200" || "$sources_code" != "200" ]]; then
  echo "[FAIL] F06/F10 source verification failed: draft=${draft_code} sources=${sources_code}" >&2
  exit 1
fi

v2_n_final="$("$PYTHON_BIN" - "$TMP_DIR/v2_draft.json" "$TMP_DIR/v2_sources.json" "$v2_draft_id" "$v2_conf_ds" <<'PY'
import json
import sys
from pathlib import Path

draft = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
sources = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
expected_draft_id = sys.argv[3]
expected_conf_ds = sys.argv[4]

if draft.get("status") != "confirmed" or draft.get("confirmed_dataset_id") != expected_conf_ds:
    raise SystemExit(f"Invalid confirmed cohort state: {draft.get('status')}")
consort = draft.get("consort") or {}
if not consort.get("conservation_holds") or consort.get("total_pending_adjudication_count") != 0:
    raise SystemExit("CONSORT conservation or pending adjudication invariant failed")
if int(consort.get("n_final", 0)) <= 0:
    raise SystemExit("Expected positive n_final in confirmed cohort")
if expected_draft_id not in [item.get("draft_id") for item in sources]:
    raise SystemExit("Confirmed cohort draft missing from GET /report-sources")
print(consort["n_final"])
PY
)"
echo "[PASS] [EXT 3/6] Verified legal F06 confirmed demo cohort (N_final=${v2_n_final}) & F10 report-sources link"

# EXT 4/6: F07-R2 SYN Local Text Candidate Recall (Positive + Negative Guards)
f07_pos_code="$(auth_curl -o "$TMP_DIR/f07_pos.json" -w "%{http_code}" -X POST \
  -H "Content-Type: application/json" \
  -d "{\"project_id\":\"${v2_proj_id}\",\"baseline_dataset_id\":\"${v2_base_ds}\",\"event_dataset_id\":\"${v2_notes_ds}\",\"baseline_file_id\":\"${v2_base_fid}\",\"event_file_id\":\"${v2_notes_fid}\",\"baseline_key_column\":\"SUBJID\",\"event_key_column\":\"SUBJID\",\"baseline_date_column\":\"RANDDT\",\"event_date_column\":\"NOTE_DT\",\"text_column\":\"CLINICAL_NOTE\",\"search_term\":\"发热\",\"relation\":\"strictly_after\"}" \
  "${BASE_URL}/api/event-timelines/text-candidates?project_id=${v2_proj_id}")"
if [[ "$f07_pos_code" != "200" ]]; then
  echo "[FAIL] Expected HTTP 200 on F07-R2 text-candidates recall, got ${f07_pos_code}" >&2
  cat "$TMP_DIR/f07_pos.json" >&2 || true
  exit 1
fi

"$PYTHON_BIN" - "$TMP_DIR/f07_pos.json" <<'PY'
import json
import sys
from pathlib import Path

body = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if body.get("read_only") is not True or body.get("synthetic_only") is not True:
    raise SystemExit("F07-R2 response missing read_only/synthetic_only flags")
cands = body.get("candidates") or []
if not cands:
    raise SystemExit("F07-R2 returned zero candidates for '发热'")
for c in cands:
    if not str(c.get("subject_id", "")).startswith("SYN-SUBJ-"):
        raise SystemExit(f"Non-SYN subject leaked in F07-R2: {c.get('subject_id')}")
has_hit = any(c.get("blocked_reason") is None and c.get("date_disposition") == "hit" for c in cands)
has_neg = any(c.get("blocked_reason") == "negation" for c in cands)
has_manual = any(c.get("date_disposition") == "manual" for c in cands)
has_miss = any(c.get("date_disposition") == "miss" for c in cands)
if not (has_hit and has_neg and has_manual and has_miss):
    raise SystemExit(f"F07-R2 missing expected branches: hit={has_hit} neg={has_neg} manual={has_manual} miss={has_miss}")
PY

# F07-R2 Negative checks: non-text column -> 422, blank term -> 422, scope mismatch -> 422
f07_neg_col="$(auth_curl -o "$TMP_DIR/f07_neg_col.json" -w "%{http_code}" -X POST \
  -H "Content-Type: application/json" \
  -d "{\"project_id\":\"${v2_proj_id}\",\"baseline_dataset_id\":\"${v2_base_ds}\",\"event_dataset_id\":\"${v2_notes_ds}\",\"baseline_key_column\":\"SUBJID\",\"event_key_column\":\"SUBJID\",\"baseline_date_column\":\"RANDDT\",\"event_date_column\":\"NOTE_DT\",\"text_column\":\"NOTE_DT\",\"search_term\":\"发热\",\"relation\":\"strictly_after\"}" \
  "${BASE_URL}/api/event-timelines/text-candidates?project_id=${v2_proj_id}")"
f07_neg_blank="$(auth_curl -o "$TMP_DIR/f07_neg_blank.json" -w "%{http_code}" -X POST \
  -H "Content-Type: application/json" \
  -d "{\"project_id\":\"${v2_proj_id}\",\"baseline_dataset_id\":\"${v2_base_ds}\",\"event_dataset_id\":\"${v2_notes_ds}\",\"baseline_key_column\":\"SUBJID\",\"event_key_column\":\"SUBJID\",\"baseline_date_column\":\"RANDDT\",\"event_date_column\":\"NOTE_DT\",\"text_column\":\"CLINICAL_NOTE\",\"search_term\":\"   \",\"relation\":\"strictly_after\"}" \
  "${BASE_URL}/api/event-timelines/text-candidates?project_id=${v2_proj_id}")"
f07_neg_scope="$(auth_curl -o "$TMP_DIR/f07_neg_scope.json" -w "%{http_code}" -X POST \
  -H "Content-Type: application/json" \
  -d "{\"project_id\":\"${syn_project_id}\",\"baseline_dataset_id\":\"${v2_base_ds}\",\"event_dataset_id\":\"${v2_notes_ds}\",\"baseline_key_column\":\"SUBJID\",\"event_key_column\":\"SUBJID\",\"baseline_date_column\":\"RANDDT\",\"event_date_column\":\"NOTE_DT\",\"text_column\":\"CLINICAL_NOTE\",\"search_term\":\"发热\",\"relation\":\"strictly_after\"}" \
  "${BASE_URL}/api/event-timelines/text-candidates?project_id=${v2_proj_id}")"
if [[ "$f07_neg_col" != "422" || "$f07_neg_blank" != "422" || "$f07_neg_scope" != "422" ]]; then
  echo "[FAIL] F07-R2 negative guards failed: non_text=${f07_neg_col} blank=${f07_neg_blank} scope=${f07_neg_scope}" >&2
  exit 1
fi
echo "[PASS] [EXT 4/6] Verified F07-R2 SYN text recall (hit/negation/manual/miss) + 422 negative guards"

# EXT 5/6: F08 Table 1 Results (Positive + Negative Unconfirmed Method Check)
table1_payload="{\"project_id\":\"${v2_proj_id}\",\"dataset_id\":\"${v2_conf_ds}\",\"file_id\":\"${v2_conf_fid}\",\"study_design\":\"RWS\",\"group_column\":\"ARM\",\"variables\":[{\"column_name\":\"AGE\",\"p_enabled\":true,\"p_method\":\"welch_t\",\"method_confirmed\":true},{\"column_name\":\"SEX\",\"p_enabled\":true,\"p_method\":\"fisher_2x2\",\"method_confirmed\":true}]}"
t1_code="$(auth_curl -o "$TMP_DIR/table1.json" -w "%{http_code}" -X POST \
  -H "Content-Type: application/json" \
  -d "$table1_payload" \
  "${BASE_URL}/api/datasets/${v2_conf_ds}/table1-results")"
if [[ "$t1_code" != "200" ]]; then
  echo "[FAIL] Expected HTTP 200 on F08 table1-results, got ${t1_code}" >&2
  cat "$TMP_DIR/table1.json" >&2 || true
  exit 1
fi

"$PYTHON_BIN" - "$TMP_DIR/table1.json" "$v2_n_final" <<'PY'
import json
import sys
from pathlib import Path

t1 = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
expected_n = int(sys.argv[2])
if not str(t1.get("result_id", "")).startswith("sha256:"):
    raise SystemExit("Table 1 missing sha256 result_id")
if int(t1.get("total_n", -1)) != expected_n:
    raise SystemExit(f"Table 1 total_n={t1.get('total_n')} != confirmed cohort n_final={expected_n}")
vars_by_name = {v["column_name"]: v for v in t1.get("variables", [])}
if vars_by_name["AGE"]["smd"]["status"] != "ok" or vars_by_name["AGE"]["p"]["status"] != "ok":
    raise SystemExit("AGE SMD/P did not evaluate to status=ok")
if vars_by_name["SEX"]["p"]["status"] != "ok":
    raise SystemExit("SEX Fisher exact P did not evaluate to status=ok")
PY

t1_neg_code="$(auth_curl -o /dev/null -w "%{http_code}" -X POST \
  -H "Content-Type: application/json" \
  -d "{\"project_id\":\"${v2_proj_id}\",\"dataset_id\":\"${v2_conf_ds}\",\"file_id\":\"${v2_conf_fid}\",\"study_design\":\"RWS\",\"group_column\":\"ARM\",\"variables\":[{\"column_name\":\"AGE\",\"p_enabled\":true,\"p_method\":null,\"method_confirmed\":true}]}" \
  "${BASE_URL}/api/datasets/${v2_conf_ds}/table1-results")"
if [[ "$t1_neg_code" != "422" ]]; then
  echo "[FAIL] Expected HTTP 422 on F08 method_confirmed without p_method, got ${t1_neg_code}" >&2
  exit 1
fi
echo "[PASS] [EXT 5/6] Verified F08 Table 1 (Welch t + Fisher exact + SMD, total_n=${v2_n_final}) + 422 negative guard"

# EXT 6/6: F10-R1a Report Create, Verify, Export DOCX/PDF + Negative Unbound Number Guard
# Note (P2-1): F10-R1a reports are append-only (no DELETE endpoint); each run appends and
# verifies exactly 1 synthetic smoke report inside SYN-ONCO-2026-V2 while leaving SYN-ONCO-2026 (v1) untouched.
reports_before_code="$(auth_curl -o "$TMP_DIR/reports_before.json" -w "%{http_code}" "${BASE_URL}/api/projects/${v2_proj_id}/reports")"
if [[ "$reports_before_code" != "200" ]]; then
  echo "[FAIL] Expected HTTP 200 listing v2 reports before EXT 6/6, got ${reports_before_code}" >&2
  exit 1
fi
v2_reports_before="$("$PYTHON_BIN" -c 'import json, pathlib, sys; print(len(json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))))' "$TMP_DIR/reports_before.json")"

rep_create_code="$(auth_curl -o "$TMP_DIR/rep_create.json" -w "%{http_code}" -X POST \
  -H "Content-Type: application/json" \
  -d "{\"cohort_draft_id\":\"${v2_draft_id}\",\"table1_request\":${table1_payload},\"locale\":\"zh\",\"title\":\"SYN Extended Smoke Report\"}" \
  "${BASE_URL}/api/projects/${v2_proj_id}/reports")"
if [[ "$rep_create_code" != "201" ]]; then
  echo "[FAIL] Expected HTTP 201 creating F10-R1a report, got ${rep_create_code}" >&2
  cat "$TMP_DIR/rep_create.json" >&2 || true
  exit 1
fi

"$PYTHON_BIN" - "$TMP_DIR/rep_create.json" > "$TMP_DIR/rep_meta.txt" <<'PY'
import json
import sys
from pathlib import Path

rep = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if rep.get("status") != "draft":
    raise SystemExit(f"Expected initial report status=draft, got {rep.get('status')}")
print(rep["id"], rep["revision"])
PY
read -r rep_id rep_rev < "$TMP_DIR/rep_meta.txt"

rep_verify_code="$(auth_curl -o "$TMP_DIR/rep_verify.json" -w "%{http_code}" -X POST "${BASE_URL}/api/projects/${v2_proj_id}/reports/${rep_id}/verify")"
if [[ "$rep_verify_code" != "200" ]]; then
  echo "[FAIL] Expected HTTP 200 verifying F10-R1a report, got ${rep_verify_code}" >&2
  cat "$TMP_DIR/rep_verify.json" >&2 || true
  exit 1
fi

docx_code="$(auth_curl -o "$TMP_DIR/report.docx" -w "%{http_code}" "${BASE_URL}/api/projects/${v2_proj_id}/reports/${rep_id}/export?format=docx")"
pdf_code="$(auth_curl -o "$TMP_DIR/report.pdf" -w "%{http_code}" "${BASE_URL}/api/projects/${v2_proj_id}/reports/${rep_id}/export?format=pdf")"
if [[ "$docx_code" != "200" || "$pdf_code" != "200" ]]; then
  echo "[FAIL] F10-R1a export failed: docx=${docx_code} pdf=${pdf_code}" >&2
  exit 1
fi

"$PYTHON_BIN" - "$TMP_DIR/report.docx" "$TMP_DIR/report.pdf" "$TMP_DIR/rep_create.json" "$TMP_DIR/tamper_payload.json" "$TMP_DIR/restore_payload.json" <<'PY'
import json
import sys
from pathlib import Path

docx_bytes = Path(sys.argv[1]).read_bytes()
pdf_bytes = Path(sys.argv[2]).read_bytes()
if not docx_bytes.startswith(b"PK") or len(docx_bytes) < 512:
    raise SystemExit("Exported DOCX bytes invalid")
if not pdf_bytes.startswith(b"%PDF-") or len(pdf_bytes) < 512:
    raise SystemExit("Exported PDF bytes invalid")

rep = json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))
orig_body = rep["body"]
orig_rev = int(rep["revision"])
Path(sys.argv[4]).write_text(
    json.dumps({"expected_revision": orig_rev, "body": orig_body + "\nHR=0.51"}, ensure_ascii=False),
    encoding="utf-8",
)
Path(sys.argv[5]).write_text(
    json.dumps({"expected_revision": orig_rev + 1, "body": orig_body}, ensure_ascii=False),
    encoding="utf-8",
)
PY

# Negative: Inject unbound fabricated number -> verify MUST return 422 UNBOUND_NUMBER & export MUST return 409
tamper_patch_code="$(auth_curl -o "$TMP_DIR/rep_tampered.json" -w "%{http_code}" -X PATCH \
  -H "Content-Type: application/json" \
  --data-binary "@$TMP_DIR/tamper_payload.json" \
  "${BASE_URL}/api/projects/${v2_proj_id}/reports/${rep_id}")"
tamper_verify_code="$(auth_curl -o "$TMP_DIR/rep_tamper_verify.json" -w "%{http_code}" -X POST "${BASE_URL}/api/projects/${v2_proj_id}/reports/${rep_id}/verify")"
tamper_export_code="$(auth_curl -o /dev/null -w "%{http_code}" "${BASE_URL}/api/projects/${v2_proj_id}/reports/${rep_id}/export?format=pdf")"
if [[ "$tamper_patch_code" != "200" || "$tamper_verify_code" != "422" || "$tamper_export_code" != "409" ]]; then
  echo "[FAIL] F10-R1a unbound-number negative guard failed: patch=${tamper_patch_code} verify=${tamper_verify_code} export=${tamper_export_code}" >&2
  exit 1
fi
if ! grep -q "UNBOUND_NUMBER" "$TMP_DIR/rep_tamper_verify.json"; then
  echo "[FAIL] Expected UNBOUND_NUMBER error detail on tampered report verify" >&2
  cat "$TMP_DIR/rep_tamper_verify.json" >&2
  exit 1
fi

# Restore this smoke report to clean verified state (retained as an append-only audit record in SYN-ONCO-2026-V2)
restore_patch_code="$(auth_curl -o /dev/null -w "%{http_code}" -X PATCH \
  -H "Content-Type: application/json" \
  --data-binary "@$TMP_DIR/restore_payload.json" \
  "${BASE_URL}/api/projects/${v2_proj_id}/reports/${rep_id}")"
restore_verify_code="$(auth_curl -o /dev/null -w "%{http_code}" -X POST "${BASE_URL}/api/projects/${v2_proj_id}/reports/${rep_id}/verify")"
if [[ "$restore_patch_code" != "200" || "$restore_verify_code" != "200" ]]; then
  echo "[FAIL] Failed to restore verified state on synthetic smoke report" >&2
  exit 1
fi

reports_after_code="$(auth_curl -o "$TMP_DIR/reports_after.json" -w "%{http_code}" "${BASE_URL}/api/projects/${v2_proj_id}/reports")"
v1_ds_after_code="$(auth_curl -o "$TMP_DIR/v1_ds_after.json" -w "%{http_code}" "${BASE_URL}/api/datasets?project_id=${syn_project_id}")"
if [[ "$reports_after_code" != "200" || "$v1_ds_after_code" != "200" ]]; then
  echo "[FAIL] Post-smoke asset count verification failed: reports=${reports_after_code} v1_ds=${v1_ds_after_code}" >&2
  exit 1
fi

v2_reports_after="$("$PYTHON_BIN" - "$TMP_DIR/reports_after.json" "$TMP_DIR/v1_ds_after.json" "$v2_reports_before" "$baseline_ds_count" <<'PY'
import json
import sys
from pathlib import Path

reports = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
v1_datasets = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
before_cnt = int(sys.argv[3])
expected_v1 = int(sys.argv[4])

if len(reports) != before_cnt + 1:
    raise SystemExit(f"Expected exactly +1 retained v2 smoke report ({before_cnt} -> {before_cnt + 1}), got {len(reports)}")
if len(v1_datasets) != expected_v1:
    raise SystemExit(f"Unexpected SYN-ONCO-2026 v1 dataset count drift: {len(v1_datasets)} != {expected_v1}")
print(len(reports))
PY
)"
echo "[PASS] [EXT 6/6] Verified F10-R1a report create/verify/export (DOCX+PDF) + 422 UNBOUND_NUMBER / 409 guard (retained +1 verified synthetic report in SYN-ONCO-2026-V2: ${v2_reports_before}->${v2_reports_after}; SYN-ONCO-2026 v1 datasets unchanged=${baseline_ds_count})"

echo "=== SMOKE_TRIAL_PASS (${DISPLAY_BASE_URL}) ==="
