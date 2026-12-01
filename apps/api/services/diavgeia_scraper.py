"""
Diavgeia Decision Scraper — fetches decisions and upserts into diavgeia_decisions.
Links to dimos/periferia via dimos_diavgeia_orgs mapping.
"""
import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.postgresql import insert as pg_insert

from services.representation_cache import commit_and_invalidate_representation
from models import DiavgeiaDecision, DimosDiavgeiaOrg, ParliamentBill, BillStatus, GovernanceLevel
from services.diavgeia_client import DiavgeiaClient, parse_timestamp
from services.diavgeia_org_lookup import (
    ImportOrgLabels, clean_org_label as _clean_org_label, org_pill, resolve_org_label,
)

logger = logging.getLogger(__name__)


@dataclass
class ScrapeResult:
    fetched: int = 0
    inserted: int = 0
    updated: int = 0
    skipped: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "fetched": self.fetched,
            "inserted": self.inserted,
            "updated": self.updated,
            "skipped": self.skipped,
            "failed": self.failed,
            "errors": self.errors,
        }


# Diavgeia Region UID → ekklesia periferia_id mapping
_REGION_UID_MAP = {
    "5001": 7, "5002": 1, "5003": 12, "5004": 3, "5005": 9,
    "5006": 8, "5007": 4, "5008": 11, "5009": 2, "5010": 5,
    "5011": 13, "5012": 6, "5013": 10,
}


async def _resolve_org(
    session: AsyncSession,
    organization_uid: str,
) -> tuple[int | None, int | None, str]:
    """Resolve dimos_id, periferia_id, and governance_level from org UID.

    Returns (dimos_id, periferia_id, governance_level).
    """
    uid = str(organization_uid)

    # Check region mapping first (fast, no DB query)
    if uid in _REGION_UID_MAP:
        return None, _REGION_UID_MAP[uid], "REGION"

    # Check dimos mapping
    result = await session.execute(
        select(DimosDiavgeiaOrg.dimos_id)
        .where(DimosDiavgeiaOrg.diavgeia_uid == uid)
        .where(DimosDiavgeiaOrg.is_primary == True)  # noqa: E712
        .limit(1)
    )
    row = result.scalar_one_or_none()
    if row is not None:
        from models import Dimos
        dimos = await session.get(Dimos, row)
        if dimos:
            return dimos.id, dimos.periferia_id, "MUNICIPAL"
        return row, None, "MUNICIPAL"

    # Unknown org — likely ministry, university, or other
    return None, None, "OTHER"


def _upsert_update_values(stmt) -> dict:
    """Keep mutable organization scope fields synchronized on re-import."""
    return {
        "subject": stmt.excluded.subject,
        "decision_type_label": stmt.excluded.decision_type_label,
        "organization_label": stmt.excluded.organization_label,
        "document_url": stmt.excluded.document_url,
        "raw_payload": stmt.excluded.raw_payload,
        "dimos_id": stmt.excluded.dimos_id,
        "periferia_id": stmt.excluded.periferia_id,
        "governance_level": stmt.excluded.governance_level,
        "fetched_at": stmt.excluded.fetched_at,
    }


