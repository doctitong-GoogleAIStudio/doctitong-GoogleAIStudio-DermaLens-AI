#!/usr/bin/env bash
# Run the backend test suite against a running deployment, safely.
#
# WHY THIS EXISTS
#   The suite is an integration suite: it talks to a live API over HTTP *and* to
#   that API's MongoDB directly with pymongo. Pointing it straight at a
#   production deployment goes wrong two ways at once:
#
#     1. It writes. Roughly two dozen signups, plus the account-deletion suite,
#        which leaves account_deletions records a TTL index keeps for two years.
#     2. It usually cannot see the database. A production compose file only
#        `expose`s mongo inside the Docker network, so MONGO_URL from your
#        laptop resolves to your *own* mongo -- the tests then drive one
#        database while asserting against another, and every DB-backed
#        assertion is meaningless rather than merely failing.
#
#   This script sidesteps both. It runs on the deployment host, in a throwaway
#   container built from the image already serving traffic, on the stack's own
#   Docker network (so `mongo` resolves), against a SEPARATE database. The live
#   data is never read or written.
#
#   No GEMINI_API_KEY and no mail provider are passed, so the handful of tests
#   that would spend real money or send real mail skip themselves. That is the
#   intended outcome, not a gap: see `requires_gemini` in backend/tests/conftest.py.
#
# USAGE
#   Run it on the host where the stack runs, from the repository root. That host
#   needs to be Linux: Docker Desktop will not bind-mount a Git Bash path with
#   spaces in it, and the script stops with a clear message if the mount is
#   empty rather than reporting an empty suite.
#
#     scripts/run-backend-suite.sh [--db NAME] [--keep|--drop] [-- PYTEST_ARGS...]
#
#     --db NAME   database to use (default: <live db>_test)
#     --keep      do not drop the test database afterwards
#     --drop      drop the test database and exit, running no tests
#     --          everything after this is passed through to pytest
#
#   Examples:
#     scripts/run-backend-suite.sh
#     scripts/run-backend-suite.sh --keep -- -k deletion -x
#     scripts/run-backend-suite.sh --drop          # clean up after a --keep
#
# WHAT IT DOES NOT DO
#   It does not touch the live containers, the compose files, or the host's
#   Python environment. The test container is --rm and the repo is mounted
#   read-only.
set -euo pipefail

SERVICE=backend
TEST_DB=""
KEEP=0
DROP_ONLY=0
PYTEST_ARGS=()

while [ $# -gt 0 ]; do
  case "$1" in
    --db)   TEST_DB="${2:?--db needs a name}"; shift 2 ;;
    --keep) KEEP=1; shift ;;
    --drop) DROP_ONLY=1; shift ;;
    --)     shift; PYTEST_ARGS=("$@"); break ;;
    -h|--help) sed -n '2,42p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)      echo "unknown argument: $1 (try --help)" >&2; exit 2 ;;
  esac
done

cd "$(dirname "$0")/.."
command -v docker >/dev/null || { echo "docker is not on PATH -- run this on the deployment host" >&2; exit 1; }

CONTAINER=$(docker compose ps -q "$SERVICE" 2>/dev/null || true)
[ -n "$CONTAINER" ] || { echo "the '$SERVICE' service is not running here; start the stack first" >&2; exit 1; }

env_of() { docker inspect "$CONTAINER" --format '{{range .Config.Env}}{{println .}}{{end}}' | sed -n "s/^$1=//p"; }

