# Ekklesia.gr - Project Status

Current distribution status is recorded in [Current release](#current-release--2026-11-30). Older checkpoints below are historical.

## Historical source and review checkpoint — 2026-09-28

- Update 2026-10-02: #397 (EKA-22) is merged into `main` as `2f69954a`; no
  deployment or live change is implied. (The 2026-09-28 checkpoint below
  referred to the then-proven `main` `4cc11930`.)
- EKA-63 is preserved as Draft PR #405 at exact head
  `3c6483fa701c70cb8c07a4159eeb345c6e24869a`. Its CI/Security gates are green;
  the Greek wording still requires Gio/native-content review.
- EKA-24 is preserved as stacked Draft PR #406 on branch
  `agent/codex/T-510-397-integration`. #397 merged first as required; #406 is
  now based on `main` (merge `962224a1`), with the fresh post-base diff proof
  done and a Codex crypto/anonymity review ok.
- CodeRabbit allowance has not reset. Completed Drafts stay parked: no retry,
  bypass, parallel review request or consumption of the serial review slot.

Authoritative full checkpoint:
[Ekklesia master project status - 2026-09-19](reports/EKKLESIA_MASTER_PROJECT_STATUS_2026-09-19.md).

Repository and delivery gates reviewed: 2026-09-20 for the EKA audit/design
intake and subsequent EKA-02/EKA-32/EKA-04/EKA-03/EKA-05/EKA-06/EKA-09/EKA-16 integration deltas. The
deployed-release facts below remain based on the prior verified release
receipts. EKA-02 received a separately authorized bounded Web rollout; EKA-32,
EKA-04, EKA-03, EKA-05, EKA-06, EKA-09 and EKA-16 have not been deployed.
Android v1.0.32/vC61 is merged and published on GitHub. Its Direct APK and Play
AAB are checksum-verified and retain the established signing certificate. The
release adds category-aware app-icon notification counts and resets the count
when the app opens. Android launchers that do not support numeric badges may
show only their native notification dot. Google Play accepted vC61 for Closed
Testing Alpha; the track is active with 8 of the required 12 opted-in testers.
The bounded API/Web/latest-alias rollout is complete and live. F-Droid now
publishes v1.0.32 through reproducible ABI builds 611-614, with 614 as the
suggested version code.

The Xiaomi/HLR follow-up merged in PR #291. Android Picker colors are explicit,
the locally written `069...` Greek mobile form is accepted, and fallback HLR
verification remains fail-closed: only `CONNECTED` passes. Voting, identity,
eligibility, ZK, database and production policy are unchanged.

## 2026-09-19 audit and redesign intake

- PR #317 merged the independent 64-finding EKA audit series as documentation.
  Issue #318 remains open; EKA-02 and EKA-17 are closed and 62 findings remain
  evidence-gated.
- PR #319 merged as `a375d2d`; its bounded Representative Web rollout and live
  hostile-payload acceptance completed, so EKA-02 is closed in issue #318.
- PR #320 merged normally as `942e063` after its two valid CodeRabbit findings
  were fixed in `3e763ed`. Local API tests passed with 1,019 tests plus the
  focused Redis path, and post-merge CI/Security are green. EKA-32 remains
  evidence-gated until a separately authorized API rollout and live acceptance.
- PR #325 merged normally as `760845a` with dedicated newsletter DOI limits and
  HMAC-only rate-limit/log references. Focused, real-Redis and full API tests,
  independent reviews and post-merge CI/Security are green. EKA-04 remains
  evidence-gated until a separately authorized API rollout and live acceptance.
- PR #326 merged normally as `5f850e2` with ACTIVE-identity Ed25519 proofs for
  bill flags and signed POST vote-status reads. The released unsigned GET stays
  behind the reversible `VOTE_STATUS_REQUIRE_SIGNED` compatibility gate until a
  compatible Android release is adopted. Local verification (`1128 passed`,
  `4 skipped`, `25 xfailed`, `4 subtests passed`), all PR gates and post-merge
  CI/Security are green. EKA-03 remains evidence-gated until the separate API,
  Android adoption, cutoff and live-acceptance sequence completes.
- PR #327 merged normally as `9f52c95` with strict signed push registration,
  random per-install UUIDv4 device identifiers, stable HMAC Redis keys,
  identity/IP rate limits, 90-day refresh and legacy-token send deduplication.
  Focused tests (`48 passed`), the full API suite (`1174 passed`, `4 skipped`,
  `25 xfailed`, `4 subtests passed`), Mobile (`336 passed`), security
  regressions, TypeScript, dependency and secret checks all passed. PR and
  post-merge CI/Security are green. EKA-05 remains evidence-gated until a
  separately authorized API rollout, compatible Mobile release/adoption and
  live acceptance complete.
- PR #328 merged normally as `0ce4b31` with local format rejection, atomic
  Redis-backed HLR limits and a coarse public status contract. Exact credit and
  provider data moved behind the existing authenticated admin path. The two
  valid review findings were fixed in `8c8f8e2`; focused tests (`67 passed`),
  dashboard typecheck/build, all PR gates and post-merge main CI/Security are
  green. EKA-06 remains evidence-gated until a separately authorized bounded
  API/dashboard rollout and live acceptance complete.
- PR #329 merged normally as `1a49d47` with a dedicated fail-closed bearer
  credential on the Brevo event webhook. Authentication runs before body
  parsing or Redis access; rejected requests have zero state changes and
  internal processing details are not returned. Focused tests (`19 passed`),
  the newsletter/webhook sweep (`126 passed, 5 skipped`), all PR gates and
  post-merge main CI/Security are green. EKA-09 remains evidence-gated until
  matching out-of-band API/Brevo configuration, bounded API rollout and live
  acceptance complete.
- PR #330 merged normally as `641721d` and removes contact name/organisation,
  subscriber email and provider-response bodies from application logs while
  retaining only established HMAC-derived references and provider status codes.
  Sentinel-PII regressions (`7 passed`), the focused privacy/newsletter sweep
  (`115 passed, 5 skipped`) and all PR plus post-merge main CI/Security checks
  passed. EKA-16 remains evidence-gated until a separately authorized API
  rollout and live log acceptance complete.
- PR #331 merged normally as `c18b75f` and defines complete, isolated HLR
  credential pairs: canonical `HLRLOOKUP_*` for the primary provider,
  deprecated complete `HLR_FALLBACK_*` compatibility aliases for that same
  provider, and unchanged `HLRLOOKUPS_*` names for the actual fallback.
  Incomplete pairs fail closed and credential values never enter logs. HLR
  (`36 passed`), Crypto (`48 passed`), affected API (`88 passed, 1 xfailed`),
  PR and post-merge CI/Security checks are green. Its bounded API-only overlay,
  atomic production environment migration and live acceptance completed on
  2026-09-20. Canonical and legacy primary pairs resolve identically, the real
  fallback pair and HLR usage are unchanged, the API has zero restarts and no
  non-target container changed. EKA-17 is closed.
- GitHub Actions itself is currently operational: the sampled latest 30 runs
  completed successfully with no active or failed run.
- The supplied redesign handoff is archived under `design/handoffs/` as
  reference-only material. It is outside the public web root and has not been
  wired into the site.
- The complete task ownership, order, content freeze and redesign gates are in
  `docs/planning/EKA_REMEDIATION_AND_REDESIGN_PLAN_2026-09-19.md`.
- The complete current state, open-work inventory and ordered completion
  program are frozen in
  `docs/reports/EKKLESIA_MASTER_PROJECT_STATUS_2026-09-19.md`.

The original catalog intake changed no application or runtime state. The nine
subsequent bounded security tasks above did not implement the redesign or a
public audit page. No EKA-32, EKA-04, EKA-03 or EKA-05 production change
occurred, and EKA-06/EKA-09/EKA-16 were likewise not deployed. EKA-17 alone
completed its separately authorized bounded production gate on 2026-09-20.

## Verified component rollout

- Web: `c935018` (PR #259/#263) was deployed on 2026-08-30 at 09:49 UTC and
  was later superseded by the versioned Android/Web rollouts below.
- API: prior production source `25d6c14` plus only the five PR #262 mail files
  was deployed on 2026-08-30 at 09:51 UTC and was later superseded by the
  bounded API overlays below. Evaluation/representative policy, agent changes and
  dependency bumps from later main commits were deliberately excluded.
- 69 Web tests, eight mocked mail tests, exact-source CI/Security and 16 HTTP
  checks before and after each switch passed. Browser checks covered SSO entry,
  retry, bills/results and detail navigation, not a new real-identity login.
- Other 37 containers and protected configuration were unchanged. Rollback
  tag `rollback-pre-web-mail-20260830-c935018` and prior images are retained.
- Details: [release receipt](operations/WEB_MAIL_RELEASE_2026-08-30.md).
  Repository HEAD alone is not the deployed API version.
- Android/API v59: merged source `db37fe7` (PR #266), direct APK release and
  bounded `/app/routers/app_version.py` production overlay. API health and both
  version endpoints pass; protected configuration and all other containers
  were unchanged. Details: [v59 release receipt](operations/ANDROID_V59_RELEASE_2026-09-01.md).
- Android/API/Web v60: merged source `8cfccc5` (PR #281), public GitHub release
  `v1.0.31`, Google Play Closed Testing submission and bounded v60 API/Web
  rollout. At completion both public version contracts reported `1.0.31` / `60`; public Web,
  SSO, FAQ, roadmap and download checks pass. The live APK digest matches the
  release asset, both containers have restart count zero, and protected
  configuration plus all other containers were unchanged. Details:
  [v60 release receipt](operations/ANDROID_V60_RELEASE_2026-09-02.md).
- Android/API/Web v61: the icon-badge release merged through PR #292, the
  checksum-verified GitHub release is public, and vC61 was submitted to Google
  Play Closed Testing Alpha. PR #294 then merged the reviewed publication
  status. The bounded production rollout uses
  `ekklesia-api:app-v61-20260906T090233Z` and
  `ekklesia-web:app-v61-20260906T090233Z`; the public API reports `1.0.32` / `61`
  and the website alias serves the verified APK digest. Both containers have
  restart count zero. Protected configuration and all 41 non-target containers
  were unchanged. Rollback tag `rollback-pre-app-v61-20260906T090233Z` is
  retained. Details:
  [v61 release receipt](operations/ANDROID_V61_RELEASE_2026-09-05.md).

## Current integration and release gates

- September 6 follow-up: [task-block receipt](operations/RELEASE_GATES_2026-09-06.md).
  The persistent #290 unread-event ledger is a separate, unshipped follow-up;
  it must not be confused with v61's initial reset-on-open badge. Newsletter
  and evaluation overlays remain undeployed after a protected configuration
  mismatch was detected in preflight. No production container was switched.

- The bounded web cleanup is merged in [PR #259](https://github.com/NeaBouli/pnyx/pull/259)
  (`54ff2fc`). It removed 19 of 20 lint warnings while preserving the
  then-existing SSO initialization for the dedicated GH#258 follow-up below.
  QR session cleanup additionally rejects stale/expired poll completions and
  prevents duplicate authentication callbacks. Web tests (40), typecheck and
  production build pass. Synthetic browser checks cover filters and QR
  lifecycle races; the subsequent GH#258 work adds deterministic DOM tests.
  The verified Web rollout above includes both changes.
  Kimi and Sol reviewed the patch; CodeRabbit was rate-limited, not a completed
  review. Main CI and Security Audit passed after both code merges.

- GH#258 now has 29 deterministic SSO lifecycle regressions covering hydration,
  missing/changed parameters, browser keys, StrictMode replay, retries, expiry
  and stale callbacks/redirects. Stalled initial and QR completion requests
  return to the existing retry UI after a 15-second request deadline.
  The client fix preserves the server protocol
  and eligibility policy. Web tests (69), lint (zero warnings), typecheck,
  build and npm audit (zero findings) pass. Kimi independently reproduced the
  original 11 failing cases and reviewed the fix; Sol added the suggested
  edge cases and verified Greek desktop/mobile layouts. The owner subsequently
  completed a voluntary real-citizen login/logout canary on 2026-08-24. See the
  [Web rollout and canary receipt](operations/forum-sso-lifecycle.md).

- Send-only mail intent is confirmed by the owner. The reply-routing patch in
  [PR #262](https://github.com/NeaBouli/pnyx/pull/262) retains Brevo senders,
  lists, DOI and schedules, routes new newsletter replies to the published
  external operator contact, and preserves explicit contact-form recipient
  overrides. No mailbox, DNS or provider configuration was changed. Production
  file hashes and the operator recipient override were verified in the bounded
  rollout above. The owner confirmed receipt of the separately authorized DOI
  and single test newsletter on August 30; both mail budgets are consumed.
  Full header/unsubscribe verification remains open.
  [GH#261](https://github.com/NeaBouli/pnyx/issues/261) separately tracks the
  confirmed Redis/Listmonk-to-Brevo handoff gap: August 31 read-only inventory
  found five confirmed Redis entries, three absent from Brevo, two list matches
  and zero provider-list-only contacts. The configured Listmonk endpoint was
  unreachable from the API. No contacts were imported, removed or reactivated.
  A code-only consent guard adds atomic confirmation and admin-only no-write
  readiness, without changing campaign audiences or production. Enrollment
  remains blocked pending consent/history review and campaign preference
  enforcement; GH#261 is not closed by these guardrails.
  [Delivery investigation and gated repair plan](operations/newsletter-delivery-audit.md).

- GH#253: signed personal evaluation reads and mobile integration are merged
  in [PR #257](https://github.com/NeaBouli/pnyx/pull/257) (`9ec3591`).
  The migration is not complete until API readiness, a new app
  release, signed-read/write adoption, and the separately approved cutoff are
  verified. Released clients remain compatible before cutoff. See
  [the migration runbook](security/EVALUATION_READ_MIGRATION.md).
- Four `image-size` Dependabot alerts remain visible. Both official advisories
  still list no patched release; the checked local backport remains in place
  and its seven installed-package security regressions pass. Do not replace it
  with upstream 2.0.2, which is still affected:
  [GHSA-w3rx-r6r6-pgpr](https://github.com/advisories/GHSA-w3rx-r6r6-pgpr),
  [GHSA-5p2g-fcmc-qvqq](https://github.com/advisories/GHSA-5p2g-fcmc-qvqq).
- `arweave-python-client` 1.0.19 still depends on `python-jose`; 3.5.0 still
  requires `ecdsa`. No compatible removal or patched `ecdsa` release was found.
  The existing narrowly documented audit exception is unchanged, not resolved.
  Verification-only use is outside the reported signing/key-generation path;
  this is not a blanket claim that the dependency is safe. See the
  [official advisory](https://github.com/pypa/advisory-database/blob/main/vulns/ecdsa/PYSEC-2026-1325.yaml).
- TypeScript 7 remains a future upgrade gate: official
  [typescript-eslint support](https://typescript-eslint.io/users/dependency-versions/)
  currently excludes it. Existing supported versions are retained.
- Google Play production access is still blocked by its closed-test criteria.
  The console requires at least 12 opted-in testers and a qualifying 14-day
  test. The verified snapshot shows 8 opted-in testers, so 4 more are required
  before the qualifying period can complete. Enrollment is not proof of daily
  activity; private list membership is not treated as the active-tester count.
- DMARC: the private catalog still contains one report / one passing message,
  not a complete monthly evidence set. Review starts no earlier than September
  1 and waits for delayed August 31 reports and sender-path evidence. Inbound
  intent is confirmed as send-only; reply-routing configuration/code are live,
  but actual delivery and header evidence still need verification.
  [Observation gate](operations/dmarc-observation-gate.md), NEA-422.
- The v61 production rollout changed only the bounded API/Web images and public
  latest-APK alias described above. No database, DNS, secret, IAM, dashboard,
  F-Droid or Google Play production-track change was made. The earlier delivery
  investigation was read-only.

## Backlog classification

- GitHub #253 is active staged security migration work.
- GitHub #216-#223 (parallel Minima V2) and #138/#141 (gov.gr identity) remain
  future gated work, not regressions in the running V1 release.
- Linear NEA-262 is a weekly-newsletter proposal, distinct from the implemented
  monthly scheduler NEA-160 and subscriber-delivery follow-up GH#261.
  No schedule change is implied.
- Linear NEA-185 and NEA-167 retain their full independent demo-node scope;
  existing public demo pages do not prove that scope complete.
- Linear NEA-113 is historical federation design backlog. New V2 decisions
  must follow epic #216 rather than silently implementing the old bridge plan.
- Donation/recipient work was excluded from the current authorization and its
  existing state is unchanged.

## Current release — 2026-11-30

| Item | Status |
|---|---|
| Phase | Beta |
| Android | v1.0.38 / versionCode 67 published on GitHub and Google Play |
| Direct APK | GitHub release asset and website/latest alias published and checksum-verified |
| Google Play | v1.0.38 / vC67 publicly available in production; [public listing](https://play.google.com/store/apps/details?id=ekklesia.gr), verified 2026-11-30 |
| iOS | Preparation only; no public build |
| F-Droid | v1.0.38 public; independently built and signed, ABI version codes 671–674 |

## Verified product behavior

- Parliament bills remain visible nationwide.
- Municipality and region bills follow the location locked to the active anonymous identity.
- The server enforces vote eligibility independently of the client filters.
- A missing, revoked or unverifiable identity fails closed and never grants additional local voting rights.
- Tier-1 and valid Semaphore ZK receipts are counted once in aggregate results.
- The guarded Parliament Semaphore rollout and eligible-scope Arweave publication remain controlled by server-side policy and minimum group size.
- The direct APK and Google Play channels are kept separate so each channel receives compatible updates.
- During a primary outage the mobile app can use the HTTPS mirror for read-only data; voting stays disabled until the primary is healthy.

## vC61 release verification

- Mobile Vitest: 215/215 passed; TypeScript passed.
- API app-version regressions pass.
- Direct APK: v1.0.32 (61), package `ekklesia.gr`, `direct` channel and APK v2
  signature valid. Signing certificate SHA-256 remains
  `d94c24d182737445a62bd9637397cfe95407b62f34d07eb57ef11b30e10e5dec`.
- Play AAB: v1.0.32 (61), `play` channel, signed with the same upload key.
- Direct APK SHA-256:
  `67e051c549c9e97d1ebfa0a840f4e41216125403bfc5614a79563062154bec56`.
  Play AAB SHA-256:
  `1064bad1d21e80f47b36c331defaf0b501d1d5e72374c431155f782fb3208b24`.
- Enabled notification categories increment the local icon count up to 99;
  opening or foregrounding the app, or disabling the master switch or a category,
  clears it. F-Droid remains
  native-push-free. Android launcher support determines whether a number or
  only the platform notification dot is rendered.
- F-Droid's public repository now offers reproducible v1.0.32 ABI builds
  611-614 and suggests 614. No manually signed Direct or Play APK is uploaded
  to F-Droid. The public listing still needs a verified Greek localization
  path; repository Fastlane text alone does not prove that page localized.
- Voting, identity, eligibility, ZK and database behavior are unchanged.
- PR #292 merged normally after all required checks passed. GitHub release
  `v1.0.32` is public; its tag resolves to the merge commit and the uploaded
  APK/AAB digests match the verified artifacts.
- PR #294 merged normally with all CI and Security checks green. The public API
  reports `1.0.32` / `61`, `force_update=false` and the canonical v1.0.32 URL.
  Web, SSO, FAQ, roadmap and `llms.txt` return HTTP 200. The live latest alias is
  82,777,431 bytes and matches the Direct APK SHA-256 above.

## vC60 release verification

- Mobile Vitest: 206/206 passed; TypeScript passed.
- API app-version regressions: 6/6 passed.
- Direct APK: v1.0.31 (60), `direct` channel, v2 signature valid. Its signing
  certificate SHA-256 remains
  `d94c24d182737445a62bd9637397cfe95407b62f34d07eb57ef11b30e10e5dec`.
- Play AAB: v1.0.31 (60), `play` channel, bundle metadata and four supported
  ABIs (`arm64-v8a`, `armeabi-v7a`, `x86`, `x86_64`) verified.
- A physical Samsung S10 on Android 12 installed the direct APK and then locally
  generated Play-style device splits signed with the same local release key,
  without losing the anonymous identity, verification state, locked Region or
  Municipality. This validates the bundle payload, not a real store-channel
  switch; users switching between independently signed distribution channels
  must uninstall and verify again as stated by the in-app channel notice.
- Home, Voting, Trending, Parties, POLIS, Profile and Settings loaded on both
  distributions. The active 24-hour bill appeared and logcat contained no
  Ekklesia fatal, ANR or React Native error.
- Phone verification was deliberately not submitted because the physical test
  device has a German number. Greek-number variants and Xiaomi selector events
  are covered by deterministic regressions.
- Voting, identity, eligibility, ZK and database behavior are unchanged.
- PR #281 merged normally after all required checks passed. GitHub release
  `v1.0.31` is public and its APK/AAB digests match the verified artifacts.
- Google Play accepted vC60 for Closed Testing Alpha review without removing
  supported device categories. Approval and tester availability are external
  and not claimed complete.
- The public API and Web rollout passed HTTP, version-contract, artifact-hash,
  container-image, restart-count and protected-file checks. No production
  database, DNS, secret, IAM or Play production-track mutation occurred.

## vC59 release verification

- Mobile Vitest: 192/192 passed; TypeScript and release lint passed.
- Direct APK: v1.0.30 (59), `direct` channel, v2 signature valid. Its signing
  certificate matches vC58, preserving the direct-install upgrade path.
- Play AAB: v1.0.30 (59), `play` channel, signature and bundle metadata verified.
- Android 15 emulator validation upgraded an installed vC58 APK to vC59 with
  `adb install -r`; install identity was preserved and the app launched without
  an Ekklesia fatal error.
- GitHub CI and Security Audit passed for release commit `db37fe7`.
- GitHub Release v1.0.30 was published with checksum-verified APK and AAB
  assets; v1.0.31 is now the latest release.
- Google Play accepted release 59 (1.0.30) with no supported-device removals.
  It is submitted to the Closed Testing Alpha review, not yet confirmed as
  available to testers.
- The vC59 scope uses the native installed Android version for display and
  comparison and keeps legacy vC34 response aliases. Voting, identity and ZK
  policy are unchanged.
- The production API uses a bounded single-file overlay for the v59 version
  contract. `/health`, `/api/v1/app/version` and `/api/v1/version` pass.

### Superseded vC59 and vC58 baselines

v1.0.30/versionCode 59 remains the rollback baseline. The direct and API/Web
channels are superseded by vC60. The version currently assigned to an
individual Closed Testing account is controlled by Google and is not inferred
while the vC60 review is pending.

v1.0.29/versionCode 58 passed 168 Mobile tests, signature and direct-upgrade
continuity checks before its 2026-08-06 Closed Testing publication. It is a
historical baseline; no current tester assignment is inferred from that prior
state. The complete prior verification text remains in Git history.

## Deliberately gated or external

- Alpha 0.1 official gov.gr holder verification is design-only (GH#141), pending official integration, DPIA, migration design, independent review and sandbox canary.
- Off-site backup currently uses the separated sandbox fallback until funded dedicated storage is available.
- F-Droid MR !38007 is merged and v1.0.32 (611-614; suggested 614) is publicly
  available from the main repository. Greek public-listing localization remains
  an upstream presentation follow-up.
- R8/ProGuard remains disabled; therefore no mapping file is produced for vC61. Google Play's mapping-file warning is expected and non-blocking. A future R8 production build requires a separate native/ZK regression gate and `mapping.txt` publication.

Operational details and rollback history are maintained in the local, non-public agent bridge.
