# AI Dermatologist v1.1.8 — versionCode 126 (rename + new icon)

Emergent's v1.1.8 build (`DermaLens AI v1.1.8-vc124.aab` / `DermaLens AI v1.1.8.apk`, versionCode 124)
was rewritten so that

| What | Before | After |
|------|--------|-------|
| Launcher label (`app_name` string resource) | `DermaLens AI v1.1.8` | `AI Dermatologist v1.1.8 vc126` |
| `android:versionCode` (125 was already used by the v1.1.4 re-sign) | 124 | 126 |
| `assets/app.config` → `Constants.expoConfig.name` (shown on the About tab) | `DermaLens AI v1.1.8` | `AI Dermatologist` |
| Launcher icon (15 mipmap webp: `ic_launcher`, `_round`, `_foreground` × mdpi…xxxhdpi) | DermaLens artwork | `AI Dermatologist New Logo.png` (`gen_icons.py`) |
| Splash logo (5 × `drawable-*/splashscreen_logo.png`, 200dp on a transparent 288dp canvas) | DermaLens artwork | same |

`versionName` stays 1.1.8; every other zip entry is byte-identical to the Emergent build.

Outputs (kept next to the other builds in the parent folder, not committed):

- `AI Dermatologist v1.1.8 vc126.aab` — Play Console upload. JAR-signed (SHA-256withRSA) with
  `ai-dermatologist-release.keystore` (CN=AI Dermatologist, SHA-256 `23:F2:EB:7F…`), the Play upload key.
- `AI Dermatologist v1.1.8 vc126.apk` — sideload build, zipaligned with `-P 16` (16 KB pages) and
  apksigner v2 + v3 signed with the same key.

## How it was done (no JDK on the build machine)

- `patch_release.py` — rewrites the AAB (`AndroidManifest.xml` proto XML, `resources.pb` proto resource
  table with nested length prefixes re-encoded via `proto.py`, `app.config`) and the APK
  (`AndroidManifest.xml` binary XML, `resources.arsc` global UTF-8 string pool rebuilt, `app.config`).
- `jarsign.py` — JAR signing for the bundle in pure Python + OpenSSL (`MANIFEST.MF` / `.SF` produced
  byte-identically to JDK 17 jarsigner, verified against the original bundle; `.RSA` = CMS detached
  signature via `openssl cms -sign`). Only needed because no `jarsigner` was installed; with a JDK,
  `scripts/sign-release.ps1` does the same job.
- `gen_icons.py` — renders the 20 icon/splash images from `../../../AI Dermatologist New Logo.png`
  (adaptive foreground at 66/108 dp and round icon at 86 % so the wordmark clears circular masks).
- `sign_apk.py` — zipalign'd APK → apksigner (build-tools 36.1.0, runs on the JRE 8 that is installed).
- `verify_release.py` — re-checks label, versionCode, unchanged entries, digests and signatures of both files.

The scripts expect, in the working directory: `pw.txt` (keystore password, one line), `ks.p12`
(keystore converted with `keytool -importkeystore … -deststoretype PKCS12`), `signer-cert.pem` and
`signer-key.pem` (exported with `openssl pkcs12 -legacy`). None of those are stored in the repo.

## Privacy policy / About text

The Privacy Policy is a backend web page (`backend/pages.py`, `backend/static/privacy-policy.md`),
not part of the APK. It was renamed to "AI Dermatologist" in source and takes effect when the backend
is redeployed. The About tab reads the name from `app.config` (patched in these binaries; `app.json`
and the fallback in `app/(tabs)/about.tsx` updated for the next Emergent build).

The Expo source assets (`frontend/assets/images/icon.png`, `adaptive-icon.png`, `splash-image.png`,
`favicon.png`) were replaced with the same artwork so the next Emergent build ships it natively.
