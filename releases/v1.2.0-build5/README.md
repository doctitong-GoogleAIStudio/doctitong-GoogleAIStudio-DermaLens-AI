# DermaLens AI v1.2.0 — build 5

| File | Purpose |
|------|---------|
| `DermaLens AI v1.2.0-build5.aab` | **Play Console upload.** Internal testing first. |
| `DermaLens AI v1.2.0-build5.apk` | Sideload onto a phone for testing. Not for Play. |

Both files are stored with Git LFS. They were built by EAS Build from commit `ac52ea6` and are
the artifacts of EAS builds `13c6052d` (AAB) and `15daafd1` (APK).

## Identity

- Package `com.aivicventures.dermalensai.app`, versionName `1.2.0`, versionCode `5`.
- minSdk 24, targetSdk 36.
- The JavaScript bundle in the APK and the AAB is byte-identical
  (`index.android.bundle` sha256 `cf56a2fb5fd8720a…`), so what is verified on the APK holds for
  the AAB.

## Signing — read this before the first upload

Signed with the keystore EAS generated and stores for this project ("Build Credentials
9WJtzjOVVX"), **not** with the older `ai-dermatologist-release.keystore` described in
`docs/SIGNING.md` and used for the v1.1.x bundles in this folder.

    Certificate SHA-256  41:1A:0F:BE:E9:EA:52:B5:7F:71:A4:39:5D:FD:0B:5C:
                         BA:E3:BB:FB:DB:97:42:93:1B:3A:D0:4C:BF:3E:DE:71

Nothing had ever been uploaded for this package, so whichever key signs the first upload becomes
its permanent Play upload key. Uploading this AAB makes it this one. Before uploading, download the
keystore and its passwords with `eas credentials` (Android → production → Download) and keep them
somewhere other than the server: losing them means no further updates can be published under this
package.

The certificate's subject is empty. That is normal for an EAS-generated key and is not shown to
users.

## What is in this build

Over the 1.1.x line: self-hosted backend at `https://api.aivicventures.com`, consumable credit
packs (`credits_10` / `credits_30` / `credits_100`) in place of subscriptions, email validation and
verification, and the faster sign-in.

Fixed since build 4, both found in device testing:

- One tap on Analyze could start two analyses and be charged twice.
- Two results saved close together could overwrite each other, deleting a paid scan from the
  phone's history.

Also new: About → Version shows `1.2.0 (build 5)`, read from the installed app.

**Do not upload builds 3 or 4.** They contain both bugs above.

## Checks run on these exact files

| Check | Result |
|---|---|
| Package and version | as above, in both |
| Signed | yes; same certificate in both |
| `RECORD_AUDIO` (microphone) | absent from both |
| Backend URL in the bundle | `https://api.aivicventures.com` |
| References to `emergentagent` | 0 |
| Gemini API key in the bundle | none |
| Old `premium_monthly` subscription | gone |
| Credit packs, email verification, build label | present |

## Checksums

    732948fe374f9e34526538de5cc1fdb779879fb5ab7f4ac82749362ba5daf2e6  DermaLens AI v1.2.0-build5.aab
    00fc5946e0d293c0141e502f7df416ad7a4548488cd7664711082b97769612a6  DermaLens AI v1.2.0-build5.apk

## Known: storage permissions

Both declare `READ_EXTERNAL_STORAGE` and `WRITE_EXTERNAL_STORAGE`, added by Expo's file and image
picker libraries rather than by the app. Android 13+ ignores them. Play Console may ask for a
justification on upload; if it does, they can be stripped through `blockedPermissions` in
`frontend/app.json`, the way `RECORD_AUDIO` is.
