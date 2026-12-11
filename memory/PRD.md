# DermaLens AI (formerly AI Dermatologist) — Product Requirements (PRD)

## Original Problem Statement
Clone the "AI Dermatologist" web app (github.com/doctitong-GoogleAIStudio/...-ai-dermatologist)
as a native mobile app. Users photograph/upload skin lesions and get a preliminary AI analysis.
Added requirements: email/password signup+login (full name, email, password); a fully-functional
7-day free trial with a live countdown (to the minute); after expiry a device-locked "Activate this
Device" screen using a hardware-coded Device ID; email the Device ID to a hidden admin
(docvincent2022@yahoo.com); a complete offline activation generator as a downloadable HTML file;
GCash QR for payment (owner to upload).

## Architecture
- Frontend: Expo (React Native) + expo-router. Sage-green clinical theme, light + dark.
- Backend: FastAPI + MongoDB (motor). JWT auth (passlib/bcrypt + pyjwt).
- AI: Gemini 3.1 Pro (gemini-3.1-pro-preview) called server-side with your own GEMINI_API_KEY.
- Email: SMTP or Resend, configured in backend/.env (activation requests to hidden admin).
- Hosting: self-hosted — see docs/SELF-HOSTING.md.
- History: on-device only (@/src/utils/storage), images persisted to app documents dir.
- Offline activation: HMAC-SHA256(ACTIVATION_SECRET, DeviceID) — identical in app (js-sha256),
  backend (python hmac), and the downloadable HTML generator (GET /api/activation-tool).

## User Personas
- Patient / general user: quick preliminary check on a skin lesion, keeps a personal history.
- App owner/admin (Dr. Cavalida): receives Device IDs, collects GCash payment, issues activation keys.

## Core Requirements (static)
1. Email/password accounts (full name, email, password).
2. 7-day trial with per-second/minute live countdown; starts at first app open (device-scoped).
3. Device-locked activation after trial; activatable anytime; offline key validation.
4. Photo capture (camera) + gallery upload; AI structured analysis.
5. On-device analysis history; view past results.
6. Shareable/downloadable PDF report.
7. About screen with disclaimer + Device ID; clinical light/dark UI.

## Implemented (2026-06-06)
- Auth: /api/auth/signup, /login, /me (JWT). Duplicate/validation handling. [DONE]
- AI analysis: /api/analyze (Gemini 3.1 Pro vision, strict JSON). [DONE]
- Trial + live countdown banner (D/H/M/S) on Home. [DONE]
- Device ID (hardware-derived via expo-application, hashed + formatted). [DONE]
- Activation screen: Device ID copy, GCash QR, "Send Device ID" (emails hidden admin),
  activation-key entry, offline local validation, "Device Activated" state. [DONE]
- Offline activation generator HTML: GET /api/activation-tool (embeds js-sha256 + secret). [DONE]
- Capture screen: expo-camera viewfinder + frame overlay + gallery upload + permission flow. [DONE]
- Result screen: image quality, most-likely diagnosis + urgency, differentials, next steps,
  disclaimer; Share/Download PDF (expo-print + expo-sharing). [DONE]
- History (on-device) list + empty state; About screen. [DONE]
- Verified: 15/15 backend tests + all frontend flows incl. full activation loop. [DONE]

## Backlog (prioritized)
- P1: Owner uploads real GCash QR image (currently a placeholder QR); wire a config value/asset.
- P1: Delete / clear individual history items from the UI (hooks exist: useDeleteHistory/useClearHistory).
- P2: Rate limiting on auth endpoints; account email verification.
- P2: Manual light/dark theme toggle (currently follows system).
- P2: Multi-image comparison view in results.

