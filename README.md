<!-- @ai-anchor README_ROOT -->
<!-- @update-hint Main repo file. Logo path: apps/web/public/pnx.png -->

<div align="center">

<img src="apps/web/public/pnx.png" alt="ekklesia logo" width="120" />

# ekklesia tou ethnous &middot; Ekklesia.gr

### Digital Direct Democracy Platform for Greek Citizens

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![CI](https://github.com/NeaBouli/pnyx/actions/workflows/ci.yml/badge.svg)](https://github.com/NeaBouli/pnyx/actions)
[![Listed modules](https://img.shields.io/badge/Modules-23-green)](https://ekklesia.gr/wiki/modules.html)
[![Open Source](https://img.shields.io/badge/Open%20Source-%E2%9D%A4-red)](https://github.com/NeaBouli/pnyx)

**&copy; 2026 V-Labs IT Solutions & Development &mdash; MIT License**

[Website](https://ekklesia.gr) &middot; [Wiki](https://ekklesia.gr/wiki/) &middot; [API](https://api.ekklesia.gr/health) &middot; [Forum](https://pnyx.ekklesia.gr)

</div>

---

## What is Ekklesia?

The **ekklesia** was the popular assembly of ancient Athens &mdash; where every citizen had a voice. **Ekklesia.gr** is its digital revival: an independent, open-source platform where Greek citizens can vote on real parliamentary bills and municipal decisions.

- **Citizen Voting** &mdash; Vote on real bills from the Hellenic Parliament
- **Divergence Score** &mdash; See how Parliament votes vs. citizens
- **Party Comparison** &mdash; Which party votes like the people?
- **Municipal Governance** &mdash; Diavgeia decisions and aggregate consensus results by municipality, region, and nationwide
- **Politician Evaluation** &mdash; Rate elected officials on transparency and performance
- **AI Assistant** &mdash; citizen Q&A; reviewed summaries and official source text for bills
- **Privacy by Design** &mdash; Ed25519 signatures, nullifier hashes, no phone-number storage

> This platform is not affiliated with any government entity. All votes are informational only and carry no legal binding force.

Current deployment and remaining gates: [project status](docs/STATUS.md).
The [2026-08-30 Web/mail release](docs/operations/WEB_MAIL_RELEASE_2026-08-30.md)
is verified; [newsletter subscriber delivery](docs/operations/newsletter-delivery-audit.md)
has a confirmed handoff gap and is not yet end-to-end complete.

## Data Sources

This project uses publicly available government data from:
- [Hellenic Parliament](https://www.hellenicparliament.gr/) &mdash; Bills, voting records
- [Diavgeia](https://diavgeia.gov.gr/) &mdash; Municipal and regional decisions (OpenData API)
- [data.gov.gr](https://data.gov.gr/) &mdash; Public datasets

---

## Features

| Feature | Description | Status |
|---|---|---|
| Citizen Voting | Ed25519 signed votes on real parliamentary bills | Beta |
| Divergence Score | Automatic comparison Parliament vs Citizens | Beta |
| Party Ranking | Which party agrees most with citizens | Beta |
| Municipal Governance | 13 regions, 325 municipalities, Diavgeia integration | Beta |
| Politician Evaluation | Citizen ratings for elected officials | Beta |
| Bill Text + Summaries | Official full text/PDF links plus short summaries or safe metadata context; reviewed/manual text is pinned | Beta |
| RAG Agent | Citizen Q&A and translation | Beta |
| Auto-Healing Scraper | AI repairs broken CSS selectors | Beta |
| Newsletter + Telegram | Brevo SMTP + Telegram cross-publish | Beta; subscriber handoff repair gated ([#261](https://github.com/NeaBouli/pnyx/issues/261)) |
| Push Notifications | Expo Push API, APScheduler | Beta |
| Stripe / PayPal Donations | Voluntary support; runtime intake and public links fail-closed | Paused pending legal/provider E2E |
| Mobile App | Expo React Native, HLR Greek-number network-status check, Ed25519, Compass | Beta |
| Representative App | Role-based bill visibility for elected officials | Beta |
| Discourse Forum | Automated topic sync per bill; moderator-edited first posts are checksum-protected from automation | Beta |
| Arweave Archive | Immutable vote audit trail | Beta |
| POLIS Tickets | Citizen issue tracker with Ed25519 auth | Beta |
| Dashboard | Admin panel with GitHub OAuth, 15+ pages | Beta |
| ZK Voting V2 | Optional Semaphore-based anonymous proofs | Paused since 2026-10-03 for a security review of the mobile prover (no new ZK votes); Tier-1 voting is unaffected. Re-enabling is an owner decision |

---

## Architecture

```
pnyx/
+-- apps/
|   +-- api/          -> Python FastAPI  (198 endpoints, 23 listed modules)
|   +-- web/          -> Next.js 16      (el/en, Tailwind, light theme)
|   +-- mobile/       -> Expo RN         (Android APK + Play Store)
|   +-- dashboard/    -> Next.js 16      (Admin panel, GitHub OAuth)
|   +-- monitor/      -> Python          (3-tier auto-recovery)
|   +-- representative/ -> Web app       (Role-based bill visibility)
+-- packages/
|   +-- crypto/       -> Ed25519, Nullifier, HMAC Chain (47 tests)
|   +-- db/           -> Alembic Migrations (24 ORM tables)
+-- infra/
|   +-- docker/       -> PostgreSQL, Redis, AI service, Traefik
+-- docs/             -> Landing page + Wiki (14 pages) + Community
```

### Server Infrastructure (Hetzner CX43)
- **9 production Compose services**: DB, Redis, API, migrator, Web, assistant, Dashboard, Docker proxy, Monitor (configuration count, including the one-shot migrator; not a live deployment count)
- **AI service**: 2.6 GB RAM, 5 GB limit
- **Rate limiting**: SlowAPI defaults to 60 req/min/IP per endpoint on default-covered routes (for example `/health`), not on the public reads using `Depends(rate_limit_check)`. Those reads share 100 anonymous / 1000 valid-key requests per 60 seconds across participating endpoints ([client guide](docs/operations/PUBLIC_API_CLIENT_GUIDE.md)); AI endpoints have 5 req/min/IP. Configured Redis coordinates SlowAPI workers, while absent/unavailable Redis falls back to bounded per-process memory
- **Circuit breaker**: 3 errors &rarr; 24h pause, auto-reset
- **Discourse**: pnyx.ekklesia.gr &mdash; automated forum sync per bill

### Bill Lifecycle
```
ANNOUNCED -> ACTIVE -> WINDOW_24H -> PARLIAMENT_VOTED -> OPEN_END
```

---

## Quick Start

### Prerequisites
- Docker + Docker Compose
- Python 3.12+
- Node.js 20+

### Installation
```bash
# 1. Clone
git clone https://github.com/NeaBouli/pnyx && cd pnyx

# 2. Start services
cd infra/docker && docker compose up -d

# 3. Database
cd ../../apps/api
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head && python seeds/seed_real_bills.py

# 4. API
uvicorn main:app --reload

# 5. Web
cd ../web && npm ci && npm run dev
```

> **Local only:** `infra/docker/docker-compose.yml` is a developer stack. PostgreSQL and Redis are published on `127.0.0.1` only (`localhost:5432` / `localhost:6379`); the API container reaches them via the Compose service names `db` / `redis`. The dev credentials in this file are public and Redis has no password — never run this compose stack on shared or production hosts, and set `DB_PASSWORD` for anything that is not your own machine.

### Tests
```bash
# API Tests
cd apps/api && python -m pytest tests/ -v

# Crypto Tests (47 passed)
cd packages/crypto && npx vitest run

# Web Build
cd apps/web && npm run build
```

---

## Security & Privacy

| Data | Stored? |
|---|---|
| Mobile number | Used only for an HLR Greek-number network-status check; this does not prove SIM possession or identity. Deleted immediately after verification |
| Private key | Device only &mdash; never leaves your phone |
| IP address | Limited to rate limiting / security; not linked to votes or identity |
| Identity nullifiers | Argon2id v2 identity hash for new/reverified identities plus a legacy SHA256 compatibility anchor; phone not stored |
| Public key | Ed25519 hex (anonymous) |
| Votes | Anonymized, Arweave-archived |

> Identity revocation is self-service. The system does not store phone numbers after registration. Production identity KDF v2 is active: new and reverified identities receive a memory-hard Argon2id hash, while the existing SHA256 value remains as a compatibility anchor for established vote interfaces and migration lookup.

### Generated-content safety

New system-generated bill pills, short summaries, and forum first-post bodies carry a SHA-256 ownership digest. Automation may refresh them only while the live value still matches that digest. An admin review/edit or a Discourse moderator edit revokes automatic ownership, so manual content is preserved. Existing Beta content was not retroactively claimed; official long text and PDF links are outside this update path.

&rarr; Details: [Security Wiki](https://ekklesia.gr/wiki/security.html)

---

## Status

Source snapshot **2026-10-31**: [generated facts and cost basis](docs/project-facts.json). Route decorators, ORM declarations and Compose services are source counts, not live deployment measurements.

| Metric | Value |
|---|---|
| Modules | 23 listed, 2 inactive; numbering through MOD-25 (MOD-13/MOD-17 absent) |
| API Endpoints | 198 route decorators |
| DB Tables | 24 ORM declarations (excludes migration-only tables) |
| Production Compose services | 9 (includes migrator) |
| CI | Green (Python API Tests + Crypto Package Tests) |
| JSON-LD | 17 pages with structured data |

---

## Distribution

| Channel | Status | Link |
|---|---|---|
| Direct APK | v1.0.40 / vC69 available with a verified checksum | [Download APK](https://github.com/NeaBouli/pnyx/releases/download/v1.0.40/ekklesia-v1.0.40-vC69-DIRECT.apk) |
| Google Play | v1.0.40 / vC69 publicly available. | [Get it on Google Play](https://play.google.com/store/apps/details?id=ekklesia.gr) ([Closed Testing join link](https://play.google.com/apps/testing/ekklesia.gr)) |
| GitHub Release | v1.0.40 source tag, Direct APK and checksums | [Release](https://github.com/NeaBouli/pnyx/releases/tag/v1.0.40) |
| F-Droid | v1.0.38 independently built and signed by F-Droid. Version codes 671–674 correspond to the four Android architectures. | [F-Droid](https://f-droid.org/packages/ekklesia.gr/) |

---

## Roadmap

| Phase | Trigger | Status |
|---|---|---|
| **Beta** | Now | Active |
| **Alpha 0.1** | 500 users + 3 NGOs + all official verification gates | Upcoming: holder-authenticated OAuth or fresh challenge-bound QR/eSeal verification is designed in [GH#141](https://github.com/NeaBouli/pnyx/issues/141). It requires an official integration, DPIA, credential-migration design, independent security/privacy review and a sandbox canary; it is not live in Beta. Planned local SIM/phone-number verification ([Self-SMS #790](https://github.com/NeaBouli/pnyx/issues/790)) also requires feasibility, security and privacy assessment before implementation |
| **V1 evolution** | ZK Voting (Semaphore) + Federation | Guarded Parliament rollout paused since 2026-10-03 (security review); ZK Arweave auto-publication (eligible public Parliament scopes, min group size 5) paused with it |
| **Platform V2 / Minima** | Gated parallel research; V1 stays production | Phase 0 architecture complete; Maxima delivery, Minima root anchoring, mobile budgets and cryptographic compatibility must pass synthetic PoCs before implementation ([GH#216](https://github.com/NeaBouli/pnyx/issues/216)) |

&rarr; Details: [Roadmap](https://ekklesia.gr/wiki/roadmap.html)

The future gov.gr verification path is documented as an Alpha-only security
design in [Gov.gr Document Verification](docs/GOVGR_DOCUMENT_VERIFICATION_ALPHA.md).
It is not active in Beta, and a document QR alone is never treated as proof of
the holder's identity. The public gov.gr validity check confirms a document,
not the identity or eligibility of the person presenting it.

The proposed Minima-based platform generation is documented in
[Ekklesia Platform V2 on Minima](docs/architecture/EKKLESIA_V2_MINIMA.md). It is
a separate gated track and does not authorize changes to the V1 runtime or a
production rollout.

Planned local SIM/phone-number possession check (Self-SMS), [GH#790](https://github.com/NeaBouli/pnyx/issues/790).
Feasibility, security and privacy assessment required before implementation.
This planned Alpha feature is not implemented and does not change the current HLR verification flow.

---

## Documentation

| Document | Description |
|---|---|
| [Wiki](https://ekklesia.gr/wiki/) | Full technical documentation (14 pages) |
| [API Docs](https://ekklesia.gr/wiki/api.html) | 198 endpoints, all modules |
| [Follow-up API/Web deploy runbook](docs/operations/FOLLOWUP_API_WEB_DEPLOY_RUNBOOK_2026-10-10.md) | Documentation only, not executed, not a deploy approval: backup, y801 migration, smoke, rollback gates |
| [Synthetic backup/restore drill](docs/operations/SYNTHETIC_BACKUP_RESTORE_DRILL.md) | Local synthetic PG15 dump/restore harness only; not a production backup, RPO/RTO or schema proof |
| [Public API client guide](docs/operations/PUBLIC_API_CLIENT_GUIDE.md) | Shared public-read quota, separate default-covered routes; API-key and HTTP 429 handling |
| [Mobile performance snapshot 2026-10-10](docs/operations/MOBILE_PERFORMANCE_SNAPSHOT_2026-10-10.md) | Observational 390 px throttled lab run of 5 public pages; no score, no production change; quick-win proposals |
| [Monitoring/alert gap analysis 2026-10-10](docs/operations/MONITORING_ALERT_GAPS_2026-10-10.md) | Source-only review (historical baseline + current-source status, PRs 554–563); NO-GO to claiming complete unattended alert coverage; not a deploy decision |
| [Modules](https://ekklesia.gr/wiki/modules.html) | MOD-01 through MOD-25 |
| [Security](https://ekklesia.gr/wiki/security.html) | Ed25519, Nullifier, threat model |
| [Architecture](https://ekklesia.gr/wiki/architecture.html) | Stack, monorepo, lifecycle |
| [FAQ](https://ekklesia.gr/wiki/faq.html) | Frequently asked questions |
| [llms.txt](https://ekklesia.gr/llms.txt) | Machine-readable project overview for AI crawlers |

---

## SEO & AI Indexing

- **robots.txt**: AI crawlers allowed under the published bot policy
- **llms.txt**: Machine-readable project description (71 lines)
- **JSON-LD**: Structured data on 17 pages (TechArticle, WebPage, FAQPage, WebApplication)
- **Sitemap**: 21 indexed URLs
- **Hreflang**: el/en on 17 pages

---

## Contributing

```bash
# Fork -> Branch -> PR
git checkout -b feat/your-feature
```

**Commit format:** `feat(module): description` | `fix(module): description`

&rarr; Details: [Contributing Guide](https://ekklesia.gr/wiki/contributing.html)

---

## License

MIT License &mdash; Copyright (c) 2026 V-Labs IT Solutions & Development

Free to use, modify and distribute.

---

<div align="center">

**Democracy is not a spectacle. It is action.**

[Star on GitHub](https://github.com/NeaBouli/pnyx) &middot; [Report Issues](https://github.com/NeaBouli/pnyx/issues) &middot; [Wiki](https://ekklesia.gr/wiki/)

</div>
