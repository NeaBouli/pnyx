# Ausstehende Major Upgrades

> Erstellt: 2026-04-14 | Alle PRs geschlossen mit Verweis auf diese Datei.
>
> Offene Dependabot-Alerts ohne bekannte Patch-Version im GitHub-Snapshot (Stand 2026-10-10): [Reachability-Assessment](operations/DEPENDENCY_ALERT_REACHABILITY_2026-10-10.md).

## Pnyx

| PR | Package | Von | Zu | Aufwand | Priorität |
|----|---------|-----|----|---------|-----------|
| #22 | redis (Python + Server) | 5.0.8 / 7 | 8.1.0 / 8.10 | Abgeschlossen | - |
| #28 | next | 14.2.35 | 16.2.3 | Gross | 5 |
| #30 | eslint-config-next | 14.2.35 | 16.2.3 | Gross | 5 |

## Migrationsreihenfolge

1. **#22 — Redis 8.10** — ABGESCHLOSSEN
   - API und Monitor verwenden redis-py 8.1.0.
   - CI und Compose testen beziehungsweise verwenden Redis 8.10.
   - RDB-Vorabsicherung und Redis-7-Rollback sind im Handover dokumentiert.

2. **#28 + #30 — Next.js 16 + eslint-config-next 16** — GROSS
   - Erfordert React 19 (concurrent features, use() Hook)
   - App Router Änderungen, Middleware-API Updates
   - eslint-config-next 16 hängt von Next.js 16 ab → zusammen migrieren
   - Gesamtes Frontend (`apps/web/`) betroffen
   - Eigene Session einplanen

## Hinweise

- Dependabot wird diese PRs erneut öffnen — ggf. `ignore` Regeln in `.github/dependabot.yml` setzen
- Vor jeder Migration: lokalen Branch erstellen, vollständige Testsuite durchlaufen
# Open Upstream Security Exception

- `PYSEC-2026-1325` affects `ecdsa`, pulled transitively by
  `arweave-python-client==1.0.19`. Ekklesia uses only the library's RSA Arweave
  wallet/signing path, but the package cannot currently be installed without
  `python-jose` and `ecdsa`.
- `CVE-2026-85394` (GHSA-3qf3-8w2g-rqmx) affects `python-jose` through 3.5.0
  (latest, no fix): asymmetric keys are accepted for HMAC initialization.
  The Arweave client uses `jose` only for base64url helpers and
  `jwk.construct(..., RS256)` on our own wallet; `apps/api` never imports
  `jose` and no HMAC/JWT path uses it. Added 2026-10-08 (T-604);
  review_by 2026-11-01.
- The security workflow ignores only these two advisories. Remove them when
  an upstream Arweave client release drops the dependency or when MOD-08 moves
  to a maintained client.

## tar build-tool exception (Android v69, 2026-12-02 → 2026-12-09)

- Expo SDK 54's CLI (`apps/mobile/node_modules/expo/node_modules/@expo/cli`)
  requires the Node-stream extraction APIs that all 15 known high-severity
  `tar@7` advisories affect: `GHSA-3wwj-8j6r-q339`, `GHSA-4pf9-5fpx-xmr6`,
  `GHSA-7c32-79xj-j3jp`, `GHSA-ffhw-4r4q-5cwv`, `GHSA-gvrf-jx37-rjv5`,
  `GHSA-hqgx-p3r3-2cfg`, `GHSA-jmj2-9c5q-vw73`, `GHSA-mhqm-9wj8-w7r4`,
  `GHSA-mpg7-vg3p-wc3m`, `GHSA-ph3c-p786-j4rp`, `GHSA-qv2w-fc3h-pm27`,
  `GHSA-rgjp-p5j7-w36x`, `GHSA-wpwg-r92p-fjjh`,
  `GHSA-9hmx-4f52-v64x`, `GHSA-xm6h-2993-3ch9`. `tar@8` removes those APIs, so
  upgrading is a compatible migration, not a drop-in bump.
- `scripts/build-play.sh` and `scripts/build-direct.sh` only run `expo
  prebuild --platform android --clean` against the official Expo template
  (no arbitrary/third-party archive input). The `tar` extraction package
  itself is absent from the checked Android release bundle (AAB/APK);
  reachability analysis (`docs/agent-bridge/TAR_RUNTIME_REACHABILITY_20261202.json`)
  found zero `tar` sources mapped into the Hermes bundle for source commit
  `81aa7bed995f35311bb3057ff02121f489493434`. One Expo CLI file **is** bundled
  (`node_modules/expo/node_modules/@expo/cli/build/metro-require/require.js`,
  a Metro `require()` runtime shim) — this is not a blanket "Expo CLI is
  absent from the bundle" claim, only that the `tar` extraction code path
  specifically is not reachable.
- `.github/npm-audit-allowlist.json` carries exactly these 15 GHSA IDs × 2
  workspaces (`apps/mobile`, `apps/representative`, 30 tuples total) as a
  build-tool-only exception, `approved_by: "Gio"`, `review_by: "2026-12-09"`.
  Extended from an initial 6-ID/12-tuple draft to the full known 13-ID set
  after Gio's explicit follow-up approval ("Ja, gleiche Ausnahme für alle 13
  Meldungen", Ekklesia Codex chat, 2026-12-02). No `ws` exception, no
  moderate-severity advisory added, no other package, no SDK/Expo/React-Native
  major bump, no blind `tar@8` override. A compatible `tar@8` migration is
  still required before `review_by`.

- Two additional advisories were published on 2026-12-02 after the original
  approval. Gio explicitly approved the same deadline for these two and
  requested an important remediation ticket: **[#798](https://github.com/NeaBouli/pnyx/issues/798)**.
  Their first patched version is tar8; no compatible non-major correction
  is published in those advisories. This exception is not a fix. Resolve the
  toolchain safely and remove all 30 tuples before 2026-12-09.
