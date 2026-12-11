# Self-hosting DermaLens AI

This app no longer depends on Emergent. Everything it needs — FastAPI, MongoDB,
Gemini, email, Google Play verification — runs on infrastructure you control.

- [What changed](#what-changed)
- [What you need before you start](#what-you-need-before-you-start)
- [DNS on aivicventures.com](#dns-on-aivicventurescom)
- [Option A — Docker Compose (recommended)](#option-a--docker-compose-recommended)
- [Option B — A plain VM with systemd](#option-b--a-plain-vm-with-systemd)
- [Option C — A managed platform](#option-c--a-managed-platform)
- [Hostinger](HOSTINGER.md) — VPS walkthrough (separate page)
- [Pointing the mobile app at your backend](#pointing-the-mobile-app-at-your-backend)
- [Migrating data off Emergent](#migrating-data-off-emergent)
- [Email](#email)
- [Backups](#backups)
- [Verifying the deployment](#verifying-the-deployment)
- [Environment variables](#environment-variables)

---

## What changed

| Emergent dependency | Replacement |
|---|---|
| `.emergent/` pod scaffolding (webhook cron daemon polling `ea.int.apis.emergentagent.com`) | Deleted. No cron jobs were defined — only the platform's own reconcile watcher. |
| `emergentintegrations==0.2.0` and a `litellm` wheel served from `customer-assets.emergentagent.com` | Removed from `requirements.txt`. Neither was ever imported — that URL only resolves inside Emergent's build network, so `pip install -r requirements.txt` used to fail anywhere else. |
| Email via `https://integrations.emergentagent.com` with `EMERGENT_EMAIL_KEY` | `backend/mailer.py` — SMTP (any provider) or the Resend API, or disabled entirely. |
| `*.preview.emergentagent.com` hardcoded as the test fallback URL | `http://localhost:8000`. |
| Emergent build pods | `backend/Dockerfile`, `frontend/Dockerfile`, `docker-compose.yml`, `deploy/`. |

**Gemini was never proxied through Emergent.** `server.py` calls
`generativelanguage.googleapis.com` directly with your own `GEMINI_API_KEY`, so
AI analysis needed no migration.

### The package name, which also changed

The Android package is now **`com.aivicventures.dermalensai.app`**, replacing
`com.emergent.aidermatologistapp.r2pygs`.

Google Play binds a package name permanently **on the first upload**, and
nothing had ever been uploaded for this app — no bundle on any track, on either
listing, so no upload key was registered. That made the old name changeable, and
it was the last place the word "emergent" survived.

If you are reading this having already published, the reverse applies: the
package is fixed, changing it creates a *different* app with no installs,
reviews or subscribers, and you should leave it alone.

`ANDROID_PACKAGE_NAME` in `backend/.env` must always match `android.package` in
`frontend/app.json`, or Google Play subscription verification looks up purchases
for the wrong app.

---

## What you need before you start

- A server with a public IP — 1 vCPU / 2 GB RAM handles this app comfortably.
- A domain with an A record for the API, e.g. `api.aivicventures.com`.
- A **Gemini API key** from <https://aistudio.google.com/apikey>.
- Docker + the Compose plugin (Option A), or Python 3.11 and MongoDB 6/7
  (Option B).

Optional: an SMTP account or Resend key for admin notifications, and a Google
Play service account if you sell subscriptions.

---

## DNS on aivicventures.com

The configs in this repo use **subdomains**, so whatever already serves
`aivicventures.com` — a marketing site, WordPress, Squarespace, anything — keeps
running untouched. Nothing here changes your apex record.

Add these at your DNS provider, pointing at the server that runs the backend:

| Type | Name | Value | Purpose |
|---|---|---|---|
| `A` | `api` | your server's IPv4 | The API. Required. |
| `AAAA` | `api` | your server's IPv6 | Only if the server has one. |
| `A` | `app` | your server's IPv4 | The web build. Only with `--profile web`. |

Result:

- `https://api.aivicventures.com` — the backend, the privacy policy and the
  account-deletion page
- `https://app.aivicventures.com` — the browser version of the app (optional)
- `https://aivicventures.com` — your existing site, unchanged

Wait for propagation before starting Caddy. It requests certificates on first
boot, and Let's Encrypt rate-limits repeated failures for an hour:

```bash
dig +short api.aivicventures.com     # must return your server's IP
```

If you only want the API and not the web build, leave `WEB_DOMAIN` empty in
`.env` and skip the `app` record.

### Your existing site is on shared hosting

Squarespace, Wix, WordPress.com and most shared hosts cannot run Docker or a
Python process. That is fine — the website and the backend do not need to live
on the same machine. Keep the site where it is, rent a small VPS for the API,
and point only the `api` subdomain at the VPS.

### Linking the app from your website

Two URLs are worth adding to aivicventures.com, since Google Play requires both
to be publicly reachable:

- Privacy policy — `https://api.aivicventures.com/api/privacy-policy`
- Delete your account — `https://api.aivicventures.com/api/account-deletion`

The backend serves both, so a plain link is enough. If you would rather the
deletion page sit on your own site, `docs/account-deletion.html` is a standalone
copy already pointed at `api.aivicventures.com` — drop it in as
`aivicventures.com/delete-account` and give Play that URL instead.

### Locking down CORS

Once the web build is live, restrict which browser origins may call the API
(`backend/.env`):

```bash
CORS_ALLOW_ORIGINS=https://app.aivicventures.com,https://aivicventures.com
```

The default is `*`. The mobile app sends no `Origin` header and is unaffected
either way — this only constrains browsers.

---

## Option A — Docker Compose (recommended)

Brings up MongoDB, the API, optionally the web build, and Caddy for automatic
Let's Encrypt certificates.

```bash
git clone https://github.com/doctitong-GoogleAIStudio/doctitong-GoogleAIStudio-DermaLens-AI.git
cd doctitong-GoogleAIStudio-DermaLens-AI

cp .env.example .env                    # stack settings (DB password, domains)
cp backend/.env.example backend/.env    # app settings (Gemini key, JWT secret)
```

Fill in the two files. At minimum:

```bash
# .env
MONGO_ROOT_PASSWORD=$(openssl rand -hex 24)
API_DOMAIN=api.aivicventures.com
TLS_EMAIL=admin@aivicventures.com

# backend/.env
JWT_SECRET=$(openssl rand -hex 32)
GEMINI_API_KEY=...
DB_NAME=dermalens
PUBLIC_BASE_URL=https://api.aivicventures.com
```

> `MONGO_ROOT_PASSWORD` is applied when the database volume is first created.
> Set it **before** the first `up` — changing it later has no effect on an
> existing volume.

Start it:

```bash
docker compose up -d --build                      # mongo + backend
docker compose --profile proxy up -d              # + HTTPS on your domain
docker compose --profile web --profile proxy up -d  # + the web version of the app
```

The backend is deliberately published on `127.0.0.1:8000` only — Caddy is what
faces the internet. If you run without the proxy profile, change that port
mapping in `docker-compose.yml` or nothing will reach it from outside.

Check it:

```bash
curl -s https://api.aivicventures.com/api/health | jq
docker compose logs -f backend
```

Upgrading later:

```bash
git pull
docker compose up -d --build
```

---

## Option B — A plain VM with systemd

For a host that already runs nginx and MongoDB.

```bash
sudo useradd --system --create-home --home-dir /opt/dermalens dermalens
sudo -u dermalens git clone <repo-url> /opt/dermalens
cd /opt/dermalens

sudo -u dermalens python3.11 -m venv .venv
sudo -u dermalens .venv/bin/pip install -r backend/requirements.txt

sudo -u dermalens cp backend/.env.example backend/.env
sudo -u dermalens $EDITOR backend/.env
sudo chmod 600 backend/.env
```

Install MongoDB from <https://www.mongodb.com/docs/manual/administration/install-on-linux/>,
then point `MONGO_URL` at it (`mongodb://localhost:27017`, or a
`mongodb+srv://` Atlas URI — `dnspython` is installed for that).

```bash
sudo cp deploy/dermalens-backend.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now dermalens-backend
sudo systemctl status dermalens-backend

sudo cp deploy/nginx-api.conf /etc/nginx/sites-available/dermalens
sudo ln -s /etc/nginx/sites-available/dermalens /etc/nginx/sites-enabled/
sudo certbot --nginx -d api.aivicventures.com
sudo nginx -t && sudo systemctl reload nginx
```

The unit file is hardened (`ProtectSystem=strict`, `NoNewPrivileges`) and
assumes the layout above; adjust the paths if you deploy elsewhere.

---

## Option C — A managed platform

The backend is an ordinary FastAPI app, so Fly.io, Render, Railway, Google Cloud
Run and friends all work. Two things to get right:

1. **Start command** — the container must bind the platform's port:
   ```
   uvicorn server:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'
   ```
   (`backend/Dockerfile` hardcodes 8000; override the command or the port.)
2. **Database** — these platforms have ephemeral disks. Use MongoDB Atlas and
   set `MONGO_URL` to the `mongodb+srv://` string. Allow-list the platform's
   egress IPs in Atlas.

Set `/api/health` as the health check path.

**Hostinger** is a common case with a catch: its shared/Premium/Business web
hosting is PHP + MySQL with no root access, so it cannot run this backend at
all. Its **VPS** plans can, and the Compose stack above works there unchanged.
Full walkthrough: [HOSTINGER.md](HOSTINGER.md).

---

## Pointing the mobile app at your backend

`EXPO_PUBLIC_BACKEND_URL` is **compiled into the bundle** — it is not read at
runtime. A new backend URL means a new build.

```bash
cd frontend
cp .env.example .env
# EXPO_PUBLIC_BACKEND_URL=https://api.aivicventures.com
```

Development:

```bash
yarn install
npx expo start
```

Web export (what `frontend/Dockerfile` does):

```bash
EXPO_PUBLIC_BACKEND_URL=https://api.aivicventures.com npx expo export --platform web --output-dir dist
```

Android release build with EAS — Emergent's build service is not involved:

```bash
npm install -g eas-cli
eas login
eas build:configure                      # creates eas.json on first run
eas build --platform android --profile production
```

`frontend/eas.json` already carries `EXPO_PUBLIC_BACKEND_URL` in each profile's
`env` block, so the cloud builder bakes the right backend into the bundle.

It also sets `cli.appVersionSource` to `remote`, which matters: with `local`,
EAS rewrites `android.versionCode` in `app.json` on every production build. If
you build from a scratch clone those increments are thrown away, the local file
and Play's real sequence drift apart, and a later build reuses a versionCode
Play has already seen — which Play rejects. `remote` keeps the counter on EAS
and leaves `app.json` alone.

Note that `eas.json` is schema-validated and rejects unknown keys, so it cannot
carry explanatory comments.

Signing keys are covered in [SIGNING.md](SIGNING.md) — releases must be signed
with **your** upload key, not the per-build key Emergent used. `versionCode`
must exceed the highest already on Play (currently **124**).

---

## Migrating data off Emergent

If accounts already exist on the Emergent-hosted database, move them before
switching the app over. Get the old connection string from that environment's
`backend/.env`.

```bash
# Dump from the old database
mongodump --uri="<OLD_MONGO_URL>" --db=<OLD_DB_NAME> --out=./dump

# Restore into the new one
mongorestore --uri="mongodb://dermalens:<password>@localhost:27017/?authSource=admin" \
             --nsFrom='<OLD_DB_NAME>.*' --nsTo='dermalens.*' ./dump
```

Into the compose stack:

```bash
docker compose cp ./dump mongo:/tmp/dump
docker compose exec mongo mongorestore \
  --username dermalens --password "<password>" --authenticationDatabase admin \
  --nsFrom='<OLD_DB_NAME>.*' --nsTo='dermalens.*' /tmp/dump
```

Collections carried over: `users`, `analysis_logs`, `credit_balances`,
`credit_purchases`, `email_verifications`, `account_deletions`. Two more,
`activated_devices` and `activation_requests`, may hold rows from the removed
device-activation feature; nothing reads them, but they are still personal data,
so carry them across rather than dropping them. Indexes are recreated on
startup, so a restore without them is fine.

One value must be copied across verbatim or you will break existing users:

- **`JWT_SECRET`** — a new one signs out every logged-in device.

Scan history, photos and notes live **on each device**, never on the server —
nothing to migrate, and nothing lost by switching hosts.

---

## Google Play purchase verification

Without this the backend cannot sell credits at all: Google Play is only
queryable with a purchase token, which only the app holds, so the server depends
on the app reporting it to `POST /api/billing/credits/purchase`. Until it is
configured that endpoint answers **503**, and `/api/analyze` is bounded only by
`ANALYSES_PER_HOUR` and `ANALYSES_PER_MONTH`, which apply to everyone equally.

**1. Create a service account.** In the Google Cloud project linked to your Play
Console, create a service account, then create a JSON key for it and download
that key.

**2. Grant it Play access.** Play Console → **Users and permissions** → invite
the service account's email → grant **View financial data, orders and
subscriptions** for your app. Permissions can take up to 24 hours to apply.

**3. Install the key.** Either paste the JSON inline, or put the file on the
server and point at it:

```bash
# backend/.env
PLAY_SERVICE_ACCOUNT_JSON=/home/dermalens/play-service-account.json
ANDROID_PACKAGE_NAME=com.aivicventures.dermalensai.app
```

`ANDROID_PACKAGE_NAME` must equal `android.package` in `frontend/app.json`, or
every lookup queries a different app and returns 404. Keep the key file readable
only by the service account user (`chmod 600`), and out of version control.

```bash
docker compose up -d --build backend
curl -s https://api.aivicventures.com/api/health
```

**4. Check it works** by buying a credit pack on a licence-test account and
watching the app call `/api/billing/credits/purchase`. A configured server
verifies the token and answers with the new balance; an unconfigured one answers
`503 Purchases are not configured on this server.` The call is idempotent, so a
retried token is verified once and never double-credited.

### Turning on the free-tier gate

`FREE_ANALYSES` is *reported* to the app but not enforced by the server, so a
modified client can ignore it. `ENFORCE_PAYWALL=true` enforces it — but only
turn it on once step 4 is confirmed, because an account whose purchases never
reached the server looks identical to a free user, so paying customers would be
locked out.

While it is `false`, the backend logs a line for every request enforcement would
have refused:

```
free-tier: would block user=... lifetime=12 free=1 (enforce=False play_configured=True)
```

Watch those for a week. If they only name accounts you expect to be unpaid, turn
it on. If paying subscribers appear, the app is not reporting purchases reliably
and enabling it would have cut them off.

Entitlement is read from what the app last reported: a record whose `expiryTime`
has passed counts as lapsed, an unparseable expiry keeps access rather than
revoking it over a formatting problem, and a database error never downgrades a
paying user.

---

## Email

Email carries account-deletion notices to the admin and the address-confirmation
link to each new user. Configure one provider in `backend/.env`.

**SMTP** — any mail provider, or your own server:

```bash
EMAIL_PROVIDER=smtp
EMAIL_FROM=noreply@aivicventures.com
ADMIN_EMAIL=admin@aivicventures.com
SMTP_HOST=smtp.your-provider.com
SMTP_PORT=587
SMTP_USER=...
SMTP_PASSWORD=...
SMTP_SECURITY=starttls        # or ssl for port 465
```

**Resend** — HTTPS API, no SMTP port needed (useful where outbound 587 is
blocked, which is common on cloud VMs):

```bash
EMAIL_PROVIDER=resend
EMAIL_FROM=noreply@aivicventures.com
ADMIN_EMAIL=admin@aivicventures.com
RESEND_API_KEY=re_...
```

**Leave it all blank to disable email.** The API keeps working, but no
confirmation links can be sent — so leave `REQUIRE_EMAIL_VERIFICATION` off too,
or new accounts will have no way to confirm themselves. Deletion requests are
still written to `account_deletion_requests`, where you can read them with
`mongosh`. `ADMIN_EMAIL` accepts a comma-separated list.

`/api/health` reports the active provider, so you can confirm config without
sending anything. It reports `enabled: false` when a username is set but the
password is not, because that configuration fails on AUTH for every send — so a
green `enabled: true` means the credentials are at least complete, not that they
are correct.

### The sender has to be a real mailbox

SMTP authenticates as a **mailbox**, not as a domain and not as your hosting
account. On shared hosting the control-panel login (often a Gmail address) is
not a mailbox and cannot be used here — a mailbox has to exist on the sending
domain, and `SMTP_USER` has to be its full address. If it does not exist, auth
fails with `535 5.7.8 Authentication failed`, which looks exactly like a wrong
password and sends you hunting for the wrong thing.

Check before you debug the password. Ask the domain's own inbound server whether
the address is deliverable — this sends no mail:

```bash
python3 - <<'PY'
import smtplib
s = smtplib.SMTP("mx1.example-host.com", 25, timeout=20)   # the domain's MX
s.ehlo("example.com"); s.mail("postmaster@example.com")
for a in ("noreply@example.com", "definitely-not-real-xyz9@example.com"):
    code, _ = s.rcpt(a)
    print(a, code, "EXISTS" if code in (250, 251) else "does not exist")
s.quit()
PY
```

Probe a deliberately fake address too: a catch-all server accepts everything, so
without that control the result means nothing. Most hosts also require
`EMAIL_FROM` to match the authenticated mailbox, so change both together.

### Deliverability is a separate problem

Authentication getting a message accepted by your provider is not the same as an
inbox accepting it. Before relying on confirmation links, check all three:

| Record | Where | Why |
|---|---|---|
| **SPF** | `TXT` at the domain apex | Authorises the host's outbound relays. Shared hosts usually give you an `include:` — use theirs rather than listing IPs. |
| **DKIM** | selector `CNAME`s or `TXT` | Signs the message. Enable it in the host's control panel; it publishes the keys. **Do not hand-write the record** — a wrong key is worse than none, because receivers see a hard failure instead of a neutral absence. |
| **DMARC** | `TXT` at `_dmarc.<domain>` | Tells receivers what to do on failure, and `rua=` gets you reports. |

A new domain with SPF alone and no DKIM lands in spam at Gmail routinely, and a
forwarded message breaks SPF with nothing left to authenticate against. Start
DMARC at `p=none` with a `rua=` address, read the reports, and only then
tighten — going to `p=quarantine` before DKIM signs will quarantine your own
confirmation emails:

```
_dmarc.example.com  TXT  "v=DMARC1; p=none; rua=mailto:you@example.com; fo=1"
```

Enable DKIM *before* sending the first real confirmation email. Otherwise the
first failure is ambiguous and you end up debugging authentication and
deliverability at the same time.

---

## Backups

The database holds accounts, credit balances and the Play purchase tokens that
stop a purchase being credited twice. Losing it means every user has to sign up
again and every unspent credit is gone.

```bash
#!/bin/sh
# /etc/cron.daily/dermalens-backup
set -eu
STAMP=$(date -u +%Y%m%d)
DEST=/var/backups/dermalens
mkdir -p "$DEST"
docker compose -f /opt/dermalens/docker-compose.yml exec -T mongo \
  mongodump --username dermalens --password "$MONGO_ROOT_PASSWORD" \
  --authenticationDatabase admin --archive --gzip > "$DEST/dermalens-$STAMP.gz"
find "$DEST" -name 'dermalens-*.gz' -mtime +30 -delete
```

Also keep `backend/.env` somewhere safe and offline — `JWT_SECRET` cannot be
regenerated without signing out every logged-in device.

Restore test (do this once, before you need it):

```bash
docker compose exec -T mongo mongorestore --username dermalens \
  --password "$MONGO_ROOT_PASSWORD" --authenticationDatabase admin \
  --archive --gzip --drop < /var/backups/dermalens/dermalens-20260101.gz
```

---

## Verifying the deployment

```bash
curl -s https://api.aivicventures.com/api/health | jq
```

```json
{
  "status": "ok",
  "checks": {
    "mongo": true,
    "gemini_key": true,
    "email": { "provider": "smtp", "enabled": true, "from": "noreply@aivicventures.com" }
  }
}
```

It returns **503** when MongoDB is unreachable, so container and load-balancer
health checks fail loudly instead of serving a broken API.

Then exercise the real paths:

```bash
BASE=https://api.aivicventures.com

curl -s -X POST $BASE/api/auth/signup \
  -H 'Content-Type: application/json' \
  -d '{"full_name":"Test User","email":"test@example.com","password":"secret123"}'

curl -s -X POST $BASE/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"test@example.com","password":"secret123"}'

curl -s $BASE/api/privacy-policy | head -20
```

The API integration suite runs against a live server:

```bash
pip install -r backend/requirements-dev.txt
EXPO_PUBLIC_BACKEND_URL=https://staging.example.com pytest backend/tests
```

**Never point that at production.** It creates a couple of dozen accounts, and
the account-deletion suite leaves `account_deletions` records that a TTL index
keeps for two years. It also needs direct MongoDB access for roughly half its
assertions, which a production compose file does not grant — `mongo` is only
`expose`d inside the Docker network, so `MONGO_URL` from your machine resolves
to your *own* database. The tests then drive one database while asserting
against another, so they do not simply fail, they report nonsense.

To run the suite against a real deployment, do it on the deployment host:

```bash
scripts/run-backend-suite.sh
```

That starts a throwaway container from the image already serving traffic, on
the stack's own Docker network, against a separate database (`<live db>_test`),
and drops that database afterwards. No `GEMINI_API_KEY` or mail provider is
passed, so the tests that would spend money or send mail skip themselves. Pass
`--keep` to inspect the test database afterwards, or `-- -k something` to narrow
the run.

---

## Environment variables

Full annotated list: [`backend/.env.example`](../backend/.env.example).

### Required

| Variable | Notes |
|---|---|
| `MONGO_URL` | Connection string. Compose overrides this with the `mongo` service. |
| `DB_NAME` | Database name, e.g. `dermalens`. |
| `JWT_SECRET` | `openssl rand -hex 32`. Changing it logs everyone out. |
| `GEMINI_API_KEY` | Server-side only — never reaches the app bundle. |

### Commonly set

| Variable | Default | Notes |
|---|---|---|
| `GEMINI_MODEL` | `gemini-3.1-pro-preview` | Vision model. |
| `PUBLIC_BASE_URL` | — | Public origin; printed in the privacy policy. |
| `SUPPORT_EMAIL` | — | Contact address on the public pages. |
| `ANALYSES_PER_HOUR` | `10` | Per-account rate limit. |
| `FREE_ANALYSES` | `1` | Must match `FREE_ANALYSES` in `frontend/src/billing/products.ts`. |
| `JWT_EXPIRE_MINUTES` | `43200` | 30 days. |
| `WEB_CONCURRENCY` | `2` | Uvicorn workers. |
| `CORS_ALLOW_ORIGINS` | `*` | Comma-separated browser origins allowed to call the API. |

### Email and Play

| Variable | Notes |
|---|---|
| `ADMIN_EMAIL` | Notification recipients, comma-separated. |
| `EMAIL_PROVIDER` | `smtp`, `resend`, or blank to auto-detect/disable. |
| `EMAIL_FROM` / `EMAIL_FROM_NAME` | Envelope sender. |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASSWORD` / `SMTP_SECURITY` | SMTP provider. |
| `RESEND_API_KEY` | Resend provider. |
| `ANDROID_PACKAGE_NAME` | Must equal `android.package` in `frontend/app.json` (`com.aivicventures.dermalensai.app`). |
| `PLAY_SERVICE_ACCOUNT_JSON` | Inline JSON or a file path. Blank skips verification. |
| `DELETION_RECORD_RETENTION_DAYS` | `730`. TTL on `sha256(email)` deletion records. |
