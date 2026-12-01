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

Status: **currently live** — v1.0.38 / versionCode 67, unchanged below.

| Field | Value |
|---|---|
| Version | 1.0.38 |
| versionCode | 67 |
| Package | ekklesia.gr |
| Direct APK SHA-256 | `33a1748afc19b421635e321681eeb7c678145dc293bab40917cee4b89c6a3db5` |
| Canonical APK URL | `https://github.com/NeaBouli/pnyx/releases/download/v1.0.38/ekklesia-v1.0.38-vC67-DIRECT.apk` |
| Server alias | `https://ekklesia.gr/download/ekklesia-latest.apk` follows the Direct APK after the corresponding web rollout (web `next.config.mjs`) |
| Includes | On-device confirmation is configurable in Settings for regular signed votes and corrections. Verified users can vote on a device without a secure screen lock. |

The URL and checksum above identify the signed Direct APK attached to the
[v1.0.38 GitHub release](https://github.com/NeaBouli/pnyx/releases/tag/v1.0.38).
Historical v1.0.33 artifact/build/signature and Play Closed Testing evidence is
recorded in [the vC62 release receipt](../operations/ANDROID_V62_RELEASE_2026-10-06.md).
Google Play v1.0.38/vC67 is publicly available. F-Droid builds independently and
may trail the Direct release.

### v1.0.39 / versionCode 68 — candidate, not yet published

Status: **candidate — prepared source only**. The AAB/APK are being built by a
separate worker; no v1.0.39 asset exists at GitHub, Google Play or F-Droid yet.
Do not treat the fields below as live until root verifies the real artifact and
replaces the SHA-256.

| Field | Value |
|---|---|
| Version | 1.0.39 |
| versionCode | 68 |
| Package | ekklesia.gr |
| Direct APK SHA-256 | `PENDING — build not yet available; do not fabricate or copy a prior checksum` |
| Canonical APK URL (target, not yet live) | `https://github.com/NeaBouli/pnyx/releases/download/v1.0.39/ekklesia-v1.0.39-vC68-DIRECT.apk` |
| Includes | Per-bill submission date now shown separately from the poll timestamp (ParliamentAttribution). |

Replacement gate: root fills in the real SHA-256 and flips the "currently live"
section above only after (1) the GitHub v1.0.39 release with the signed Direct
APK exists, (2) the checksum is verified against that asset, and (3) Google
Play / F-Droid availability is independently confirmed per channel. Until then
the v1.0.38 / vC67 entry above remains the one actually served to users.

Android treats the Direct, Google Play and F-Droid builds as separate signing
channels. Installing one channel over another can therefore report a package
conflict even though the device is compatible. Users must keep updates inside
their installed channel. Changing channel requires uninstalling the installed
copy first and then verifying again because the private voting key is stored
only on that device installation.

Post-publication validation command for the canonical v1.0.38 asset:

```bash
(
  set -euo pipefail
  expected='33a1748afc19b421635e321681eeb7c678145dc293bab40917cee4b89c6a3db5'
  actual="$(curl -fsSL https://github.com/NeaBouli/pnyx/releases/download/v1.0.38/ekklesia-v1.0.38-vC67-DIRECT.apk | sha256sum | awk '{print $1}')"
  test "$actual" = "$expected"
  printf 'APK SHA256 verified: %s\n' "$actual"
)
```
