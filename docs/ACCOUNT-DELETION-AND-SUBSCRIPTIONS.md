# DermaLens AI — Account & credit management (v1.2.0)

Developer / publisher: **aivicventures**. Package: `com.aivicventures.dermalensai.app`.

## In the app

`About` tab → **Your account → Account & Subscription** (`frontend/app/account.tsx`):

| Section | What it does |
|---|---|
| Manage Subscription | Shows the credit balance and any free analyses left. **Buy credits** opens the in-app purchase flow; **Refresh** re-queries Play and re-claims a purchase that was paid for but never credited. |
| Delete Account | Warning → password (re-authentication) → acknowledgement checkbox → if credits remain, a blocking *You still have credits / Delete anyway* warning → final confirmation dialog with the exact wording from the requirements → deletion. |

### Credits — where the balance comes from

Credit packs are **consumable one-off purchases**, so there is no renewal, free trial,
grace period or account hold to track. The server is the source of truth for the balance:

| Thing | Source |
|---|---|
| Purchase made on the device | Play Billing Library (`expo-iap`), `frontend/src/billing/store.android.ts` |
| Credits granted | `POST /api/billing/credits/purchase` verifies the token against the Google Play Developer API, then `grant_credits()` credits it. Idempotent: `credit_purchases.purchase_token` is unique and the `credited_at` claim is atomic, so a replayed token cannot be credited twice. |
| Balance and free analyses left | `GET /api/billing/credits` and `GET /api/billing/usage` (account-bound, so it survives reinstalling the app) |

A failed analysis returns the credit to the balance, and credits never expire.

### Deletion flow (`frontend/src/auth.tsx` → `deleteAccount`)

1. `POST /api/account/delete` with the JWT + password (falls back to `POST /api/account-deletion` with email + password when the token is missing/stale). Nothing on the phone is touched if the server refuses.
2. Server (`backend/server.py` → `_delete_user_account`): deletes `users`, `activation_requests`, `email_verifications`, `credit_balances` and legacy `subscriptions`; de-identifies `analysis_logs` and `credit_purchases` (user_id → null, `deleted_user: true`) and `activated_devices` (name/email removed); writes `account_deletions {email_hash, deleted_at, source}` (TTL 730 days, `DELETION_RECORD_RETENTION_DAYS`). Photos and analysis results are never stored server-side. `credit_purchases` rows are kept de-identified on purpose — the unique `purchase_token` is what stops a deleted-then-recreated account from re-redeeming past purchases. Unused credits are forfeited, as the delete dialog warns.
3. Phone: history cleared, `documentDirectory/scans/` deleted, cached PDF reports deleted, JWT removed from secure storage, react-query cache cleared, local account record + session removed → user is signed out → confirmation dialog.
4. A legacy local-only account (404 from the server) still requires the correct password before the phone is wiped.

## Public pages (served by the backend)

| URL | Purpose |
|---|---|
| `https://<backend>/api/account-deletion` | **Google Play Console → App content → Data safety → Account deletion URL.** Email + password → immediate deletion (`POST /api/account-deletion`, throttled to 8 failed attempts / 15 min per address). "Can't sign in?" → `POST /api/account-deletion/request` (always 202, stored in `account_deletion_requests`, admin emailed) — process within 30 days. |
| `https://<backend>/api/privacy-policy` | **Privacy policy URL.** Rendered from `backend/static/privacy-policy.md` (single source — edit that file). |
| `docs/account-deletion.html` | Same page as a standalone file for static hosting; replace `https://YOUR-BACKEND-URL` first. |

## Backend environment variables (new, all optional)

```
SUPPORT_EMAIL=support@yourdomain          # printed on both public pages
PUBLIC_BASE_URL=https://api.yourdomain    # only for the deletion URL shown in the policy text
ANDROID_PACKAGE_NAME=com.aivicventures.dermalensai.app
PLAY_SERVICE_ACCOUNT_JSON=<inline JSON or path>   # required to verify credit purchases server-side
PLAY_TRIAL_OFFER_IDS=                      # legacy, unused: credit packs have no trial offers
DELETION_RECORD_RETENTION_DAYS=730
```

`ADMIN_EMAIL` plus an email provider (`SMTP_*` or `RESEND_API_KEY` — see backend/.env.example)
also deliver deletion-request notifications. With email unconfigured the deletion still happens;
only the notification is skipped.

## Google Play Console — manual steps

1. **App content → Data safety → Account deletion**: set the URL above, tick "users can request account deletion", and update the data-collection answers (name, email, photos *transmitted but not stored*, purchase history).
2. **App content → Privacy policy**: set `https://<backend>/api/privacy-policy` (or wherever you host the same text). Store listing → set the same policy URL.
3. **Monetize → In-app products**: the app now sells consumable credit packs (`credits_10`/`credits_30`/`credits_100`), not subscriptions. Deactivate any old `premium_monthly` / `premium_yearly` subscription so nobody can still buy it. Credit packs are one-off purchases, so free trials, grace periods and account holds no longer apply.
4. For server-side verification: Google Cloud → create a service account → Play Console → Users and permissions → invite it with *View financial data* + *Manage orders and subscriptions* → paste its JSON key into `PLAY_SERVICE_ACCOUNT_JSON`.
5. Upload the v1.2.0 AAB. EAS owns `versionCode` (`appVersionSource: "remote"` in `frontend/eas.json`) and signs with the EAS-managed upload key — see `docs/SIGNING.md`. Nothing had ever been uploaded under `com.aivicventures.dermalensai.app`, so the first upload is what registers the upload key.