## Standalone offline rewrite (current state, 2026-06)
- App is 100% offline/standalone: no backend calls. `/app/backend` is obsolete/unused.
- Local accounts only: PBKDF2-HMAC-SHA256 in expo-secure-store (fallback AsyncStorage), `src/localAuth.ts`.
- Gemini 3.1 Pro called directly from the client (`src/gemini.ts`, EXPO_PUBLIC_GEMINI_API_KEY).
- Trial + activation removed entirely. Version 1.0.9, credit "aivicventures".
- Two modes: Quick Analysis (1 photo) and Enhanced Analysis (multi-view + clinical history).
- Stay Signed In: session persists in AsyncStorage; sign-out requires confirmation (native Alert,
  window.confirm on web). [DONE 2026-06]
- Android build health pass: expo ~57.0.21, expo-router ~57.0.20, added @expo/log-box;
  removed unused deps (react-native-qrcode-svg, react-native-dotenv, js-sha256, date-fns, dayjs,
  expo-clipboard, expo-blur, expo-mail-composer + its app.json plugin). expo-doctor 20/20.
  Android JS bundle exports successfully. [DONE 2026-06]

- Google Play Billing subscriptions (direct, `expo-iap` 5.6.0 — RevenueCat explicitly refused by
  user): 1 free analysis per device, then paywall with Monthly + Yearly plans
  (superseded 2026-11: consumable credit packs `credits_10`/`credits_30`/`credits_100`, no subscription). Play is the source of truth; purchases are
  acknowledged client-side; gating is disabled on web/iOS where Play cannot run.
  Details + remaining Play Console steps: `/app/memory/google_play_billing.md`. [DONE 2026-06]

- SECURITY (2026-06): Gemini moved behind the backend. The key used to ship in the mobile
  bundle (`EXPO_PUBLIC_GEMINI_API_KEY` + direct `generativelanguage.googleapis.com` calls).
  Now: `POST /api/analyze` calls Gemini with httpx using `GEMINI_API_KEY`/`GEMINI_MODEL` from
  `backend/.env`; auth = JWT Bearer (or `X-Activation-Key` against `activated_devices`);
  1–4 images, ≤8 MB each, mimes jpeg/png/webp/heic/heif; Google's raw errors never forwarded;
  every call logged to `analysis_logs`. Frontend `src/gemini.ts` deleted → `src/analysis.ts`
  posts to the backend; local accounts are mirrored to `/api/auth/*` (see `src/api.ts`
  `syncServerSession`) so the app holds a JWT while keeping offline sign-in.
  Play review items: `blockedPermissions` RECORD_AUDIO + SYSTEM_ALERT_WINDOW,
  `recordAudioAndroid: false`, version 1.1.1 / versionCode 121. Verified: backend 14/14 pytest
  + frontend E2E, android bundle contains no "AIza" and no "generativelanguage". [DONE]

- LOGIN FIX + REBRAND (2026-06, v1.1.2 / versionCode 122, name "DermaLens AI"):
  `signIn` now always calls `POST /api/auth/login` first (so server-only accounts and accounts
  from another phone work), migrates legacy local-only accounts via `/api/auth/signup`, uses
  `GET /api/auth/email-exists` to distinguish "wrong password on a known email" from "unknown
  account", and only falls back to local-only login on a real network failure (`OfflineError`,
  5xx counts as offline) — which sets `needsReconnect` → yellow Home banner → `ReconnectSheet`
  (also opened from the capture screen instead of erroring). History uses one global key so a
  migrated account keeps its scans. About reads the version from `Constants.expoConfig`.
  New DermaLens AI artwork in icon/adaptive-icon/splash/app-logo/favicon.
  Verified: iteration 20 — 7/7 frontend cases pass, bundle still free of "AIza"/"generativelanguage". [DONE]

