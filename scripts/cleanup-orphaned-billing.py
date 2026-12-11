#!/usr/bin/env python3
"""One-off cleanup for billing rows stranded by earlier account deletions.

WHY THIS EXISTS

`_delete_user_account` in backend/server.py used to clean only the collections
the *subscription* model created. When subscriptions were replaced by consumable
credit packs, three user-keyed collections were added and the deletion path was
never extended to cover them, so every account deleted between those two changes
left rows behind:

    credit_balances      the person's remaining balance, keyed by user_id
    credit_purchases     one row per verified Play purchase, keyed by user_id
    email_verifications  a pending verification token, keyed by user_id

The deletion path now handles all three, but only for deletions from that point
on. This script fixes the rows already stranded. It is safe to run on a database
that has none: it reports zero and changes nothing.

WHAT IT DOES, AND WHY EACH COLLECTION IS TREATED DIFFERENTLY

    credit_balances      DELETED. The balance is meaningless without its owner,
                         and the app's delete dialog already tells the person
                         that remaining credits are lost. A re-registered
                         account gets a fresh _id, so it could never have
                         reclaimed this row anyway.

    credit_purchases     DE-IDENTIFIED (user_id -> None, deleted_user -> True),
                         NEVER DELETED. The unique index on purchase_token is
                         the only thing stopping one Google Play purchase from
                         being credited twice. Delete these rows and anyone
                         could delete their account, register again, and
                         re-redeem every purchase they ever made for free
                         credits. Keeping the token while dropping the user_id
                         preserves the replay guard and removes the link to a
                         person -- the same trade-off analysis_logs already
                         makes.

    email_verifications  DELETED. A live token that would verify an address for
                         an account that no longer exists. The expires_at TTL
                         would eventually reap these, but only after the window,
                         and a token outliving its account is wrong regardless.

An "orphan" is a row whose user_id is a well-formed ObjectId string with no
matching document in `users`. Rows already de-identified (user_id = None) are
skipped, which is what makes the script idempotent.

SAFETY

  * Dry run by default. Nothing is written without --apply.
  * Every candidate is re-checked against `users` immediately before it is
    written, so a user created between the scan and the write is never touched.
  * Rows whose user_id is not a valid ObjectId cannot be checked against
    `users` at all, so they are reported and skipped unless you pass
    --include-malformed. The backend only ever writes str(ObjectId), so these
    should not exist; if any turn up, look at them before acting.
  * Reads MONGO_URL and DB_NAME from backend/.env, exactly like the server.
    Override with the environment or --mongo-url / --db-name.

USAGE

    python scripts/cleanup-orphaned-billing.py              # dry run, default
    python scripts/cleanup-orphaned-billing.py --apply
    python scripts/cleanup-orphaned-billing.py --apply --quiet

Back up the database first, as with any one-off mutation.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"

try:
    from bson import ObjectId
    from dotenv import load_dotenv
    from motor.motor_asyncio import AsyncIOMotorClient
except ImportError as exc:  # pragma: no cover
    sys.exit(
        f"Missing a dependency ({exc.name}). Install the backend requirements first:\n"
        f"    pip install -r {BACKEND_DIR / 'requirements.txt'}"
    )

SAMPLE_LIMIT = 5


def log(msg: str = "") -> None:
    print(msg, flush=True)


async def live_user_ids(db) -> set[str]:
    """Every _id in `users`, as the string form the billing rows store."""
    ids: set[str] = set()
    async for doc in db.users.find({}, {"_id": 1}):
        ids.add(str(doc["_id"]))
    return ids


async def scan(db, collection: str, live: set[str], projection: dict):
    """Split a collection's identified rows into orphans and malformed ones."""
    orphans, malformed = [], []
    async for doc in db[collection].find({"user_id": {"$ne": None}}, projection):
        uid = doc.get("user_id")
        if not isinstance(uid, str) or not ObjectId.is_valid(uid):
            malformed.append(doc)
        elif uid not in live:
            orphans.append(doc)
    return orphans, malformed


async def confirm_orphan(db, uid, allow_malformed: bool = False) -> bool:
    """Re-check one id against `users` right before writing, to close the race.

    A user_id that is not a valid ObjectId can never match a `users` document,
    so such a row is orphaned by definition -- but it cannot be confirmed the
    normal way, so it is only acted on when --include-malformed says to.
    """
    if not isinstance(uid, str) or not ObjectId.is_valid(uid):
        return allow_malformed
    return await db.users.find_one({"_id": ObjectId(uid)}, {"_id": 1}) is None


def describe(collection: str, orphans: list, malformed: list, extra: str = "") -> None:
    log(f"  {collection}")
    log(f"    orphaned rows : {len(orphans)}{extra}")
    if malformed:
        log(f"    malformed     : {len(malformed)}  (user_id is not a valid ObjectId)")
    for doc in orphans[:SAMPLE_LIMIT]:
        bits = [f"user_id={doc.get('user_id')}"]
        if "balance" in doc:
            bits.append(f"balance={doc['balance']}")
        if "product_id" in doc:
            bits.append(f"product={doc['product_id']}")
        if "credits" in doc:
            bits.append(f"credits={doc['credits']}")
        log(f"      - {', '.join(bits)}")
    if len(orphans) > SAMPLE_LIMIT:
        log(f"      ... and {len(orphans) - SAMPLE_LIMIT} more")