async def scrape_decisions(
    session: AsyncSession,
    decision_type_uids: list[str] | None = None,
    published_after: datetime | None = None,
    max_pages: int = 10,
    dry_run: bool = False,
) -> ScrapeResult:
    """
    Fetch decisions from Diavgeia, upsert into diavgeia_decisions table.
    Links to dimos/periferia via dimos_diavgeia_orgs mapping.
    """
    if decision_type_uids is None:
        decision_type_uids = ["Α.1.1", "Α.2", "2.4.1", "2.4.2"]  # Νόμοι, Κανονιστικές, Οικονομικές

    result = ScrapeResult()
    labels = ImportOrgLabels(resolve_org_label)

    try:
        # Determine published_after cursor
        if published_after is None:
            row = await session.execute(
                text("SELECT MAX(publish_timestamp) FROM diavgeia_decisions")
            )
            latest = row.scalar_one_or_none()
            if latest:
                published_after = latest
            else:
                published_after = datetime.now(timezone.utc) - timedelta(days=7)

        async with DiavgeiaClient() as client:
            for type_uid in decision_type_uids:
                logger.info("Scraping decision_type_uid=%s from %s (max %d pages)",
                            type_uid, published_after.isoformat(), max_pages)

                async for raw_decision in client.iter_decisions(
                    decision_type_uid=type_uid,
                    published_after=published_after,
                    max_pages=max_pages,
                ):
                    result.fetched += 1
                    ada = raw_decision.get("ada")
                    if not ada:
                        result.errors.append("Decision without ADA — skipped")
                        result.skipped += 1
                        continue

                    org_uid = str(raw_decision.get("organizationId", ""))
                    publish_ts = parse_timestamp(raw_decision.get("issueDate"))
                    submission_ts = parse_timestamp(raw_decision.get("submissionTimestamp"))

                    if not publish_ts:
                        result.errors.append("Decision without publish timestamp — skipped")
                        result.skipped += 1
                        continue

                    # Resolve org → dimos/periferia/governance_level
                    dimos_id, periferia_id, gov_level = await _resolve_org(session, org_uid)

                    org_label = await labels.resolve(org_uid)

                    row_data = {
                        "ada": ada,
                        "subject": raw_decision.get("subject", ""),
                        "decision_type_uid": raw_decision.get("decisionTypeId", type_uid),
                        "decision_type_label": raw_decision.get("decisionTypeId", ""),
                        "organization_uid": org_uid,
                        # Raw decision labels are NOT NULL; UID has its own column.
                        "organization_label": org_label or "",
                        "document_url": raw_decision.get("documentUrl", ""),
                        "submission_timestamp": submission_ts,
                        "publish_timestamp": publish_ts,
                        "raw_payload": raw_decision,
                        "dimos_id": dimos_id,
                        "periferia_id": periferia_id,
                        "governance_level": gov_level,
                    }

                    if dry_run:
                        logger.info("[DRY RUN] Would upsert ADA %s (%s)", ada, org_uid)
                        result.inserted += 1
                        continue

                    # Upsert by ADA
                    stmt = pg_insert(DiavgeiaDecision).values(**row_data)
                    stmt = stmt.on_conflict_do_update(
                        index_elements=["ada"],
                        set_=_upsert_update_values(stmt),
                    )

                    try:
                        # A savepoint isolates this one row: on error, only its
                        # own statement is undone. A plain session.rollback()
                        # here would discard every row already upserted in
                        # this same session since the last commit (the batch
                        # only commits once, after the loop) while the error
                        # path never even counted the row as skipped — the
                        # whole-batch-rollback-with-inflated-counters defect.
                        async with session.begin_nested():
                            res = await session.execute(stmt)
                        if res.rowcount == 1:
                            result.inserted += 1
                        else:
                            result.updated += 1
                    except Exception as e:
                        # A DB-rejected row is a failure, not a benign skip —
                        # keep the two counters independent so `failed` stays
                        # truthful instead of silently reporting 0 whenever
                        # skipped == len(errors).
                        result.failed += 1
                        result.errors.append(f"Upsert failed: {type(e).__name__}")
                        logger.error("Diavgeia upsert error=%s", type(e).__name__)

        if not dry_run:
            await session.commit()

        return result
    except Exception as exc:
        result.failed += 1
        result.errors.append(f"Scrape failed: {type(exc).__name__}")
        raise
    finally:
        logger.info("[DIAVGEIA] fetched=%d skipped=%d failed=%d",
                    result.fetched, result.skipped, result.failed)


# ─── NEA-199: Diavgeia → parliament_bills Pipeline ──────────────────────────

# Diavgeia governance_level → ekklesia GovernanceLevel mapping
_GOV_LEVEL_MAP = {
    "REGION": GovernanceLevel.REGIONAL,
    "MUNICIPALITY": GovernanceLevel.MUNICIPAL,
    "MUNICIPAL": GovernanceLevel.MUNICIPAL,
    "CENTRAL": GovernanceLevel.NATIONAL,
    "OTHER": GovernanceLevel.INSTITUTIONAL,
}

# Only these decision types are converted to votable bills
CONVERTIBLE_TYPES = {"Α.2"}


def _canonical_bill_scope(
    raw_level: str | None,
    dimos_id: int | None,
    periferia_id: int | None,
) -> tuple[GovernanceLevel, int | None, int | None]:
    """Translate raw DIAVGEIA scope without ever defaulting unknown rows to national."""
    level = _GOV_LEVEL_MAP.get(
        (raw_level or "OTHER").upper(),
        GovernanceLevel.INSTITUTIONAL,
    )
    if level == GovernanceLevel.MUNICIPAL:
        return level, dimos_id, periferia_id
    if level == GovernanceLevel.REGIONAL:
        return level, None, periferia_id
    return level, None, None


async def _sync_existing_decision_bill_scopes(session: AsyncSession) -> int:
    """Repair only geographic metadata on already converted DIAVGEIA bills."""
    result = await session.execute(text("""
        SELECT
            pb.id AS bill_id,
            pb.governance_level::text AS bill_governance_level,
            pb.dimos_id AS bill_dimos_id,
            pb.periferia_id AS bill_periferia_id,
            d.governance_level AS raw_governance_level,
            d.dimos_id AS raw_dimos_id,
            d.periferia_id AS raw_periferia_id
        FROM parliament_bills pb
        JOIN diavgeia_decisions d ON d.ada = pb.diavgeia_ada
        WHERE pb.source = 'DIAVGEIA'
    """))

    updated = 0
    for row in result.mappings().all():
        level, dimos_id, periferia_id = _canonical_bill_scope(
            row["raw_governance_level"],
            row["raw_dimos_id"],
            row["raw_periferia_id"],
        )
        current = (
            str(row["bill_governance_level"]),
            row["bill_dimos_id"],
            row["bill_periferia_id"],
        )
        expected = (level.value, dimos_id, periferia_id)
        if current == expected:
            continue

        await session.execute(text("""
            UPDATE parliament_bills
            SET governance_level = CAST(:governance_level AS governancelevel),
                dimos_id = :dimos_id,
                periferia_id = :periferia_id,
                updated_at = NOW()
            WHERE id = :bill_id
              AND source = 'DIAVGEIA'
        """), {
            "bill_id": row["bill_id"],
            "governance_level": level.value,
            "dimos_id": dimos_id,
            "periferia_id": periferia_id,
        })
        updated += 1
    return updated


