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

## Expo archive-tool correction (#798, 2026-12-03)

The Mobile and Representative workspaces use the local
`vendor/tar/tar-8.1.0-pnyx.2.tgz` package as a direct dev dependency and
`overrides.tar: "$tar"`. Root dependency indirection is required: a relative
file path directly on the override resolves from Expo's nested CLI directory
and can fail with ENOENT. Lockfiles are generated with npm11; clean default
npm installation and actual Expo prebuild remain acceptance gates.

The package contains the **unmodified upstream tar8.1.0 engine** and a narrow
adapter for Expo SDK54's streaming `extract`/`x` contract. The adapter limits
in-flight input, propagates early errors, settles cancellation, and reports
completion only after extraction finishes. File/input extraction delegates to
the upstream implementation; other tar8 exports are unchanged. This avoids an
Expo/React-Native SDK major upgrade and requires no install lifecycle hook.

Upstream integrity, licensing and local changes are recorded in
`vendor/tar/UPSTREAM.md`. All330 files under `dist/` match the verified upstream
archive. The engine is **BlueOak-1.0.0**, with its original notice retained;
the local adapter is **MIT**. The combined package declares both licenses.
Local version suffixes identify packaging changes and do not replace engine
security fixes. Both CommonJS and ESM entry points preserve the narrow adapter.

The fifteen tar HIGH advisories previously covered by thirty temporary tuples
in `.github/npm-audit-allowlist.json` are addressed by the patched engine.
Those tuples are removed only after genuine audits of both updated lockfiles
pass without them. The scoped audit gate and its fail-closed behavior are
unchanged. No broader exception, severity suppression or expiry extension is
introduced; the former9December deadline is not a permanent waiver.

Regression coverage includes real Expo-style extraction, traversal/truncation,
bounded backpressure, prompt failure, cancellation and completion semantics.
Client tests/typechecks, clean installs, audit-gate selftests and isolated
Play/Direct Expo prebuild validate integration. Actual check results and any
remaining release gates belong in the PR evidence; a version regex alone is
not evidence of vulnerability remediation.

This is build-tool source maintenance. Existing Play/Direct v1.0.40/code69
artifacts and tags are immutable and are not rebuilt or changed by this fix.
The tar extraction implementation was absent from those checked Hermes maps;
a separate Expo Metro require shim was present. A future Android/F-Droid
release still requires its normal release, packaging and signing checks.
