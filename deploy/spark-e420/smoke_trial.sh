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

if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

ICDE_BIND_IP="${CLI_BIND_IP:-${ICDE_BIND_IP:-100.121.92.1}}"
ICDE_PORT="${CLI_PORT:-${ICDE_PORT:-8613}}"
ICDE_ALLOW_PUBLIC_BIND="${CLI_ALLOW_PUBLIC:-${ICDE_ALLOW_PUBLIC_BIND:-0}}"
BASE_URL="${CLI_BASE_URL:-http://${ICDE_BIND_IP}:${ICDE_PORT}}"
BASE_URL="${BASE_URL%/}"
AUTH_USER="${CLI_USER:-${ICDE_AUTH_USER:-icde-trial}}"
AUTH_PASSWORD="${CLI_PASS:-${ICDE_AUTH_PASSWORD:-}}"
AUTH_TOKEN="${CLI_TOKEN:-${ICDE_AUTH_TOKEN:-}}"

if [[ -z "$AUTH_PASSWORD" && -z "$AUTH_TOKEN" ]]; then
  echo "[FAIL] Neither ICDE_AUTH_PASSWORD nor ICDE_AUTH_TOKEN is set for smoke verification." >&2
  exit 1
fi

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/icde_smoke_XXXXXX")"
TEMP_SCRIPT_ID=""
syn_project_id=""

auth_curl() {
  if [[ -n "$AUTH_PASSWORD" ]]; then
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

PYTHON_BIN="${PYTHON_BIN:-python3}"

echo "=== ICDE Synthetic Trial Positive & Negative Smoke Verification (${BASE_URL}) ==="

# 1. Positive: Unauthenticated /healthz -> 200
healthz_code="$(curl -sS -o "$TMP_DIR/healthz.json" -w "%{http_code}" "${BASE_URL}/healthz")"
if [[ "$healthz_code" != "200" ]]; then
  echo "[FAIL] Expected 200 on GET /healthz, got ${healthz_code}" >&2
  exit 1
fi
echo "[PASS] 1/9 GET /healthz returned 200 without credentials"

# 2. Negative: Unauthenticated /, /api/projects, POST /api/harness/mcp -> 401 + WWW-Authenticate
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

# 3. Negative: Host wildcard bind check on spark-e420 (or when CHECK_HOST_BIND=1)
host_short="$(hostname -s 2>/dev/null || hostname || echo unknown)"
if [[ "${CHECK_HOST_BIND:-0}" == "1" || "$host_short" == *"spark-e420"* ]]; then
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
echo "[PASS] 4/9 Authenticated SPA index.html and ${asset_path} returned 200"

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
if [[ "${REQUIRE_ADJACENT_8600:-0}" == "1" || "$host_short" == *"spark-e420"* ]]; then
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

echo "=== SMOKE_TRIAL_PASS (${BASE_URL}) ==="
