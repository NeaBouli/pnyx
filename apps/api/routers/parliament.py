"""
MOD-03: Parliament Router
GET  /api/v1/bills              — Alle Gesetzentwürfe (gefiltert nach Status)
GET  /api/v1/bills/{bill_id}    — Einzelner Gesetzentwurf mit Details
POST /api/v1/bills/{bill_id}/transition — Lifecycle-Übergang (intern/admin)
GET  /api/v1/bills/trending     — Nach Relevanz-Score sortiert
"""
import logging
import os
from typing import Literal
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, text
from sqlalchemy.exc import IntegrityError
from database import get_db
from services.client_flow_cache import public_client_cache
from services.public_bill_response import public_bill_response
from rate_limit import client_flow, enforce_route_limit, generate, limiter, public_heavy, public_read

DISCOURSE_BASE = os.getenv("DISCOURSE_BASE_URL", "https://pnyx.ekklesia.gr")
from dependencies import verify_admin_key
from services.bill_visibility import is_public_bill, public_bill_with_demo_filter
from services.citizen_action_integrity import (
    build_flag_payload,
    citizen_action_timestamp_is_fresh,
)
from services.source_links import official_source_url
from services.source_freshness import get_source_freshness, bill_freshness
from services.bill_sort_date import diavgeia_safe_sort_date
from services.representation_cache import commit_and_invalidate_representation
from services.geographic_scope import validate_public_region_filters
from models import (
    ParliamentBill, BillStatus, BillStatusLog, BillRelevanceVote,
    CitizenVote, VoteChoice, GovernanceLevel, IdentityRecord, KeyStatus,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/bills", tags=["MOD-03 Parliament"])


# ─── Schemas ──────────────────────────────────────────────────────────────────

class BillSummary(BaseModel):
    id:                  str
    title_el:            str
    title_en:            str | None
    pill_el:             str | None
    pill_en:             str | None
    summary_short_el:    str | None = None
    summary_short_en:    str | None = None
    categories:          list | None
    status:              str
    governance_level:    str | None = "NATIONAL"
    parliament_vote_date: str | None
    submitted_date:       str | None = None
    parliament_url:      str | None = None
    official_source_url: str | None = None
    relevance_score:     int | None = 0
    forum_topic_id:      int | None = None
    forum_topic_url:     str | None = None
    created_at:          str | None = None
    ai_summary_reviewed: bool = False
    arweave_tx_id:       str | None = None
    consensus_score:     float | None = None
    consensus_count:     int | None = 0
    results_visibility:  str | None = "HIDDEN"
    source:              str | None = "PARLIAMENT"
    source_last_success: str | None = None
    source_blocked:      bool = False
    source_stale:        bool = True
    diavgeia_ada:        str | None = None
    flag_count:          int | None = 0
    periferia_id:        int | None = None
    dimos_id:            int | None = None

class BillDetail(BaseModel):
    id:                     str
    title_el:               str
    title_en:               str | None
    pill_el:                str | None
    pill_en:                str | None
    summary_short_el:       str | None
    summary_short_en:       str | None
    summary_long_el:        str | None
    summary_long_en:        str | None
    analysis_el:            str | None = None
    categories:             list | None
    party_votes_parliament: dict | None
    status:                 str
    governance_level:       str | None = "NATIONAL"
    parliament_vote_date:   str | None
    submitted_date:         str | None = None
    parliament_url:         str | None = None
    official_source_url:    str | None = None
    forum_topic_id:         int | None = None
    forum_topic_url:        str | None = None
    ai_summary_reviewed:    bool
    source:                 str | None = "PARLIAMENT"
    source_last_success:    str | None = None
    created_at:             str | None = None
    source_blocked:         bool = False
    source_stale:           bool = True
    diavgeia_ada:           str | None = None
    results_visibility:     str | None = "HIDDEN"
    consensus_score:        float | None = None
    consensus_count:        int | None = 0
    flag_count:             int | None = 0
    periferia_id:           int | None = None
    dimos_id:               int | None = None

class TransitionRequest(BaseModel):
    new_status: str

class BillCreateRequest(BaseModel):
    id:                   str
    title_el:             str
    title_en:             str | None = None
    pill_el:              str | None = None
    pill_en:              str | None = None
    summary_short_el:     str | None = None
    summary_short_en:     str | None = None
    categories:           list | None = None
    parliament_vote_date: str | None = None


# ─── Lifecycle Validator ───────────────────────────────────────────────────────

VALID_TRANSITIONS = {
    BillStatus.ANNOUNCED:        [BillStatus.ACTIVE],
    BillStatus.ACTIVE:           [BillStatus.WINDOW_24H],
    BillStatus.WINDOW_24H:       [BillStatus.PARLIAMENT_VOTED],
    BillStatus.PARLIAMENT_VOTED: [BillStatus.OPEN_END],
    BillStatus.OPEN_END:         [],
}

STATUS_LABELS = {
    "ANNOUNCED":        "Ανακοινώθηκε",
    "ACTIVE":           "Ανοιχτή Ψηφοφορία",
    "WINDOW_24H":       "24ω πριν την Βουλή",
    "PARLIAMENT_VOTED": "Η Βουλή αποφάσισε",
    "OPEN_END":         "Αρχείο — Ανοιχτό",
}


def _parse_status_any(status_any: str | None) -> list[BillStatus]:
    if not status_any:
        return []

    statuses: list[BillStatus] = []
    seen: set[BillStatus] = set()
    for raw_status in status_any.split(","):
        value = raw_status.strip().upper()
        if not value:
            continue
        try:
            status = BillStatus(value)
        except ValueError:
            raise HTTPException(422, f"Ungültiger Status: {raw_status.strip()}") from None
        if status not in seen:
            seen.add(status)
            statuses.append(status)
    return statuses


async def _validate_bill_filters(*, status_filter=None, status_any=None, governance=None, **kwargs):
    _parse_status_any(status_any)
    if status_filter:
        try:
            BillStatus(status_filter.upper())
        except ValueError:
            raise HTTPException(422, f"Ungültiger Status: {status_filter}") from None
    if governance:
        try:
            GovernanceLevel(governance.upper())
        except ValueError:
            raise HTTPException(422, f"Ungültige Governance-Ebene: {governance}") from None
    await validate_public_region_filters(**kwargs)


def _region_filter_conditions(
    *,
    periferia_id: int | None,
    dimos_id: int | None,
    include_institutional: bool,
):
    """Build region visibility conditions for public bill lists."""
    from sqlalchemy import and_, or_

    region_conditions = [
        or_(
            ParliamentBill.governance_level == GovernanceLevel.NATIONAL,
            ParliamentBill.governance_level.is_(None),
        ),
    ]
    if include_institutional:
        region_conditions.append(
            ParliamentBill.governance_level == GovernanceLevel.INSTITUTIONAL
        )
    if periferia_id is not None:
        region_conditions.append(
            and_(ParliamentBill.governance_level == GovernanceLevel.REGIONAL,
                 ParliamentBill.periferia_id == periferia_id)
        )
    if dimos_id is not None:
        region_conditions.append(
            and_(ParliamentBill.governance_level == GovernanceLevel.MUNICIPAL,
                 ParliamentBill.dimos_id == dimos_id)
        )
    return region_conditions


# ─── Endpoints ────────────────────────────────────────────────────────────────

@router.get("", response_model=list[BillSummary], dependencies=[Depends(enforce_route_limit)])
@client_flow
@public_client_cache(bill_schema="rows", validate=_validate_bill_filters)
async def get_bills(
    status_filter: str | None = Query(None, alias="status"),
    status_any: str | None = Query(None),
    category: str | None = Query(None),
    governance: str | None = Query(None),
    source: str | None = Query(None),
    q: str | None = Query(None, min_length=1, max_length=200),
    periferia_id: int | None = Query(None, ge=1),
    dimos_id: int | None = Query(None, ge=1),
    include_institutional: bool = Query(True),
    limit: int = Query(20, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """Gibt Gesetzentwürfe zurück, optional gefiltert nach Status/Kategorie/Governance/Source/Region."""
    from sqlalchemy import or_

    effective_date = func.coalesce(
        ParliamentBill.parliament_vote_date,
        ParliamentBill.submitted_date,
        ParliamentBill.created_at,
    )
    sort_date = diavgeia_safe_sort_date(effective_date, now=datetime.now(timezone.utc).replace(tzinfo=None))

    query = select(ParliamentBill).where(
        public_bill_with_demo_filter(),
    ).order_by(
        sort_date.desc().nullslast(),
        ParliamentBill.created_at.desc(),
    ).limit(limit).offset(offset)

    status_any_values = _parse_status_any(status_any)
    if status_any_values:
        query = query.where(ParliamentBill.status.in_(status_any_values))
    elif status_filter:
        try:
            s = BillStatus(status_filter.upper())
            query = query.where(ParliamentBill.status == s)
        except ValueError:
            raise HTTPException(422, f"Ungültiger Status: {status_filter}")

    if governance:
        try:
            governance_level = GovernanceLevel(governance.upper())
            if governance_level == GovernanceLevel.NATIONAL:
                # Historical Parliament rows predate governance_level and have
                # always been treated as nationwide by the vote policy.
                query = query.where(or_(
                    ParliamentBill.governance_level == GovernanceLevel.NATIONAL,
                    ParliamentBill.governance_level.is_(None),
                ))
            else:
                query = query.where(ParliamentBill.governance_level == governance_level)
        except ValueError:
            raise HTTPException(422, f"Ungültige Governance-Ebene: {governance}")

    if source:
        query = query.where(ParliamentBill.source == source.upper())

    if q and q.strip():
        pattern = f"%{q.strip()}%"
        query = query.where(
            or_(
                ParliamentBill.id.ilike(pattern),
                ParliamentBill.title_el.ilike(pattern),
                ParliamentBill.title_en.ilike(pattern),
                ParliamentBill.summary_short_el.ilike(pattern),
            )
        )

    # Region filter: show NATIONAL + INSTITUTIONAL + matching REGIONAL/MUNICIPAL
    if periferia_id is not None or dimos_id is not None:
        region_conditions = _region_filter_conditions(
            periferia_id=periferia_id,
            dimos_id=dimos_id,
            include_institutional=include_institutional,
        )
        query = query.where(or_(*region_conditions))

    result = await db.execute(query)
    bills = result.scalars().all()

    freshness = await get_source_freshness()
    return [BillSummary(
        **bill_freshness(freshness, b.source),
        id=b.id,
        title_el=b.title_el,
        title_en=b.title_en,
        pill_el=b.pill_el,
        pill_en=b.pill_en,
        summary_short_el=b.summary_short_el,
        summary_short_en=b.summary_short_en,
        categories=b.categories,
        status=b.status.value,
        governance_level=b.governance_level.value if b.governance_level else "NATIONAL",
        parliament_vote_date=b.parliament_vote_date.isoformat() if b.parliament_vote_date else None,
        submitted_date=b.submitted_date.isoformat() if b.submitted_date else None,
        parliament_url=b.parliament_url,
        official_source_url=official_source_url(b),
        forum_topic_id=b.forum_topic_id,
        forum_topic_url=f"{DISCOURSE_BASE}/t/{b.forum_topic_id}" if b.forum_topic_id else None,
        created_at=b.created_at.isoformat() if b.created_at else None,
        ai_summary_reviewed=b.ai_summary_reviewed or False,
        arweave_tx_id=b.arweave_tx_id,
        consensus_score=b.consensus_score,
        consensus_count=b.consensus_count or 0,
        results_visibility=b.results_visibility or "HIDDEN",
        source=b.source or "PARLIAMENT",
        diavgeia_ada=b.diavgeia_ada,
        flag_count=b.flag_count or 0,
        periferia_id=b.periferia_id,
        dimos_id=b.dimos_id,
    ) for b in bills]


@router.get("/trending", response_model=list[BillSummary], dependencies=[Depends(enforce_route_limit)])
@client_flow
@public_client_cache(bill_schema="rows", quota="60/minute")
async def get_trending(
    limit: int = Query(10, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """
    Gesetzentwürfe sortiert nach Relevanz-Score (Up/Down Votes, MOD-14).
    Nur ACTIVE + WINDOW_24H Gesetze im Trending Feed.
    """
    # Relevanz-Score: Σ(signal) pro Bill
    relevance_subq = (
        select(
            BillRelevanceVote.bill_id,
            func.sum(BillRelevanceVote.signal).label("score")
        )
        .group_by(BillRelevanceVote.bill_id)
        .subquery()
    )

    query = (
        select(ParliamentBill, relevance_subq.c.score)
        .outerjoin(relevance_subq, ParliamentBill.id == relevance_subq.c.bill_id)
        .where(ParliamentBill.status.in_([BillStatus.ACTIVE, BillStatus.WINDOW_24H]))
        .where(public_bill_with_demo_filter())
        .order_by(relevance_subq.c.score.desc().nullslast())
        .limit(limit)
    )

    result = await db.execute(query)
    rows = result.all()

    freshness = await get_source_freshness()
    return [BillSummary(
        **bill_freshness(freshness, row[0].source),
        source=row[0].source or "PARLIAMENT",
        created_at=row[0].created_at.isoformat() if row[0].created_at else None,
        id=row[0].id,
        title_el=row[0].title_el,
        title_en=row[0].title_en,
        pill_el=row[0].pill_el,
        pill_en=row[0].pill_en,
        summary_short_el=row[0].summary_short_el,
        summary_short_en=row[0].summary_short_en,
        categories=row[0].categories,
        status=row[0].status.value,
        parliament_vote_date=row[0].parliament_vote_date.isoformat() if row[0].parliament_vote_date else None,
        submitted_date=row[0].submitted_date.isoformat() if row[0].submitted_date else None,
        parliament_url=row[0].parliament_url,
        official_source_url=official_source_url(row[0]),
        relevance_score=row[1] or 0,
        forum_topic_id=row[0].forum_topic_id,
        forum_topic_url=f"{DISCOURSE_BASE}/t/{row[0].forum_topic_id}" if row[0].forum_topic_id else None,
    ) for row in rows]


@router.get("/sources/freshness", dependencies=[Depends(enforce_route_limit)])
@public_read
async def sources_freshness(request: Request = None):
    """Successful ingestion times and neutral availability flags for public sources."""
    return await get_source_freshness()


@router.get("/{bill_id}", response_model=BillDetail, dependencies=[Depends(enforce_route_limit)])
@client_flow
async def get_bill(bill_id: str, db: AsyncSession = Depends(get_db), request: Request = None):
    """Einzelner Gesetzentwurf mit vollständigen Details und KI-Zusammenfassungen."""
    result = await db.execute(
        select(ParliamentBill).where(ParliamentBill.id == bill_id)
    )
    bill = result.scalar_one_or_none()
    if not bill or not is_public_bill(bill):
        raise HTTPException(status_code=404, detail=f"Gesetz {bill_id} nicht gefunden.")

    freshness = await get_source_freshness()
    return BillDetail(
        **bill_freshness(freshness, bill.source),
        id=bill.id,
        title_el=bill.title_el,
        title_en=bill.title_en,
        pill_el=bill.pill_el,
        pill_en=bill.pill_en,
        summary_short_el=bill.summary_short_el,
        summary_short_en=bill.summary_short_en,
        summary_long_el=bill.summary_long_el,
        summary_long_en=bill.summary_long_en,
        created_at=bill.created_at.isoformat() if bill.created_at else None,
        analysis_el=getattr(bill, "analysis_el", None),
        categories=bill.categories,
        party_votes_parliament=bill.party_votes_parliament,
        status=bill.status.value,
        governance_level=bill.governance_level.value if bill.governance_level else "NATIONAL",
        parliament_vote_date=bill.parliament_vote_date.isoformat() if bill.parliament_vote_date else None,
        submitted_date=bill.submitted_date.isoformat() if bill.submitted_date else None,
        parliament_url=bill.parliament_url,
        official_source_url=official_source_url(bill),
        forum_topic_id=bill.forum_topic_id,
        forum_topic_url=f"{DISCOURSE_BASE}/t/{bill.forum_topic_id}" if bill.forum_topic_id else None,
        ai_summary_reviewed=bill.ai_summary_reviewed or False,
        source=bill.source or "PARLIAMENT",
        diavgeia_ada=bill.diavgeia_ada,
        results_visibility=bill.results_visibility or "HIDDEN",
        consensus_score=bill.consensus_score,
        consensus_count=bill.consensus_count or 0,
        flag_count=bill.flag_count or 0,
        periferia_id=bill.periferia_id,
        dimos_id=bill.dimos_id,
    )


@router.get("/{bill_id}/summary", dependencies=[Depends(enforce_route_limit)])
@generate
@public_bill_response("point")
async def get_bill_summary(
    request: Request,
    bill_id: str,
    lang: Literal["el", "en"] = "el",
    db: AsyncSession = Depends(get_db),
):
    """AI-generated plain-language bill summary (cached in Redis 7d)."""
    import redis.asyncio as aioredis
    import os
    from services.ollama_service import summarize_bill
    from services.content_provenance import OfficialText, accepted_generated_text

    # Get bill
    result = await db.execute(
        select(ParliamentBill).where(ParliamentBill.id == bill_id)
    )
    bill = result.scalar_one_or_none()
    if not bill or not is_public_bill(bill):
        raise HTTPException(status_code=404, detail=f"Bill {bill_id} not found")

    stored_summary = bill.summary_short_el if lang == "el" else (bill.summary_short_en or bill.summary_short_el)
    stored_pill = bill.pill_el if lang == "el" else (bill.pill_en or bill.pill_el)
    for candidate in (stored_summary, stored_pill):
        if candidate and "[unknown:" not in candidate:
            return {"bill_id": bill_id, "summary": candidate, "cached": False, "lang": lang, "source": "db"}

    if (bill.source or "PARLIAMENT") == "DIAVGEIA":
        fallback = (
            "Δεν υπάρχει ακόμα ελεγμένη σύνοψη για αυτή την πράξη. Δείτε το επίσημο κείμενο στη Διαύγεια."
            if lang == "el"
            else "No reviewed summary is available yet. See the official Diavgeia source text."
        )
        return {"bill_id": bill_id, "summary": fallback, "cached": False, "lang": lang, "source": "fallback"}

    # Redis cache only applies to generated Parliament summaries.
    redis_url = os.getenv("REDIS_URL", "redis://redis:6379")
    r = aioredis.from_url(redis_url, decode_responses=True)
    cache_key = f"bill_summary:{bill_id}:{lang}"
    try:
        cached = await r.get(cache_key)
        if cached and accepted_generated_text(cached, field=f"summary_short_{lang}", bill_id=bill_id):
            return {"bill_id": bill_id, "summary": cached, "cached": True, "lang": lang, "source": "cache"}
    except Exception:
        pass

    title = bill.title_el if lang == "el" else (bill.title_en or bill.title_el)
    content = bill.summary_long_el if lang == "el" else (bill.summary_long_en or bill.summary_long_el or "")
    pill = bill.pill_el if lang == "el" else (bill.pill_en or bill.pill_el or "")

    summary = await summarize_bill(
        title, content or "", lang,
        pill=pill or "",
        status=bill.status.value if bill.status else "",
        categories=bill.categories or [],
        bill_id=bill_id,
    )
    if isinstance(summary, OfficialText):
        return {"bill_id": bill_id, "summary": summary, "cached": False, "lang": lang, "source": "fallback"}
    summary = accepted_generated_text(summary, field=f"summary_short_{lang}", bill_id=bill_id)
    if not summary:
        raise HTTPException(status_code=503, detail="Summary temporarily unavailable")

    # Cache 7 days
    try:
        await r.setex(cache_key, 604800, summary)
    except Exception:
        pass

    return {"bill_id": bill_id, "summary": summary, "cached": False, "lang": lang, "source": "generated"}


class FlagRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nullifier_hash: str = Field(..., pattern=r"^[0-9a-fA-F]{64}$")
    timestamp_ms:   int = Field(..., ge=0, le=9_007_199_254_740_991)
    signature_hex:  str = Field(..., pattern=r"^[0-9a-fA-F]{128}$")


def _integrity_error_sqlstate(exc: IntegrityError) -> str | None:
    """Read PostgreSQL SQLSTATE through SQLAlchemy's asyncpg wrapper layers."""
    orig = exc.orig
    for candidate in (
        orig,
        getattr(orig, "__cause__", None),
        getattr(orig, "__context__", None),
    ):
        if candidate is None:
            continue
        sqlstate = getattr(candidate, "sqlstate", None) or getattr(
            candidate, "pgcode", None,
        )
        if sqlstate:
            return str(sqlstate)
    return None


@router.post("/{bill_id}/flag")
# Fixed scope: SlowAPI keys by URL, so a per-path limit would let rotating
# bill IDs mint fresh buckets. Same shared HMAC-IP key, 120/min.
@limiter.shared_limit("120/minute", scope="bill-flag")
async def flag_bill(
    bill_id: str,
    req: FlagRequest,
    db: AsyncSession = Depends(get_db),
    *,
    request: Request = None,
):
    """Flag a bill as irrelevant/spam. One flag per ACTIVE identity (signed)."""
    from keypair import verify_signature

    if not citizen_action_timestamp_is_fresh(req.timestamp_ms):
        raise HTTPException(401, "Μη έγκυρη υπογραφή.")

    # Verify identity and Ed25519 proof over the canonical flag payload.
    # Missing and revoked identities share the invalid-signature response.
    id_result = await db.execute(
        select(IdentityRecord).where(
            IdentityRecord.nullifier_hash == req.nullifier_hash,
            IdentityRecord.status == KeyStatus.ACTIVE,
        )
    )
    identity = id_result.scalar_one_or_none()
    payload = build_flag_payload(bill_id, req.nullifier_hash, req.timestamp_ms)
    if identity is None or not verify_signature(
        identity.public_key_hex, payload, req.signature_hex,
    ):
        raise HTTPException(401, "Μη έγκυρη υπογραφή.")

    bill = await db.get(ParliamentBill, bill_id)
    if not bill or not is_public_bill(bill):
        raise HTTPException(404, f"Το νομοσχέδιο {bill_id} δεν βρέθηκε.")

    # Insert flag (unique per user+bill). Only the expected unique conflict
    # maps to 409; other database failures must not be masked as duplicates.
    try:
        await db.execute(text(
            "INSERT INTO bill_flags (nullifier_hash, bill_id) VALUES (:nh, :bid)"
        ), {"nh": req.nullifier_hash, "bid": bill_id})
        await db.execute(text(
            "UPDATE parliament_bills SET flag_count = flag_count + 1 WHERE id = :bid"
        ), {"bid": bill_id})
        await commit_and_invalidate_representation(db)
    except IntegrityError as exc:
        await db.rollback()
        if _integrity_error_sqlstate(exc) != "23505":
            raise
        raise HTTPException(409, "Έχετε ήδη αναφέρει αυτό το νομοσχέδιο.")
    except Exception:
        await db.rollback()
        raise

    return {"success": True, "bill_id": bill_id, "message": "Η αναφορά καταγράφηκε."}


@router.post("/{bill_id}/transition", dependencies=[Depends(enforce_route_limit)])
@public_heavy
async def transition_bill(
    bill_id: str,
    req: TransitionRequest,
    _auth: bool = Depends(verify_admin_key),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """
    Lifecycle-Übergang eines Gesetzentwurfs.
    Nur valide Übergänge laut VALID_TRANSITIONS erlaubt.
    """

    result = await db.execute(
        select(ParliamentBill).where(ParliamentBill.id == bill_id)
    )
    bill = result.scalar_one_or_none()
    if not bill:
        raise HTTPException(status_code=404, detail=f"Gesetz {bill_id} nicht gefunden.")

    try:
        new_status = BillStatus(req.new_status.upper())
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Ungültiger Status: {req.new_status}")

    allowed = VALID_TRANSITIONS.get(bill.status, [])
    if new_status not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"Übergang {bill.status.value} → {new_status.value} nicht erlaubt. "
                   f"Erlaubt: {[s.value for s in allowed]}"
        )

    old_status = bill.status
    bill.status = new_status
    bill.status_changed_at = datetime.now(timezone.utc).replace(tzinfo=None)

    # Audit-Log
    log = BillStatusLog(
        bill_id=bill_id,
        from_status=old_status.value,
        to_status=new_status.value,
    )
    db.add(log)
    await commit_and_invalidate_representation(db)

    # MOD-08: Arweave Auto-Publish bei PARLIAMENT_VOTED
    arweave_tx_id = None
    if new_status == BillStatus.PARLIAMENT_VOTED:
        try:
            from services.bill_lifecycle import _hook_arweave_snapshot

            await _hook_arweave_snapshot(db, bill)
            if bill.arweave_tx_id:
                await commit_and_invalidate_representation(db)
                arweave_tx_id = bill.arweave_tx_id
                logger.info("[MOD-08] Arweave TX: %s", arweave_tx_id)
        except Exception as arweave_err:
            logger.error(f"[MOD-08] Arweave publish error: {arweave_err}")

    # MOD-07: Notification publishen
    try:
        from routers.notifications import publish_bill_event
        await publish_bill_event("bill.status_changed", bill_id, {
            "old_status": old_status.value,
            "new_status": new_status.value,
            "label_el": STATUS_LABELS.get(new_status.value, new_status.value),
        }, db=db)
    except Exception as notify_err:
        logger.warning(f"[MOD-07] Notification failed: {notify_err}")

    return {
        "success": True,
        "bill_id": bill_id,
        "from": old_status.value,
        "to": new_status.value,
        "label_el": STATUS_LABELS.get(new_status.value, new_status.value),
        "changed_at": datetime.now(timezone.utc).isoformat(),
        "arweave_tx_id": arweave_tx_id,
    }


@router.post("/admin/create", dependencies=[Depends(enforce_route_limit)])
@public_heavy
async def create_bill(
    req: BillCreateRequest,
    _auth: bool = Depends(verify_admin_key),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """Admin: Neuen Gesetzentwurf anlegen."""

    existing = await db.execute(
        select(ParliamentBill).where(ParliamentBill.id == req.id)
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail=f"Gesetz {req.id} existiert bereits.")

    vote_date = None
    if req.parliament_vote_date:
        vote_date = datetime.fromisoformat(req.parliament_vote_date)

    bill = ParliamentBill(
        id=req.id,
        title_el=req.title_el,
        title_en=req.title_en,
        pill_el=req.pill_el,
        pill_en=req.pill_en,
        summary_short_el=req.summary_short_el or req.title_el,
        summary_short_en=req.summary_short_en,
        categories=req.categories,
        parliament_vote_date=vote_date,
        status=BillStatus.ANNOUNCED,
    )
    db.add(bill)
    await commit_and_invalidate_representation(db)
    return {"success": True, "bill_id": req.id, "status": "ANNOUNCED"}