def _to_naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


async def convert_decisions_to_bills(session: AsyncSession) -> dict:
    """
    Convert new Diavgeia Α.2 decisions into parliament_bills (ANNOUNCED).
    Skips decisions already imported (by diavgeia_ada).
    """
    scope_synced = await _sync_existing_decision_bill_scopes(session)

    # Find Α.2 decisions not yet in parliament_bills
    result = await session.execute(text("""
        SELECT d.ada, d.subject, d.decision_type_uid, d.organization_label,
               d.document_url, d.governance_level, d.dimos_id, d.periferia_id,
               d.publish_timestamp, d.organization_uid
        FROM diavgeia_decisions d
        WHERE d.decision_type_uid = ANY(:types)
        AND NOT EXISTS (
            SELECT 1 FROM parliament_bills pb WHERE pb.diavgeia_ada = d.ada
        )
        ORDER BY d.publish_timestamp DESC
    """), {"types": list(CONVERTIBLE_TYPES)})
    rows = result.fetchall()

    created = 0
    skipped = 0
    rejected = 0
    labels = ImportOrgLabels(resolve_org_label)

    for row in rows:
        ada, subject, type_uid, org_label, doc_url, gov_level, dimos_id, periferia_id, pub_ts, org_uid = row

        if not subject or len(subject.strip()) < 10:
            skipped += 1
            continue

        # Hash the full ADA: a prefix loses uniqueness, while a raw ADA can
        # still collide with a legacy truncated id. The new 45-char ids fit
        # String(50) and cannot overlap those shorter legacy ids. Existing
        # ids stay unchanged; the full diavgeia_ada still provides dedup.
        bill_id = f"DIAV-{hashlib.sha256(ada.encode('utf-8')).hexdigest()[:40]}"
        gov, dimos_id, periferia_id = _canonical_bill_scope(
            gov_level,
            dimos_id,
            periferia_id,
        )

        org_label = await labels.resolve(org_uid) or _clean_org_label(org_label)

        title = f"{subject.strip()}"
        pill = org_pill(org_label)

        bill = ParliamentBill(
            id=bill_id,
            title_el=title,
            pill_el=pill,
            summary_short_el=title,
            status=BillStatus.OPEN_END,
            governance_level=gov,
            parliament_url=doc_url,
            submitted_date=_to_naive_utc(pub_ts),
            dimos_id=dimos_id,
            periferia_id=periferia_id,
            source="DIAVGEIA",
            diavgeia_ada=ada,
            org_label=_clean_org_label(org_label),
            categories=["Διαύγεια", type_uid],
        )

        try:
            # Savepoint, not a full session.rollback(): a rejected row (PK
            # collision, constraint violation) must undo only itself, never
            # the bills already flushed earlier in this same run. The
            # previous session.rollback() here discarded the WHOLE
            # accumulated, uncommitted batch on a single bad row — while
            # `created` kept counting the now-reverted rows as successes.
            async with session.begin_nested():
                session.add(bill)
                await session.flush()
            created += 1
            logger.info("[NEA-199] Created bill %s from ADA %s", bill_id, ada)
        except Exception as e:
            # A DB-rejected row (constraint/PK) is a real failure, not the
            # benign "subject too short" skip above — keep them in separate
            # counters so a permanently failing row stays observable
            # (admin payload, scheduler degraded signal) instead of looking
            # identical to an ordinary skip.
            rejected += 1
            logger.warning("[NEA-199] Conversion error=%s", type(e).__name__)

    if created > 0 or scope_synced > 0:
        await commit_and_invalidate_representation(session)

    stats = {
        "created": created,
        "skipped": skipped,
        "rejected": rejected,
        "scope_synced": scope_synced,
        "total_checked": len(rows),
    }
    logger.info("[NEA-199] Conversion complete: %s", stats)
    return stats


async def backfill_diavgeia_bill_dates(session: AsyncSession) -> int:
    """Copy Diavgeia publish timestamps to imported bill activity dates.

    Existing DIAVGEIA rows predate the source-date mapping. This backfill is
    intentionally narrow: it only fills missing submitted_date for DIAVGEIA
    rows from the already stored public publish_timestamp.
    """
    result = await session.execute(text("""
        UPDATE parliament_bills pb
        SET submitted_date = dd.publish_timestamp AT TIME ZONE 'UTC'
        FROM diavgeia_decisions dd
        WHERE pb.source = 'DIAVGEIA'
          AND pb.diavgeia_ada = dd.ada
          AND pb.submitted_date IS NULL
          AND dd.publish_timestamp IS NOT NULL
        RETURNING pb.id
    """))
    rows = result.fetchall()
    if rows:
        await commit_and_invalidate_representation(session)
    return len(rows)
