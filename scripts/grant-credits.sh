#!/usr/bin/env bash
#
# Grant analysis credits to one account by hand.
#
# Two uses:
#   * Testing on a sideloaded APK, which cannot buy from Google Play, so the
#     credit path (balance shown, one spent per analysis, refunded on failure)
#     can still be exercised.
#   * Repairing a customer who paid but was not credited — the backend logs
#     "CREDITS OWED user=... credits=N" when that happens.
#
# Run on the server, as root, from anywhere:
#
#   bash scripts/grant-credits.sh person@example.com 5 "APK testing"          # dry run
#   bash scripts/grant-credits.sh person@example.com 5 "APK testing" --apply  # grant
#
# Dry run by default: it shows the account it found and its balance, and writes
# nothing until you add --apply.
#
# Every grant is recorded in credit_purchases as product "admin_grant" with the
# reason, so the ledger still accounts for where each credit came from, and
# account deletion and the cleanup script treat it like any other purchase row.
#
# It talks to MongoDB through the running mongo container, using that
# container's own root credentials, so nothing needs installing on the host and
# no password appears in this script, the process list or shell history. The
# email, count and reason reach mongosh as environment variables rather than
# being spliced into JavaScript, so no input can change what the script runs.

set -euo pipefail

usage() {
	sed -n '/^#   bash/p' "$0" | sed 's/^#   /  /' >&2
	exit 2
}

[ $# -ge 3 ] || usage
EMAIL="$1"
COUNT="$2"
REASON="$3"
APPLY=0
[ "${4:-}" = "--apply" ] && APPLY=1
[ $# -le 4 ] || usage

if ! [[ "$COUNT" =~ ^[0-9]+$ ]] || [ "$COUNT" -lt 1 ] || [ "$COUNT" -gt 1000 ]; then
	echo "Count must be a whole number from 1 to 1000 (got '$COUNT')." >&2
	exit 2
fi
if [ -z "${REASON// /}" ]; then
	echo "Give a reason; it is stored with the grant." >&2
	exit 2
fi

REPO_DIR="${REPO_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$REPO_DIR"

DB_NAME="$(grep -E '^DB_NAME=' backend/.env 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d '"'"'"' ' || true)"
DB_NAME="${DB_NAME:-dermalens}"

docker compose ps --status running --services 2>/dev/null | grep -qx mongo \
	|| { echo "The 'mongo' service is not running in $REPO_DIR." >&2; exit 1; }

read -r -d '' GRANT_JS <<'JS' || true
const email = (process.env.GRANT_EMAIL || "").trim().toLowerCase();
const n = parseInt(process.env.GRANT_N, 10);
const reason = process.env.GRANT_REASON || "";
const apply = process.env.GRANT_APPLY === "1";
const d = db.getSiblingDB(process.env.GRANT_DB);

const u = d.users.findOne({ email: email }, { _id: 1, email: 1, full_name: 1 });
if (!u) {
  print(`No account with email ${email}. Check the address the app was signed up with.`);
  quit(3);
}
const uid = u._id.toString();
const before = ((d.credit_balances.findOne({ user_id: uid }) || {}).balance) || 0;
print(`Account : ${u.full_name || "(no name)"} <${u.email}>`);
print(`Balance : ${before}`);
print(`Grant   : +${n}  "${reason}"`);

if (!apply) {
  print("Dry run: nothing was written. Re-run with --apply to grant.");
  quit(0);
}

const now = new Date();
// Ledger row first, so the grant is on record even if the increment fails;
// the same order the backend uses for real purchases.
d.credit_purchases.insertOne({
  purchase_token: `admin-grant:${new ObjectId().toString()}`,
  user_id: uid,
  product_id: "admin_grant",
  credits: n,
  order_id: null,
  reason: reason,
  verified_at: now,
  credited_at: now,
});
d.credit_balances.updateOne(
  { user_id: uid },
  { $inc: { balance: n }, $set: { updated_at: now } },
  { upsert: true },
);
const after = d.credit_balances.findOne({ user_id: uid }).balance;
print(`Done    : balance ${before} -> ${after}`);
JS

docker compose exec -T \
	-e GRANT_EMAIL="$EMAIL" \
	-e GRANT_N="$COUNT" \
	-e GRANT_REASON="$REASON" \
	-e GRANT_APPLY="$APPLY" \
	-e GRANT_DB="$DB_NAME" \
	-e GRANT_JS="$GRANT_JS" \
	mongo sh -c '
		mongosh --quiet \
			--username "$MONGO_INITDB_ROOT_USERNAME" \
			--password "$MONGO_INITDB_ROOT_PASSWORD" \
			--authenticationDatabase admin \
			--eval "$GRANT_JS"
	'
