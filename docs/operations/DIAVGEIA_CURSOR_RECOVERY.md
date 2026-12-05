# Diavgeia cursor repair and bounded recovery

The importer ignores future issue dates when choosing its checkpoint. It now resolves the latest valid checkpoint separately per decision type and retries a 72-hour overlap; a cold/future-only type starts seven days back. These bounds do not guarantee recovery of older gaps. Original dates remain unchanged. Both bill-list APIs use observed creation time to sort future-dated Diavgeia entries, preserving Parliament schedules.

A full page budget is reported as `capped_types`. The scheduler records `degraded`/`page_cap_reached`, meaning completeness is unknown, including the conservative exact-full-last-page case. It does not open the circuit breaker. Existing alert delivery/streak policy is unchanged; inspect the quality reason as well as `last_success`.

## Deployment gate

1. Record Gio approval for the exact API/Web commit, rollout and bounded recovery separately. Green CI is not a production recovery receipt. No new Android build or database migration is required.
2. Follow `docs/operations/FOLLOWUP_API_WEB_DEPLOY_RUNBOOK_2026-10-10.md` for current image inventory, rollback tags, validated database backup and service-specific rollout. Preserve effective private provider settings, the private landing intro-film overlay/media mount and existing environment. Never dump secrets or rebuild/restart unrelated services.
3. Deploy the reviewed API and Web sources, preserving all other existing overlays. API files include `main.py`, both bill routers, `services/diavgeia_client.py`, `diavgeia_scraper.py`, `bill_sort_date.py` and `scraper_state.py`. Do not replace only the importer and omit its dependencies. Check source hashes against the reviewed commit.
4. Check health, freshness and existing public visibility/small-cell behavior. At 390/1280, check that complete long DIAV identifiers wrap without increasing document width. Keep official dates visible and Parliament upcoming schedules intact.

## Dry-run before recovery writes

For the December 2026 incident, review the interval starting 2026-12-01; do not assume the rolling overlap repairs it. Start with one bounded batch per type (`max_pages=5`, 100 records/page). This uses existing functions, does not launch the scheduler, and makes the database transaction explicitly read-only. It still makes rate-limited public Diavgeia/organization metadata reads and needs the agreed operational window.

Run inside the reviewed API container with its existing environment. Set `API_CONTAINER` to the verified running API container name, never dump its environment. This is an operator procedure, not an instruction to run it automatically.

```sh
docker exec -i "$API_CONTAINER" python - <<'PY'
import asyncio
import json
from datetime import datetime, timezone
from sqlalchemy import text
from database import AsyncSessionLocal
from services.diavgeia_scraper import scrape_decisions

async def preview():
    async with AsyncSessionLocal() as db:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        await db.execute(text("SET LOCAL statement_timeout = '30s'"))
        result = await scrape_decisions(
            db,
            decision_type_uids=["Α.1.1", "Α.2", "2.4.1", "2.4.2"],
            published_after=datetime(2026, 12, 1, tzinfo=timezone.utc),
            max_pages=5,
            dry_run=True,
        )
        print(json.dumps({
            "fetched": result.fetched,
            "would_upsert": result.inserted,
            "skipped": result.skipped,
            "failed": result.failed,
            "error_count": len(result.errors),
            "capped_types": result.capped_types,
        }, ensure_ascii=False))
        if result.errors or result.capped_types:
            raise SystemExit(2)

asyncio.run(preview())
PY
```

Exit 2 means stop and inspect, not permission to increase limits automatically. Recheck source totals, request/time budget and the approved interval before explicitly approving a larger bounded preview. Do not remove the cap, clear counters, move the clock or rewrite source timestamps to obtain a green result. Entries backdated farther than the chosen interval remain a separate recovery decision.

## Approved import and conversion

- Save aggregate before-counts by decision type/source. After approval, an import can call identical `scrape_decisions` arguments with `dry_run=False` in a **new writable transaction**, without the preview's read-only setting. Record only aggregate results and cap/error codes, never raw subjects, personal data or SQL parameter dumps.
- `inserted` is a legacy upsert counter: PostgreSQL `ON CONFLICT DO UPDATE` can report rowcount 1 for an existing row too. It is not proof of new unique decisions. Compare durable unique-ADA counts before/after and confirm a small official pre-job sample is now present. No unbounded replay.
- `convert_decisions_to_bills(db)` has no limit parameter and scans all eligible outstanding A.2 decisions. Do not invent a limit flag or run it blindly. First count candidates with the same predicate as the function and compare to the explicitly approved write budget. Stop if exceeded; a larger conversion needs a separate bounded plan. The normal scheduled job also runs conversion, so account for its next execution in the rollout window.
- If conversion is within the approved bound, call that existing function once and record `created/skipped/rejected`, public counts and date maxima. Rejected rows or cap indications prevent a complete-recovery claim. Preserve existing per-row savepoints, idempotency, geography and sensitive-content filters.
- Verify `/api/v1/bills?source=DIAVGEIA`, `/api/v1/bills?source=PARLIAMENT`, both date sort directions on `/api/v1/public/bills`, and `/api/v1/bills/sources/freshness`. Confirm that App/public lists agree and hidden/small-cell results remain suppressed. Recent `last_success` alone proves neither completeness nor new insertions.

## Rollback and completion evidence

Revert API/Web to recorded compatible images/overlays using the standard runbook if health or source verification fails. No schema downgrade. Image rollback does not undo committed imports; never delete decisions, reset checkpoints or restore a database without a separately approved data-recovery decision.

Distinguish implemented, tested, merged, deployed and live-recovered. Completion requires approved import/conversion receipts, bounded-page checks, missing-sample verification and public UI/API checks. No physical native-device pass may be inferred from a desktop browser check.
