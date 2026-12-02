# APK Artifact Manifest

This directory is the public download mount for static APK files.

Large APK binaries are not committed to Git. They are deployed as server-side
artifacts under `/opt/ekklesia/app/docs/download/` and verified by SHA-256.

## ekprosopos

Status: **published** as a GitHub release (Gio approval 2026-10-31).

| Field | Value |
|---|---|
| Version | 1.1.1 |
| versionCode | 3 |
| Package | ekklesia.representative |
| Release tag | `ekprosopos-v1.1.1` → commit `616ea5a4` |
| APK SHA-256 | `e9959c6951fd10bee731b176876386877a8206bcc5e910584cfbe424bec38432` |
| Signing certificate SHA-256 | `d94c24d182737445a62bd9637397cfe95407b62f34d07eb57ef11b30e10e5dec` (same release key as the ekklesia Direct APK) |
| Canonical APK URL | `https://github.com/NeaBouli/pnyx/releases/download/ekprosopos-v1.1.1/ekprosopos-v1.1.1-vC3.apk` |
| Checksum file | `ekprosopos-v1.1.1-vC3.apk.sha256` on the same release |
| Server alias | `https://ekklesia.gr/download/ekprosopos-latest.apk` redirects (307) to the canonical APK (web `next.config.mjs`) |
| WebView target | `https://ekklesia.gr/representative/index.html` |

Build: `REP_SIGNING_PROPERTIES=<keystore properties> bash scripts/build-representative.sh`
from the release tag. The script fails if the APK certificate digest differs
from the value above.

The earlier unpublished 1.1.0 / versionCode 2 candidate
(`4b9d49d888465cac2f1de94f50e46efc8dbfea49cb805fd715459bbbb28a761e`) was signed
with the Android debug key and was never released. A device that still has it
installed must uninstall it before installing 1.1.1, because Android rejects an
update signed with a different certificate.

Post-publication validation:

```bash
(
  set -euo pipefail
  expected='e9959c6951fd10bee731b176876386877a8206bcc5e910584cfbe424bec38432'
  actual="$(curl -fsSL https://ekklesia.gr/download/ekprosopos-latest.apk | sha256sum | awk '{print $1}')"
  test "$actual" = "$expected"
  printf 'APK SHA256 verified: %s\n' "$actual"
)
```

## ekklesia mobile

Status: **Direct release v1.0.40 / versionCode 69**. Google Play and F-Droid availability is tracked independently below.

| Field | Value |
|---|---|
| Version | 1.0.40 |
| versionCode | 69 |
| Package | ekklesia.gr |
| Direct APK SHA-256 | `be8534df9243e85ee75c4cf41b0784a82b99f5abd33675425153f62033174f65` |
| Canonical APK URL | `https://github.com/NeaBouli/pnyx/releases/download/v1.0.40/ekklesia-v1.0.40-vC69-DIRECT.apk` |
| Server alias | `https://ekklesia.gr/download/ekklesia-latest.apk` follows the Direct APK after the corresponding web rollout (web `next.config.mjs`) |
| Includes | Per-bill submission dates shown separately from source refresh time; Android packaging and WebSocket dependency maintenance. Existing configurable on-device vote confirmation is retained. |

The URL and checksum above identify the signed Direct APK attached to the
[v1.0.40 GitHub release](https://github.com/NeaBouli/pnyx/releases/tag/v1.0.40).
Historical v1.0.33 artifact/build/signature and Play Closed Testing evidence is
recorded in [the vC62 release receipt](../operations/ANDROID_V62_RELEASE_2026-10-06.md).
Google Play is publicly available; the v1.0.40 update is pending publication.
F-Droid currently offers v1.0.38 (codes 671–674) and builds and signs updates independently.

Android treats the Direct, Google Play and F-Droid builds as separate signing
channels. Installing one channel over another can therefore report a package
conflict even though the device is compatible. Users must keep updates inside
their installed channel. Changing channel requires uninstalling the installed
copy first and then verifying again because the private voting key is stored
only on that device installation.

Post-publication validation command for the canonical v1.0.40 Direct asset:

```bash
(
  set -euo pipefail
  expected='be8534df9243e85ee75c4cf41b0784a82b99f5abd33675425153f62033174f65'
  actual="$(curl -fsSL https://github.com/NeaBouli/pnyx/releases/download/v1.0.40/ekklesia-v1.0.40-vC69-DIRECT.apk | sha256sum | awk '{print $1}')"
  test "$actual" = "$expected"
  printf 'APK SHA256 verified: %s\n' "$actual"
)
```