async def run(args) -> int:
    load_dotenv(BACKEND_DIR / ".env")

    mongo_url = args.mongo_url or os.environ.get("MONGO_URL")
    db_name = args.db_name or os.environ.get("DB_NAME")
    if not mongo_url or not db_name:
        sys.exit(
            "MONGO_URL and DB_NAME must be set. Looked in the environment and in\n"
            f"{BACKEND_DIR / '.env'}. Pass --mongo-url/--db-name to override."
        )

    client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=10_000)
    db = client[db_name]

    try:
        await client.admin.command("ping")
    except Exception as exc:
        sys.exit(f"Could not reach MongoDB at {mongo_url}: {exc}")

    mode = "APPLY (writes)" if args.apply else "DRY RUN (no writes)"
    log(f"Database : {db_name}")
    log(f"Mode     : {mode}")
    log()

    live = await live_user_ids(db)
    log(f"Live accounts in `users`: {len(live)}")
    log()

    bal_orphans, bal_bad = await scan(
        db, "credit_balances", live, {"user_id": 1, "balance": 1}
    )
    pur_orphans, pur_bad = await scan(
        db, "credit_purchases", live, {"user_id": 1, "product_id": 1, "credits": 1}
    )
    ver_orphans, ver_bad = await scan(db, "email_verifications", live, {"user_id": 1})

    log("Found:")
    describe("credit_balances", bal_orphans, bal_bad,
             f"  ({sum(int(d.get('balance') or 0) for d in bal_orphans)} credits stranded)")
    describe("credit_purchases", pur_orphans, pur_bad)
    describe("email_verifications", ver_orphans, ver_bad)
    log()

    malformed_total = len(bal_bad) + len(pur_bad) + len(ver_bad)
    if malformed_total and not args.include_malformed:
        log(f"Skipping {malformed_total} malformed row(s). The backend only ever writes")
        log("str(ObjectId), so inspect these by hand before using --include-malformed.")
        log()

    if args.include_malformed:
        bal_orphans += bal_bad
        pur_orphans += pur_bad
        ver_orphans += ver_bad

    stranded_credits = sum(int(d.get("balance") or 0) for d in bal_orphans)
    total = len(bal_orphans) + len(pur_orphans) + len(ver_orphans)
    if total == 0:
        log("Nothing to clean up.")
        client.close()
        return 0

    if not args.apply:
        log("Dry run: nothing was changed. Re-run with --apply to perform the cleanup.")
        client.close()
        return 0

    # --- writes from here ---------------------------------------------------
    deleted_balances = deleted_tokens = deidentified = 0
    skipped = 0

    for doc in bal_orphans:
        uid = doc.get("user_id")
        if not await confirm_orphan(db, uid, args.include_malformed):
            skipped += 1
            continue
        res = await db.credit_balances.delete_many({"user_id": uid})
        deleted_balances += res.deleted_count

    for doc in ver_orphans:
        uid = doc.get("user_id")
        if not await confirm_orphan(db, uid, args.include_malformed):
            skipped += 1
            continue
        res = await db.email_verifications.delete_many({"user_id": uid})
        deleted_tokens += res.deleted_count

    # De-identify, never delete: purchase_token is the replay guard.
    for doc in pur_orphans:
        uid = doc.get("user_id")
        if not await confirm_orphan(db, uid, args.include_malformed):
            skipped += 1
            continue
        res = await db.credit_purchases.update_many(
            {"user_id": uid},
            {"$set": {"user_id": None, "deleted_user": True}},
        )
        deidentified += res.modified_count

    log("Done:")
    log(f"  credit_balances      deleted        : {deleted_balances}"
        f"  ({stranded_credits} credits forfeited)")
    log(f"  credit_purchases     de-identified  : {deidentified}"
        "  (purchase_token kept -- replay guard)")
    log(f"  email_verifications  deleted        : {deleted_tokens}")
    if skipped:
        log(f"  skipped (owner exists now)        : {skipped}")
    log()
    log("Re-running this script now reports zero.")

    client.close()
    return 0


def main() -> int:
    p = argparse.ArgumentParser(
        description="Clean up billing rows stranded by account deletions that predate "
                    "the fix to _delete_user_account.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Dry run by default. Pass --apply to write.",
    )
    p.add_argument("--apply", action="store_true",
                   help="perform the cleanup (default is a dry run)")
    p.add_argument("--include-malformed", action="store_true",
                   help="also act on rows whose user_id is not a valid ObjectId")
    p.add_argument("--mongo-url", help="override MONGO_URL")
    p.add_argument("--db-name", help="override DB_NAME")
    args = p.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
