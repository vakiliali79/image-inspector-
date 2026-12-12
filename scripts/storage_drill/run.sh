#!/bin/bash
# Full-stack storage drill for a TEST MACHINE (never the VPS): OpenBao (Shamir 3/2) +
# reaper + key holder + a bot stand-in, each in its own user ID, then backup, purge,
# key-holder restart, restore and verification (docs/phases/PHASE_15.md).
#
#   sudo scripts/storage_drill/run.sh        # needs root (chown of the secret files)
#
# It uses its own Compose project "iidrill" with throw-away volumes, removed at the end.
# The unseal shares and the root token stay in shell variables only, and no token is
# printed. It refuses to run where the real project's volumes exist.
set -euo pipefail
REPO=$(cd "$(dirname "$0")/../.." && pwd)
DRILL="$REPO/scripts/storage_drill"
if [ -n "$(docker volume ls -q --filter name='^image-inspector_')" ]; then
    echo "refused: volumes of the real project exist on this machine (use a test machine)" >&2
    exit 3
fi
if ! docker image inspect image-inspector:deepseek >/dev/null 2>&1; then
    echo "build the image first: docker compose build" >&2
    exit 2
fi
D=$(mktemp -d /tmp/iidrill.XXXXXX)
cleanup() {
    (cd "$D" && $C --profile kms --profile storage --profile restore down -v >/dev/null 2>&1) || true
    rm -f "$D/secrets/kms_credential" "$D/secrets/reaper_token"
}
cp "$REPO/compose.yaml" "$D/"; mkdir -p "$D/docker" "$D/secrets"; cp -r "$REPO/docker/openbao" "$D/docker/"
cp "$DRILL/drill_bot.py" "$D/drill_bot.py"; chmod 644 "$D/drill_bot.py"
cd "$D"
: > secrets/kms_credential; : > secrets/reaper_token
C="docker compose -p iidrill --env-file /dev/null"
trap cleanup EXIT
echo "== 1. OpenBao up"
$C --profile kms up -d openbao
for i in $(seq 1 30); do $C exec -T openbao bao status >/dev/null 2>&1; rc=$?; [ $rc -eq 2 ] && break; sleep 1; done || true
INIT=$($C exec -T openbao bao operator init -key-shares=3 -key-threshold=2 -format=json)
S1=$(echo "$INIT" | python3 -c 'import json,sys; print(json.load(sys.stdin)["unseal_keys_b64"][0])')
S2=$(echo "$INIT" | python3 -c 'import json,sys; print(json.load(sys.stdin)["unseal_keys_b64"][1])')
ROOT=$(echo "$INIT" | python3 -c 'import json,sys; print(json.load(sys.stdin)["root_token"])')
unset INIT
$C exec -T openbao bao operator unseal "$S1" >/dev/null
$C exec -T openbao bao operator unseal "$S2" >/dev/null
sleep 3
printf '%s\n' "$ROOT" | $C exec -T openbao sh /openbao/setup/setup.sh configure
printf '%s\n' "$ROOT" | $C exec -T openbao sh /openbao/setup/setup.sh token keyholder > secrets/kms_credential
printf '%s\n' "$ROOT" | $C exec -T openbao sh /openbao/setup/setup.sh token reaper > secrets/reaper_token
chown root:10040 secrets/kms_credential; chmod 0440 secrets/kms_credential
chown 10002:10002 secrets/reaper_token; chmod 0400 secrets/reaper_token
echo "credential bytes: $(wc -c < secrets/kms_credential) (value not shown)"
echo "== 2. key holder + reaper up"
$C run --rm --no-deps --entrypoint true bot   # creates bot-data with the image's owner/mode
$C --profile kms --profile storage up -d keyholder reaper
sleep 4
$C --profile storage ps --format '{{.Service}} {{.State}}'
echo "== 3. bot stand-in: populate (bootstrap, store, soft-delete, backup, purge)"
BOT="$C run --rm --no-deps -T -e PYTHONPATH=/app -e APP_ENV=production -e DATA_READ_GID=10020 -v $D/drill_bot.py:/drill/drill_bot.py:ro --entrypoint python bot /drill/drill_bot.py"
$BOT populate | tee populate.json
echo "== 4. key holder reads the database with the bot stopped; cannot write it"
$C --profile storage exec -T keyholder python -c '
import sqlite3
c = sqlite3.connect("file:/app/data/image_inspector.sqlite3?mode=ro", uri=True)
print("epoch rows:", c.execute("SELECT COUNT(*) FROM epoch_keys").fetchone()[0])
try:
    c.execute("DELETE FROM epoch_keys"); print("WRITE ALLOWED")
except sqlite3.Error as e:
    print("write refused:", type(e).__name__)
import os
for p in ("/app/data/blobs", "/run/secrets/kms_credential"):
    try:
        os.listdir(p) if p.endswith("blobs") else open(p).close(); print("readable:", p)
    except OSError as e: print("denied:", p, e.errno)
try:
    os.listdir("/app/data"); print("LISTING ALLOWED")
except OSError as e: print("data dir listing denied:", e.errno)
'
echo "-- bot container sees no KMS credential:"
$C run --rm --no-deps -T --entrypoint sh bot -c 'ls /run/secrets 2>&1 || true; id'
echo "-- data volume modes:"
$C run --rm --no-deps -T --entrypoint sh bot -c 'ls -ln /app/data | head; stat -c "%a %u:%g %n" /app/data /app/data/image_inspector.sqlite3*'
echo "== 5. key holder restart (reloads keys from the database through OpenBao)"
$C --profile storage restart keyholder; sleep 4
$C --profile storage logs --no-log-prefix keyholder | tail -3
echo "== 6. restore the backup set"
SET=$(python3 -c 'import json; print(json.load(open("populate.json"))["backup"])')
$C stop bot api keyholder >/dev/null 2>&1 || true
$C --profile restore run --rm -T restore --set "/app/backup/sets/$SET.iibk"; echo "restore rc=$?"
$C --profile storage up -d keyholder; sleep 4
echo "== 7. bot stand-in: verify"
$BOT verify | tee verify.json
echo "== 8. reaper log"
$C --profile kms logs --no-log-prefix reaper | tail -3
python3 - verify.json <<'PY'
import json, sys
checks = json.load(open(sys.argv[1]))["checks"]
print("RESULT:", "PASS" if all(checks.values()) else "FAIL", checks)
sys.exit(0 if all(checks.values()) else 1)
PY