IMAGE=$(docker inspect "$CONTAINER" --format '{{.Config.Image}}')
NETWORK=$(docker inspect "$CONTAINER" --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' | head -1)
MONGO_URL=$(env_of MONGO_URL)
LIVE_DB=$(env_of DB_NAME)

[ -n "$MONGO_URL" ] || { echo "could not read MONGO_URL from the running container" >&2; exit 1; }
[ -n "$LIVE_DB" ]   || { echo "could not read DB_NAME from the running container" >&2; exit 1; }
[ -n "$NETWORK" ]   || { echo "could not determine the container's network" >&2; exit 1; }

: "${TEST_DB:=${LIVE_DB}_test}"

# Guards. The whole point is that the suite cannot reach live data, so refuse
# rather than proceed if anything would let it.
if [ "$TEST_DB" = "$LIVE_DB" ]; then
  echo "refusing: --db '$TEST_DB' is the live database" >&2; exit 1
fi
# A database in the URL path would override DB_NAME for some drivers and make
# the isolation a fiction.
case "${MONGO_URL#mongodb*://}" in
  */?*) path="${MONGO_URL#mongodb*://}"; path="${path#*/}"; path="${path%%\?*}"
        [ -z "$path" ] || { echo "refusing: MONGO_URL carries a database path ('$path')" >&2; exit 1; } ;;
esac

echo "image      : $IMAGE"
echo "network    : $NETWORK"
echo "live db    : $LIVE_DB  (not touched)"
echo "test db    : $TEST_DB"
echo

if [ "$DROP_ONLY" = "1" ]; then
  KEEP=0
  RC=0
else
docker run --rm \
  --name "backend-suite-$$" \
  --network "$NETWORK" \
  -v "$PWD/backend/tests:/app/tests:ro" \
  -e MONGO_URL="$MONGO_URL" \
  -e DB_NAME="$TEST_DB" \
  -e JWT_SECRET="$(openssl rand -hex 32)" \
  -e EXPO_PUBLIC_BACKEND_URL=http://127.0.0.1:8000 \
  -e PYTHONDONTWRITEBYTECODE=1 \
  -e WEB_CONCURRENCY=1 \
  "$IMAGE" \
  bash -c '
set -e
cd /app
pip install -q --no-warn-script-location -r requirements-dev.txt
uvicorn server:app --host 127.0.0.1 --port 8000 --log-level warning &
API=$!
for _ in $(seq 1 60); do
  curl -fsS -m 2 http://127.0.0.1:8000/api/health >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS -m 5 http://127.0.0.1:8000/api/health || { echo "the API under test never came up"; exit 1; }
echo
# Without this, a bind mount that did not take just yields "no tests ran",
# which reads like an empty suite rather than a mounting problem. Docker
# Desktop silently mounts nothing for a Git Bash path containing spaces
# (/e/Some Dir/...), so run this on the Linux deployment host.
if [ ! -f /app/tests/conftest.py ]; then
  echo "the tests directory did not mount at /app/tests -- nothing to run." >&2
  echo "run this on the deployment host, from the repository root." >&2
  exit 1
fi
# `pytest`, not python -m pytest, is not on PATH: pip installs to ~/.local/bin
# and the image runs as a non-root user.
set +e   # a failing suite must still reach the kill below and report its own status
python -m pytest tests -q -p no:cacheprovider -rs "$@"
RC=$?
set -e
kill $API 2>/dev/null || true
exit $RC
' -- "${PYTEST_ARGS[@]+"${PYTEST_ARGS[@]}"}" && RC=0 || RC=$?
fi

if [ "$KEEP" = "1" ]; then
  echo
  echo "kept '$TEST_DB' (--keep). Drop it without re-running the suite:"
  echo "  $0 --db $TEST_DB --drop"
else
  echo
  echo "dropping '$TEST_DB'..."
  docker run --rm --network "$NETWORK" \
    -e MONGO_URL="$MONGO_URL" -e TEST_DB="$TEST_DB" -e LIVE_DB="$LIVE_DB" \
    "$IMAGE" python -c '
import os
from pymongo import MongoClient
test_db, live_db = os.environ["TEST_DB"], os.environ["LIVE_DB"]
# Belt and braces: this runs with root credentials, so re-check here too.
if test_db == live_db or not test_db:
    raise SystemExit(f"guard: refusing to drop {test_db!r}")
c = MongoClient(os.environ["MONGO_URL"])
c.drop_database(test_db)
print("  dropped:", test_db)
print("  remaining:", sorted(d for d in c.list_database_names() if d not in ("admin", "config", "local")))
c.close()
'
fi

exit "$RC"
