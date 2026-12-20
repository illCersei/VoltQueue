#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
if [[ ! -e .env ]]; then
    python3 - <<'PY'
import base64
import secrets
with open(".env", "x") as config:
    for name in ("DB_PASSWORD", "CACHE_PASSWORD"):
        print(name + "=" + secrets.token_hex(24), file=config)
    print("DATA_KEY=" + base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(), file=config)
PY
fi
set -a
source .env
set +a
docker compose up -d --wait
if [[ ! -x .venv/bin/python ]]; then
    python3 -m venv .venv
fi
if ! cmp -s requirements.txt .venv/installed.txt; then
    .venv/bin/python -m pip install -r requirements.txt
    cp requirements.txt .venv/installed.txt
fi
exec .venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8765