- v1.1.2 features (2026-06): RATE LIMIT on `/api/analyze` — max `ANALYSES_PER_HOUR` (default 10)
  successful analyses per hour per user/device, counted from `analysis_logs`, 429 with a plain
  message; startup creates the supporting indexes. SUBSCRIPTION STATUS in About ("Your plan" with
  Premium/Monthly-Yearly + auto-renew state from `activeSubscriptions`, "Manage subscription" opens
  the Play page via `expo-application` id; Android only). BACKUP & RESTORE (`app/backup.tsx`,
  `src/backup/*`): full export of every scan + photos into ONE file, sealed with the user's password
  (PBKDF2-SHA256 60k → XChaCha20-Poly1305, `@noble/ciphers`); restore merges by scan id (same id
  replaced, new id added). Platform file plumbing split: `src/backup/file.ts` (native: expo-file-system
  legacy + expo-sharing + expo-document-picker) vs `file.web.ts` (Blob download + fetch/FileReader).
  Password reset was explicitly declined by the user. Verified: iteration 21 — backend 5/5 + full web
  export→restore round trip, wrong-password and non-backup-file errors. [DONE]

- ACCOUNT & SUBSCRIPTION (2026-09-16, v1.1.3 / versionCode 123, publisher "aivicventures"):
  About → Your account → **Account & Subscription** (`app/account.tsx`): Play subscription status
  (active / trial / cancelled-until-period-end / grace period / on hold / paused / pending / expired /
  restored — Billing Library first, optional server check `POST /api/billing/subscription` via Google
  Play Developer API `subscriptionsv2.get` when `PLAY_SERVICE_ACCOUNT_JSON` is set), "Manage Google Play
  Subscription" + "Manage / Cancel Subscription on Google Play" deep links, and **Delete My Account and
  Data** (password re-auth → active-subscription warning → confirmation → `POST /api/account/delete` →
  local wipe of history/photos/token/account → sign-out). Public pages served by the backend:
  `GET /api/account-deletion` (Play Console account-deletion URL; email+password or "can't sign in"
  request → admin email) and `GET /api/privacy-policy` (from `backend/static/privacy-policy.md`).
  Server deletion hard-deletes `users`/`activation_requests`/`subscriptions`, de-identifies
  `analysis_logs`/`activated_devices`, keeps `account_deletions {sha256(email), date}` (TTL 730 d).
  Branding sweep: remaining user-facing "AI Dermatologist"/"AiDerma" strings → DermaLens AI (PDF file
  names, API root, activation tool title). Package id / keystore unchanged. Docs:
  `docs/ACCOUNT-DELETION-AND-SUBSCRIPTIONS.md`. Backend tests: `tests/test_iteration22_account_deletion.py`.

- FREE ANALYSIS IS ACCOUNT-BOUND (2026-09-16): the 1-free-analysis counter used to live only in
  AsyncStorage, so uninstall/reinstall reset it. Now `GET /api/billing/usage` counts status-200
  `analysis_logs` per user; `SubscriptionProvider` syncs on sign-in / reconnect / foreground / after
  each analysis and keeps `max(deviceCount, accountCount)` (device floor still blocks multi-account
  abuse on one phone). Backend `FREE_ANALYSES` env (default 1) must match `products.ts`.

- DEVICE ACTIVATION REMOVED FROM THE API (2026-12-11): the client dropped the trial/activation
  flow back in 2026-06 (see "Standalone offline rewrite" above), but the backend kept the whole
  scheme — `ACTIVATION_SECRET`, `POST /api/device/{activate,request-activation}`,
  `GET /api/device/status`, and `GET /api/activation-tool`, which served the admin key generator
  with the HMAC secret embedded in the page. `/api/analyze` also accepted an `X-Activation-Key`
  header as an alternative to a bearer token, i.e. a route in with no account at all; production
  had no secret configured, so that path answered 503 rather than being usable. All of it is gone,
  along with `backend/static/sha256.min.js`. `activated_devices` and `activation_requests` keep
  their rows (still personal data, still cleaned by account deletion) and `analysis_logs` keeps the
  `activation_device_id` column, now always None, so old and new rows share one shape.
  `tests/test_iteration9_device_activation.py` was deleted; that the routes stay 404 and the header
  no longer authenticates is asserted in `tests/test_iteration18_analyze_security.py`.

## Next Tasks
1. Replace placeholder GCash QR with the owner's uploaded QR.
2. Add history item delete + pull-to-refresh.
3. Optional: paywall polish (success confetti, receipt reference in email).
