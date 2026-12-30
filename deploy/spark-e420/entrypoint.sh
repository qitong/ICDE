#!/usr/bin/env bash
set -euo pipefail

mkdir -p /data/db /data/uploads

cd /app/backend

echo "[icde-entrypoint] Seeding/verifying 100% synthetic SYN-ONCO-2026 (v1) & SYN-ONCO-2026-V2 trial data..."
python -m scripts.seed_syn_trial_data --include-v2

echo "[icde-entrypoint] Starting ICDE trial server on 0.0.0.0:${ICDE_PORT:-8613}..."
exec uvicorn app.main:app --host 0.0.0.0 --port "${ICDE_PORT:-8613}" --workers 1
