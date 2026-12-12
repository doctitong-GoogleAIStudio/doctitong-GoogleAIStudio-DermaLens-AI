#!/usr/bin/env bash
#
# Show one account's credits and recent analyses — the first thing to run when
# someone says "I was charged a credit and got no result".
#
# Run on the server, as root, from anywhere:
#
#   bash scripts/credit-history.sh person@example.com          # last 15 analyses
#   bash scripts/credit-history.sh person@example.com 40       # last 40
#
# Read-only: it writes nothing.
#
# How to read it. Every analysis is logged with the HTTP status the server
# answered:
#
#   200  the analysis succeeded and cost one credit (or the free analysis).
#        If the person says they never saw it, the result was produced but
#        lost on the way back — the phone went offline, or the app was closed,
#        before the response arrived. The server cannot tell; the credit was
#        legitimately spent. Refund it with grant-credits.sh if you choose to.
#   other the analysis failed. Any credit reserved for it is returned
#        automatically, so a run of failures should not lower the balance.
#
# Credits are spent only on 200s. The summary at the bottom estimates the
# balance that implies and flags a mismatch (see the comment there for when the
# estimate can be off).
#
# Like grant-credits.sh it runs mongosh inside the mongo container with that
# container's own credentials, and passes input through environment variables.

set -euo pipefail

usage() {
	sed -n '/^#   bash/p' "$0" | sed 's/^#   /  /' >&2
	exit 2
}

[ $# -ge 1 ] && [ $# -le 2 ] || usage
EMAIL="$1"
LIMIT="${2:-15}"
if ! [[ "$LIMIT" =~ ^[0-9]+$ ]] || [ "$LIMIT" -lt 1 ] || [ "$LIMIT" -gt 500 ]; then
	echo "Limit must be a whole number from 1 to 500 (got '$LIMIT')." >&2
	exit 2
fi

REPO_DIR="${REPO_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$REPO_DIR"

DB_NAME="$(grep -E '^DB_NAME=' backend/.env 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d '"'"'"' ' || true)"
DB_NAME="${DB_NAME:-dermalens}"
FREE="$(grep -E '^FREE_ANALYSES=' backend/.env 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d '"'"'"' ' || true)"
FREE="${FREE:-1}"

docker compose ps --status running --services 2>/dev/null | grep -qx mongo \
	|| { echo "The 'mongo' service is not running in $REPO_DIR." >&2; exit 1; }

read -r -d '' HIST_JS <<'JS' || true
const email = (process.env.HIST_EMAIL || "").trim().toLowerCase();
const limit = parseInt(process.env.HIST_LIMIT, 10);
const free = parseInt(process.env.HIST_FREE, 10);
const d = db.getSiblingDB(process.env.HIST_DB);

const u = d.users.findOne({ email: email }, { _id: 1, email: 1, full_name: 1, created_at: 1 });
if (!u) {
  print(`No account with email ${email}.`);
  quit(3);
}
const uid = u._id.toString();
const fmt = (t) => (t ? new Date(t).toISOString().replace("T", " ").slice(0, 19) + " UTC" : "?");
const balance = ((d.credit_balances.findOne({ user_id: uid }) || {}).balance) || 0;

print(`Account  : ${u.full_name || "(no name)"} <${u.email}>`);
print(`Balance  : ${balance} credit(s)`);
print("");

print("Credits added:");
let granted = 0;
d.credit_purchases.find({ user_id: uid }).sort({ verified_at: 1 }).forEach((p) => {
  if (p.credited_at) granted += p.credits || 0;
  const src = p.product_id === "admin_grant" ? `admin grant "${p.reason || ""}"` : `Play purchase ${p.product_id}`;
  print(`  ${fmt(p.verified_at)}  +${p.credits}  ${src}${p.credited_at ? "" : "  (NOT credited)"}`);
});
if (granted === 0) print("  none");
print("");

const all = d.analysis_logs.find({ user_id: uid }).sort({ created_at: 1 }).toArray();
const ok = all.filter((r) => r.status === 200).length;
print(`Analyses : ${all.length} total, ${ok} succeeded, ${all.length - ok} failed  (latest ${Math.min(limit, all.length)} shown)`);
all.slice(-limit).forEach((r) => {
  const secs = ((r.latency_ms || 0) / 1000).toFixed(1);
  const what = r.status === 200 ? "ok      " : `FAILED ${r.status}`;
  print(`  ${fmt(r.created_at)}  ${what}  ${secs}s  ${r.image_count || "?"} photo(s)`);
});
print("");

// analysis_logs does not record whether a credit paid for a run, so this is an
// estimate: successes after the first credit was added are counted as paid.
// It is exact when credits arrived after the free analysis was used and the
// balance never ran dry mid-way; while ENFORCE_PAYWALL is off, runs made at a
// zero balance are free and make it overcount.
const firstCredit = d.credit_purchases.find({ user_id: uid, credited_at: { $ne: null } })
  .sort({ verified_at: 1 }).limit(1).toArray()[0];
if (!firstCredit) {
  print("Check    : no credits were ever added, so nothing to reconcile.");
} else {
  const since = firstCredit.verified_at;
  const paid = all.filter((r) => r.status === 200 && r.created_at > since).length;
  const expected = granted - paid;
  print(`Check    : ${granted} added − ${paid} succeeded since ${fmt(since)} = ${expected} expected (estimate)`);
  print(
    expected === balance
      ? "           matches the balance."
      : `           differs from the balance of ${balance}. Read the timeline above, and check the backend log for "CREDIT REFUND FAILED" or "CREDITS OWED".`,
  );
}
JS

docker compose exec -T \
	-e HIST_EMAIL="$EMAIL" \
	-e HIST_LIMIT="$LIMIT" \
	-e HIST_FREE="$FREE" \
	-e HIST_DB="$DB_NAME" \
	-e HIST_JS="$HIST_JS" \
	mongo sh -c '
		mongosh --quiet \
			--username "$MONGO_INITDB_ROOT_USERNAME" \
			--password "$MONGO_INITDB_ROOT_PASSWORD" \
			--authenticationDatabase admin \
			--eval "$HIST_JS"
	'
