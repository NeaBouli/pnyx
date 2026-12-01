"""
MOD-04: CitizenVote Router
POST /api/v1/vote               — Stimme abgeben (Ed25519 signiert)
PUT  /api/v1/vote/{bill_id}/correct — Einmalige Korrektur (nur WINDOW_24H)
GET  /api/v1/vote/{bill_id}/results — Ergebnisse + Divergence Score
POST /api/v1/vote/{bill_id}/relevance — Up/Down Relevanz (MOD-14)
"""
import hashlib
import hmac
import json
import gc
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Header, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, model_serializer
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import and_, or_, select, func, union, update, text
from sqlalchemy.exc import IntegrityError

from services.representation_cache import commit_and_invalidate_representation
from services.client_flow_cache import public_policy_key, results_cache, with_cache_db
from services.public_bill_response import capture_public_bill_body, public_bill_response, serve_public_bill_body
from database import get_db
from rate_limit import client_flow, enforce_route_limit, limiter, public_heavy
from models import (
    CITIZEN_VOTE_NULLIFIER_UNIQUE_INDEX,
    CitizenVote, VoteChoice, IdentityRecord, KeyStatus,
    ParliamentBill, BillStatus, BillRelevanceVote, GovernanceLevel, ZkVoteReceipt
)
from services.source_links import official_source_url, parliament_attribution_fields
from services.bill_visibility import (
    is_public_bill,
    public_bill_filter,
    public_bill_raw_sql,
    results_hidden,
    results_visible_filter,
    results_visible_raw_sql,
)
from services.citizen_action_integrity import (
    build_vote_status_read_payload,
    citizen_action_timestamp_is_fresh,
    vote_status_require_signed,
)
from services.zk_tier_lock import (
    VoteScopeType,
    canonical_vote_scope_id,
    tier1_vote_blocked_by_zk_lock,
)
from services.zk_vote_aggregation import aggregate_bill_vote_totals
from services.small_cell import suppress_public_cells, small_cell_k
from services.vote_scope import ScopeAction, ensure_bill_scope_allowed

import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../../packages/crypto"))
sys.path.insert(0, "/packages/crypto")  # Docker container path
from keypair import verify_signature
from crypto.nullifier import (
    PROTO_VERSION as TIER1_PROTO_VERSION,
    Tier1CryptoBackendError,
    VotePayload as Tier1VotePayload,
    validate_vote as validate_tier1_vote,
)

router = APIRouter(prefix="/api/v1/vote", tags=["MOD-04 CitizenVote"])

logger = logging.getLogger(__name__)

# ─── Repräsentativität ───────────────────────────────────────────────────────

GREECE_ELIGIBLE_VOTERS = 9_900_000
GREECE_POPULATION = 10_400_000
VOTES_IN_PROGRESS_THRESHOLD_ENV = "VOTES_IN_PROGRESS_THRESHOLD"
ZK_TIER1_GUARD_ENABLED_ENV = "ZK_TIER1_GUARD_ENABLED"

def compute_representativity(
    total_votes: int,
    *,
    eligible_voters: int | None = GREECE_ELIGIBLE_VOTERS,
    population: int | None = GREECE_POPULATION,
    scope_label_el: str = "Επικράτεια",
) -> dict:
    """Compute participation without inventing local eligible-voter counts."""
    participation_pct = (
        round(total_votes / eligible_voters * 100, 4)
        if eligible_voters and eligible_voters > 0
        else None
    )
    population_pct = (
        round(total_votes / population * 100, 4)
        if population and population > 0
        else None
    )
    basis_pct = participation_pct

    base = {
        "total_votes": total_votes,
        "eligible_voters": eligible_voters,
        "population": population,
        "participation_pct": participation_pct,
        "population_pct": population_pct,
        "scope_label_el": scope_label_el,
    }
    if total_votes == 0:
        return {
            **base,
            "level": "none",
            "color": "#94a3b8",
            "label_el": "Δεν υπάρχουν ψήφοι",
            "is_representative": False,
            "score": 0,
            "headline_el": "Δεν υπάρχουν ακόμη ψήφοι για αυτή την εμβέλεια.",
        }
    if eligible_voters is None and population_pct is not None:
        return {
            **base,
            "level": "population_coverage",
            "color": "#64748b",
            "label_el": "Κάλυψη πληθυσμού",
            "is_representative": False,
            "score": 0,
            "headline_el": (
                f"Οι ψήφοι αντιστοιχούν στο {population_pct:.4f}% του πληθυσμού "
                f"({scope_label_el}). Δεν υπάρχουν ακόμη επίσημα τοπικά στοιχεία "
                "εκλογικού σώματος, επομένως δεν υπολογίζεται αντιπροσωπευτικότητα."
            ),
        }
    if basis_pct is None:
        return {
            **base,
            "level": "unknown",
            "color": "#94a3b8",
            "label_el": "Δεν υπάρχει βάση σύγκρισης",
            "is_representative": False,
            "score": 0,
            "headline_el": "Δεν υπάρχουν διαθέσιμα στοιχεία πληθυσμού ή εκλογικού σώματος.",
        }

    pct = basis_pct

    if pct >= 1.0:
        level, color, label = "very_high", "#2563eb", "Πολύ Υψηλή Συμμετοχή"
    elif pct >= 0.5:
        level, color, label = "high", "#22c55e", "Υψηλή Συμμετοχή"
    elif pct >= 0.1:
        level, color, label = "medium", "#f59e0b", "Μέτρια Συμμετοχή"
    elif pct >= 0.01:
        level, color, label = "low", "#f97316", "Χαμηλή Συμμετοχή"
    else:
        level, color, label = "very_low", "#ef4444", "Πολύ Χαμηλή Συμμετοχή"

    # A legal representativity claim requires an eligible-voter denominator.
    is_rep = participation_pct is not None and participation_pct >= 0.5
    score = min(100, round(pct / 1.0 * 100, 1))

    headline = (
        f"Η συμμετοχή ({participation_pct:.3f}% των εκλογέων) "
        f"{'καθιστά τα αποτελέσματα αντιπροσωπευτικά' if is_rep else 'δεν είναι ακόμη αρκετά αντιπροσωπευτική'}."
    )

    return {
        **base,
        "level": level, "color": color, "label_el": label,
        "is_representative": is_rep, "score": score,
        "headline_el": headline,
    }


async def representativity_for_bill(
    db: AsyncSession,
    bill: ParliamentBill,
    total_votes: int,
) -> dict:
    level = getattr(bill, "governance_level", None) or GovernanceLevel.NATIONAL
    if level == GovernanceLevel.NATIONAL:
        return compute_representativity(total_votes)
    if level == GovernanceLevel.MUNICIPAL and getattr(bill, "dimos_id", None):
        result = await db.execute(
            text("SELECT population FROM dimos WHERE id = :dimos_id AND is_active IS TRUE"),
            {"dimos_id": bill.dimos_id},
        )
        population = result.scalar_one_or_none()
        return compute_representativity(
            total_votes,
            eligible_voters=None,
            population=population,
            scope_label_el="Δήμος",
        )
    if level == GovernanceLevel.REGIONAL and getattr(bill, "periferia_id", None):
        async def load_population(db=db):
            result = await db.execute(
                text(
                    "SELECT COALESCE(SUM(population), 0) FROM dimos "
                    "WHERE periferia_id = :periferia_id AND is_active IS TRUE"
                ),
                {"periferia_id": bill.periferia_id},
            )
            return result.scalar_one_or_none() or None

        population = await results_cache.get_or_fill(
            ("regional-population", bill.periferia_id, public_policy_key()), load_population,
            background_factory=lambda: with_cache_db(load_population),
        )
        return compute_representativity(
            total_votes,
            eligible_voters=None,
            population=population,
            scope_label_el="Περιφέρεια",
        )
    return compute_representativity(
        total_votes,
        eligible_voters=None,
        population=None,
        scope_label_el="Θεσμική εμβέλεια",
    )


def votes_in_progress_threshold() -> int:
    """Return configured landing threshold; invalid values fall back to 50."""
    raw = os.getenv(VOTES_IN_PROGRESS_THRESHOLD_ENV, "50")
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 50


def zk_tier1_guard_enabled() -> bool:
    return os.getenv(ZK_TIER1_GUARD_ENABLED_ENV, "false").lower() == "true"


async def raise_if_zk_tier1_locked(
    db: AsyncSession,
    *,
    bill_id: str,
    bill_source: str | None,
    nullifier_hash: str,
) -> None:
    if (bill_source or "PARLIAMENT") != "PARLIAMENT":
        return
    if not zk_tier1_guard_enabled():
        return

    server_salt = os.getenv("SERVER_SALT", "")
    try:
        vote_scope_id = canonical_vote_scope_id(VoteScopeType.BILL, bill_id)
        blocked = await tier1_vote_blocked_by_zk_lock(
            db,
            server_salt=server_salt,
            vote_scope_id=vote_scope_id,
            tier1_nullifier_hash=nullifier_hash,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ZK tier-lock guard is not configured.",
        ) from exc

    if blocked:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Έχετε ενεργοποιήσει τη διαδρομή Semaphore ZK για αυτή την ψηφοφορία. "
                "Η κανονική διαδρομή ψήφου είναι κλειδωμένη για το συγκεκριμένο αντικείμενο."
            ),
        )


def vote_percent(count: int, total: int) -> int:
    return round(count / total * 100) if total > 0 else 0


# ─── Schemas ──────────────────────────────────────────────────────────────────

class VoteRequest(BaseModel):
    nullifier_hash: str  = Field(..., min_length=64, max_length=64)
    bill_id:        str
    vote:           str  = Field(..., description="YES | NO | ABSTAIN | UNKNOWN")
    signature_hex:  str  = Field(..., description="Ed25519 Signatur des Payloads")
    # Tier-1 fields (ADR-022) — optional for backward compat
    pk_eph:         str | None = Field(None, description="Ephemeral public key (64 hex)")
    vote_nullifier: str | None = Field(None, description="Bill-specific nullifier (64 hex)")
    linkage_tag:    str | None = Field(None, description="Anti-double-vote proof (64 hex)")
    timestamp_ms:   int | None = Field(None, description="Millisecond timestamp")
    tier1_signature_hex: str | None = Field(
        None,
        description="Tier-1 Ed25519 signature by pk_eph over the canonical ADR-022 payload (128 hex)",
    )

    def tier1_fields(self) -> tuple[str | int | None, ...]:
        return _tier1_request_fields(self)

class VoteResponse(BaseModel):
    success:    bool
    message:    str
    bill_id:    str
    vote:       str

class VoteStatusResponse(BaseModel):
    bill_id:        str
    status:         str
    has_voted:      bool
    vote:           str | None = None
    is_correction:  bool = False
    can_correct:    bool = False

class DivergenceResult(BaseModel):
    score:             float
    label_el:          str
    citizen_majority:  str
    parliament_result: str | None
    headline_el:       str

class BillResults(BaseModel):
    bill_id:          str
    title_el:         str
    status:           str
    source:           str | None = "PARLIAMENT"
    pill_el:          str | None = None
    summary_short_el: str | None = None
    summary_long_el:  str | None = None
    ai_summary_reviewed: bool = False
    parliament_url:   str | None = None
    official_source_url: str | None = None
    created_at: str | None = None
    submitted_date: str | None = None
    source_last_success: str | None = None
    diavgeia_ada:     str | None = None
    total_votes:      int | None
    tier1_vote_count: int | None = 0
    zk_vote_count:    int | None = 0
    yes_count:        int | None
    no_count:         int | None
    abstain_count:    int | None
    unknown_count:    int | None
    yes_percent:      float | None
    no_percent:       float | None
    abstain_percent:  float | None
    unknown_percent:  float | None
    suppressed:       bool = False
    suppression_k:    int = 0
    divergence:       DivergenceResult | None
    representativity: dict | None = None
    results_hidden:   bool = False
    parliament_vote_date: str | None = None
    disclaimer_el:    str

    @model_serializer(mode="wrap")
    def serialize_public_results(self, handler):
        data = handler(self)
        if not small_cell_k():
            data.pop("suppressed", None)
            data.pop("suppression_k", None)
        return data

class RelevanceRequest(BaseModel):
    nullifier_hash: str
    signal:         int  = Field(..., description="+1 wichtig / -1 unwichtig")
    signature_hex:  str  = Field(..., description="Ed25519 Signatur: relevance:{bill_id}:{signal}:{nullifier_hash}")


def publish_bill_results(result: BillResults, *, publishable: bool | None = None) -> BillResults:
    published = suppress_public_cells(
        result.model_dump(),
        choices=("yes_count", "no_count", "abstain_count", "unknown_count"),
        total="total_votes",
        percentages=("yes_percent", "no_percent", "abstain_percent", "unknown_percent"),
        partitions=("tier1_vote_count", "zk_vote_count"),
        derived=("divergence",),
        public_source_total=result.zk_vote_count or 0, publishable=publishable,
    )
    if published["total_votes"] is None:
        published["representativity"] = None
    return BillResults(**published)


# ─── Divergence Score ─────────────────────────────────────────────────────────

def compute_divergence(
    yes: int, no: int, abstain: int,
    parliament_votes: dict | None,
    unknown: int = 0,
) -> DivergenceResult | None:
    """
    Berechnet die Abweichung zwischen Bürgermehrheit und Parlamentsentscheid.
    Nur wenn parliament_votes vorhanden (PARLIAMENT_VOTED oder OPEN_END).
    """
    total = yes + no + abstain + unknown
    if total == 0 or not parliament_votes:
        return None

    citizen_yes_pct = yes / total

    # Parlamentsmehrheit: ΝΑΙ-Stimmen / Gesamtstimmen Parteien
    yes_parties = sum(1 for v in parliament_votes.values() if v in ["ΝΑΙ", "YES"])
    total_parties = len(parliament_votes)
    parliament_passed = yes_parties > total_parties / 2 if total_parties > 0 else None

    if parliament_passed is None:
        return None

    parliament_for = 1.0 if parliament_passed else 0.0
    score = abs(citizen_yes_pct - parliament_for)

    citizen_majority = "ΥΠΕΡ" if citizen_yes_pct > 0.5 else "ΚΑΤΑ"
    parl_result = "ΕΓΚΡΙΘΗΚΕ" if parliament_passed else "ΑΠΟΡΡΙΦΘΗΚΕ"

    if score > 0.4:
        label = "Έντονη Απόκλιση"
        against_pct = round((1 - citizen_yes_pct) * 100)
        headline = (
            f"{against_pct}% των πολιτών ΚΑΤΑ — "
            f"η Βουλή {parl_result} παρόλα αυτά."
            if not parliament_passed == (citizen_yes_pct > 0.5)
            else f"Πολίτες και Βουλή σε αντίθεση ({against_pct}% vs Βουλή)."
        )
    elif score > 0.2:
        label = "Μέτρια Απόκλιση"
        headline = "Μέτρια διαφορά μεταξύ πολιτών και Βουλής."
    else:
        label = "Σύγκλιση"
        headline = "Πολίτες και Βουλή σε γενική συμφωνία."

    return DivergenceResult(
        score=round(score, 3),
        label_el=label,
        citizen_majority=citizen_majority,
        parliament_result=parl_result,
        headline_el=headline,
    )


# ─── Tier-1 (ADR-022) ─────────────────────────────────────────────────────────

TIER1_REJECT_STATUS = {
    "DUPLICATE_VOTE": status.HTTP_409_CONFLICT,
    "INVALID_SIGNATURE": status.HTTP_401_UNAUTHORIZED,
}
TIER1_DUPLICATE_DETAIL = "Μη έγκυρη ψήφος Tier-1 (DUPLICATE_VOTE). Η ψήφος απορρίφθηκε."
_HEX64 = re.compile(r"[0-9a-fA-F]{64}")
# Expected PostgreSQL unique conflicts of a vote write; every other error is re-raised.
_PG_UNIQUE_VIOLATION = "23505"
_CITIZEN_VOTE_UNIQUE = "uq_one_vote_per_citizen"


@dataclass(frozen=True)
class Tier1Fields:
    """Verified Tier-1 metadata in canonical (lowercase hex) storage form."""

    pk_eph: str
    vote_nullifier: str
    linkage_tag: str
    timestamp_ms: int


def _tier1_request_fields(req: "VoteRequest | CorrectionRequest") -> tuple[str | int | None, ...]:
    return (
        req.pk_eph,
        req.vote_nullifier,
        req.linkage_tag,
        req.timestamp_ms,
        req.tier1_signature_hex,
    )


def _tier1_requested(req: "VoteRequest | CorrectionRequest") -> bool:
    return any(field is not None for field in _tier1_request_fields(req))


def tier1_metadata_accepted() -> bool:
    """ADR-006 D6: Tier-1 metadata proves no link to an enrolled root or
    commitment, so it is ignored (not validated, not stored) unless explicitly
    re-enabled. The mandatory identity signature still authorises the vote."""
    return os.getenv("TIER1_METADATA_ACCEPTED", "false").strip().lower() == "true"


def _tier1_effective(req: "VoteRequest | CorrectionRequest") -> bool:
    if not _tier1_requested(req):
        return False
    if not tier1_metadata_accepted():
        logger.info("Tier-1 metadata ignored (ADR-006 D6)")
        return False
    return True


async def _tier1_vote_nullifier_used(
    db: AsyncSession,
    *,
    vote_nullifier: str,
    nullifier_hash: str,
    bill_id: str,
) -> bool:
    """True if another vote row (not this citizen's row for this bill) holds the nullifier.

    Fast path only; the case-insensitive unique index is the atomic invariant.
    """
    result = await db.execute(
        select(CitizenVote.id)
        .where(
            func.lower(CitizenVote.vote_nullifier) == vote_nullifier.lower(),
            or_(
                CitizenVote.nullifier_hash != nullifier_hash,
                CitizenVote.bill_id != bill_id,
            ),
        )
        .limit(1)
    )
    return result.scalar_one_or_none() is not None


async def _enforce_tier1_vote(
    db: AsyncSession,
    req: "VoteRequest | CorrectionRequest",
    *,
    bill_id: str,
    vote_choice: VoteChoice,
) -> Tier1Fields:
    """Fail closed on any incomplete, invalid or unverifiable Tier-1 payload."""
    if any(field is None for field in _tier1_request_fields(req)):
        raise HTTPException(
            status_code=400,
            detail="Ελλιπή στοιχεία Tier-1. Η ψήφος απορρίφθηκε.",
        )
    # Strict hex before canonicalisation: bytes.fromhex() tolerates whitespace,
    # which would let two spellings of one nullifier reach storage.
    for value in (req.pk_eph, req.vote_nullifier, req.linkage_tag):
        if not _HEX64.fullmatch(value):
            logger.warning("Tier-1 vote rejected: INVALID_HEX")
            raise HTTPException(
                status_code=400,
                detail="Μη έγκυρη ψήφος Tier-1 (INVALID_HEX). Η ψήφος απορρίφθηκε.",
            )

    used_nullifiers: set[str] = set()
    if await _tier1_vote_nullifier_used(
        db,
        vote_nullifier=req.vote_nullifier,
        nullifier_hash=req.nullifier_hash,
        bill_id=bill_id,
    ):
        used_nullifiers.add(req.vote_nullifier)

    payload = Tier1VotePayload(
        bill_id=bill_id,
        choice=vote_choice.value,
        pk_eph=req.pk_eph,
        vote_nullifier=req.vote_nullifier,
        linkage_tag=req.linkage_tag,
        signature=req.tier1_signature_hex,
        timestamp_ms=req.timestamp_ms,
        version=TIER1_PROTO_VERSION,
    )
    try:
        error = validate_tier1_vote(payload, used_nullifiers)
    except Tier1CryptoBackendError as exc:
        # Operational fault, not an invalid vote: log type only (no key material/PII).
        logger.error("Tier-1 verifier backend failure: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Η επαλήθευση Tier-1 δεν είναι διαθέσιμη. Η ψήφος δεν καταχωρήθηκε.",
        ) from exc

    if error is not None:
        logger.warning("Tier-1 vote rejected: %s", error.code)
        raise HTTPException(
            status_code=TIER1_REJECT_STATUS.get(error.code, status.HTTP_400_BAD_REQUEST),
            detail=f"Μη έγκυρη ψήφος Tier-1 ({error.code}). Η ψήφος απορρίφθηκε.",
        )

    return Tier1Fields(
        pk_eph=req.pk_eph.lower(),
        vote_nullifier=req.vote_nullifier.lower(),
        linkage_tag=req.linkage_tag.lower(),
        timestamp_ms=req.timestamp_ms,
    )


def _ensure_same_tier(existing: CitizenVote, tier1: Tier1Fields | None) -> None:
    """A vote change keeps its tier: no silent Tier-0 <-> Tier-1 conversion.

    A Tier-1 change needs a freshly signed payload for the new choice; replaying
    the stored (or an older) payload is refused.
    """
    if not tier1_metadata_accepted():
        # ADR-006 D6: Tier-1 metadata proves nothing, so a change converts a
        # stored Tier-1 row into an ordinary signed vote (the mandatory identity
        # signature has authorised it) instead of locking it forever.
        if existing.vote_nullifier is not None:
            logger.info("Tier-1 row converted to Tier-0 on change (ADR-006 D6)")
            existing.pk_eph = None
            existing.vote_nullifier = None
            existing.linkage_tag = None
            existing.timestamp_ms = None
        return
    existing_is_tier1 = existing.vote_nullifier is not None
    if existing_is_tier1 != (tier1 is not None):
        logger.warning("Vote change rejected: TIER_MISMATCH")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Η αλλαγή ψήφου πρέπει να γίνει με την ίδια διαδρομή ψήφου (Tier). "
                   "Η ψήφος δεν άλλαξε.",
        )
    if tier1 is not None and (
        existing.timestamp_ms is None
        or tier1.timestamp_ms <= existing.timestamp_ms
    ):
        logger.warning("Vote change rejected: STALE_PAYLOAD")
        raise HTTPException(
            status_code=400,
            detail="Μη έγκυρη ψήφος Tier-1 (STALE_PAYLOAD). Η ψήφος δεν άλλαξε.",
        )


def _apply_tier1_fields(vote: CitizenVote, tier1: Tier1Fields | None) -> None:
    if tier1 is None:
        return
    vote.pk_eph = tier1.pk_eph
    vote.vote_nullifier = tier1.vote_nullifier
    vote.linkage_tag = tier1.linkage_tag
    vote.timestamp_ms = tier1.timestamp_ms


def _unique_violation_name(exc: IntegrityError) -> str | None:
    """Constraint/index name of a PostgreSQL 23505, else None.

    asyncpg exposes sqlstate/constraint_name on the driver error (the __cause__
    of SQLAlchemy's adapted error); psycopg exposes pgcode and diag.
    """
    orig = exc.orig
    for candidate in (orig, getattr(orig, "__cause__", None)):
        if candidate is None:
            continue
        sqlstate = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        constraint = getattr(candidate, "constraint_name", None) or getattr(
            getattr(candidate, "diag", None), "constraint_name", None
        )
        if sqlstate == _PG_UNIQUE_VIOLATION and constraint:
            return constraint
    return None


async def _commit_vote_write(db: AsyncSession) -> None:
    """Commit one vote mutation atomically; map only the expected conflicts to 409.

    Every failure rolls the whole transaction back, so vote and Tier-1 fields are
    written together or not at all. Foreign integrity errors stay unmasked.
    """
    try:
        await commit_and_invalidate_representation(db)
    except IntegrityError as exc:
        await db.rollback()
        name = _unique_violation_name(exc)
        if name == CITIZEN_VOTE_NULLIFIER_UNIQUE_INDEX:
            logger.warning("Tier-1 vote rejected: DUPLICATE_VOTE (unique index)")
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=TIER1_DUPLICATE_DETAIL,
            ) from None
        if name == _CITIZEN_VOTE_UNIQUE:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Η ψήφος έχει ήδη καταχωρηθεί.",
            ) from None
        raise
    except BaseException:
        await db.rollback()
        raise


# ─── Endpoints ────────────────────────────────────────────────────────────────

@router.post("", response_model=VoteResponse)
@client_flow
@limiter.limit("120/minute")
async def submit_vote(
    req: VoteRequest,
    db: AsyncSession = Depends(get_db),
    *,
    request: Request = None,
):
    """
    Kernfunktion: Bürger-Abstimmung zu einem Parlamentsbeschluss.

    Sicherheitskette:
    1. Nullifier muss ACTIVE sein
    2. Bill muss in ACTIVE oder WINDOW_24H sein
    3. Ed25519 Signatur muss gültig sein
    4. UNIQUE(nullifier_hash, bill_id) verhindert Doppelstimme auf DB-Ebene

    Stimmänderung:
    - ACTIVE: keine Änderung (Stimme gesperrt)
    - WINDOW_24H: identische Wiederholung ohne Änderung; Korrektur nur über /correct
    """
    # HTTP requests receive an injected Request; the default preserves existing
    # direct unit calls with the limiter disabled. Shared HMAC-IP buckets allow
    # 120/min for carrier NAT; identity/signature/nullifier checks stay unchanged.
    # 1. Identity prüfen
    id_result = await db.execute(
        select(IdentityRecord).where(
            IdentityRecord.nullifier_hash == req.nullifier_hash,
            IdentityRecord.status == KeyStatus.ACTIVE
        )
    )
    identity = id_result.scalar_one_or_none()
    if not identity:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Δεν έχετε επαληθευτεί ή το κλειδί σας έχει ανακληθεί. Παρακαλώ επαληθεύστε ξανά."
        )

    # 2. Bill-Status prüfen
    bill_query = select(ParliamentBill).where(ParliamentBill.id == req.bill_id)
    if zk_tier1_guard_enabled():
        bill_query = bill_query.with_for_update()
    bill_result = await db.execute(bill_query)
    bill = bill_result.scalar_one_or_none()
    if not bill or not is_public_bill(bill):
        raise HTTPException(status_code=404, detail=f"Το νομοσχέδιο {req.bill_id} δεν βρέθηκε.")

    votable_states = [BillStatus.ACTIVE, BillStatus.WINDOW_24H]
    if bill.status not in votable_states:
        raise HTTPException(
            status_code=400,
            detail=f"Η ψηφοφορία έχει κλείσει ή δεν έχει ανοίξει ακόμα. Κατάσταση: {bill.status.value}. "
                   f"Επιτρέπεται: ACTIVE, WINDOW_24H."
        )

    # 2b. Geographic authorization uses the same fail-closed policy in every path.
    ensure_bill_scope_allowed(identity, bill)

    # 3. Stimme validieren
    try:
        vote_choice = VoteChoice(req.vote.upper())
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Μη έγκυρη ψήφος: {req.vote}. Επιτρέπεται: YES, NO, ABSTAIN, UNKNOWN")

    # 4. Ed25519 Signatur verifizieren
    # Payload-Format muss mit Client (crypto-native.ts signVote) übereinstimmen:
    # `${bill_id}:${vote}:${nullifier_hash}`
    payload = f"{req.bill_id}:{req.vote.upper()}:{req.nullifier_hash}".encode()

    if not verify_signature(identity.public_key_hex, payload, req.signature_hex):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Μη έγκυρη υπογραφή. Η ψήφος απορρίφθηκε."
        )

    await raise_if_zk_tier1_locked(
        db,
        bill_id=req.bill_id,
        bill_source=getattr(bill, "source", None),
        nullifier_hash=req.nullifier_hash,
    )

    # 4b. Tier-1 validation (ADR-022) — enforced whenever any Tier-1 field is sent.
    # The identity signature above stays mandatory; Tier-1 adds a second, ephemeral
    # signature so pk_eph/vote_nullifier/linkage_tag are never stored unauthenticated.
    tier1: Tier1Fields | None = None
    if _tier1_effective(req):
        tier1 = await _enforce_tier1_vote(db, req, bill_id=req.bill_id, vote_choice=vote_choice)

    # 5. Bestehende Stimme prüfen (Stimmänderung) — Zeile gegen parallele Änderung sperren
    existing_result = await db.execute(
        select(CitizenVote).where(
            CitizenVote.nullifier_hash == req.nullifier_hash,
            CitizenVote.bill_id == req.bill_id
        ).with_for_update()
    )
    existing_vote = existing_result.scalar_one_or_none()

    if existing_vote:
        if bill.status == BillStatus.ACTIVE:
            raise HTTPException(
                status_code=409,
                detail="Η ψήφος έχει ήδη καταχωρηθεί. Αλλαγή μόνο στο 24ωρο παράθυρο."
            )
        if existing_vote.vote != vote_choice:
            raise HTTPException(
                status_code=409,
                detail="Η ψήφος έχει ήδη καταχωρηθεί. Χρησιμοποιήστε τη λειτουργία διόρθωσης "
                       "για μία μόνο αλλαγή στο 24ωρο παράθυρο.",
            )
        # A retry must not consume a correction or rewrite signatures, timestamps
        # or Tier-1 metadata. All identity/crypto/ZK guards above still apply.
        return VoteResponse(
            success=True,
            message="Η ψήφος έχει ήδη καταχωρηθεί επιτυχώς.",
            bill_id=req.bill_id,
            vote=vote_choice.value
        )

    # 6. Neue Stimme speichern (Tier-1 fields only after verification, canonical hex)
    new_vote = CitizenVote(
        nullifier_hash=req.nullifier_hash,
        bill_id=req.bill_id,
        vote=vote_choice,
        signature_hex=req.signature_hex,
    )
    _apply_tier1_fields(new_vote, tier1)
    db.add(new_vote)
    await _commit_vote_write(db)

    return VoteResponse(
        success=True,
        message="Η ψήφος καταχωρήθηκε επιτυχώς. Ευχαριστούμε για τη συμμετοχή σας.",
        bill_id=req.bill_id,
        vote=vote_choice.value
    )


# ─── Citizen Vote Status ─────────────────────────────────────────────────────

VOTE_STATUS_CACHE_HEADERS = {"Cache-Control": "private, no-store"}


class VoteStatusReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nullifier_hash: str = Field(..., pattern=r"^[0-9a-fA-F]{64}$")
    timestamp_ms:   int = Field(..., ge=0, le=9_007_199_254_740_991)
    signature_hex:  str = Field(..., pattern=r"^[0-9a-fA-F]{128}$")


async def _load_vote_status(
    db: AsyncSession,
    bill_id: str,
    nullifier_hash: str,
) -> VoteStatusResponse:
    bill_result = await db.execute(
        select(ParliamentBill).where(ParliamentBill.id == bill_id)
    )
    bill = bill_result.scalar_one_or_none()
    if not bill or not is_public_bill(bill):
        raise HTTPException(
            404,
            f"Το νομοσχέδιο {bill_id} δεν βρέθηκε.",
            headers=VOTE_STATUS_CACHE_HEADERS,
        )

    vote_result = await db.execute(
        select(CitizenVote).where(
            CitizenVote.nullifier_hash == nullifier_hash,
            CitizenVote.bill_id == bill_id,
        )
    )
    vote = vote_result.scalar_one_or_none()
    can_correct = bool(
        vote and bill.status == BillStatus.WINDOW_24H and not vote.is_correction
    )
    return VoteStatusResponse(
        bill_id=bill_id,
        status=bill.status.value,
        has_voted=vote is not None,
        vote=vote.vote.value if vote else None,
        is_correction=bool(vote.is_correction) if vote else False,
        can_correct=can_correct,
    )


@router.get("/{bill_id}/status", response_model=VoteStatusResponse)
@limiter.shared_limit("10/minute", scope="voting:get_vote_status")
async def get_vote_status(
    bill_id: str,
    response: Response,
    nullifier_hash: str = Query(..., min_length=64, max_length=64),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """Legacy transition path; signed clients use POST /{bill_id}/status."""
    if vote_status_require_signed():
        raise HTTPException(
            426,
            "Απαιτείται ενημέρωση της εφαρμογής για ασφαλή ανάγνωση της ψήφου.",
            headers=VOTE_STATUS_CACHE_HEADERS,
        )
    logger.warning("[VOTE] Legacy unsigned vote-status read accepted (migration window)")
    result = await _load_vote_status(db, bill_id, nullifier_hash)
    response.headers.update(VOTE_STATUS_CACHE_HEADERS)
    response.headers["X-Vote-Read-Integrity"] = "legacy"
    return result


@router.post("/{bill_id}/status", response_model=VoteStatusResponse)
# Released clients preflight on detail mount; use the shared NAT read budget.
@client_flow
async def post_vote_status(
    bill_id: str,
    req: VoteStatusReadRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """Signed personal vote-status read; same response shape as the legacy GET."""
    if not citizen_action_timestamp_is_fresh(req.timestamp_ms):
        raise HTTPException(
            401,
            "Η υπογραφή έληξε. Ελέγξτε την ώρα της συσκευής και δοκιμάστε ξανά.",
            headers=VOTE_STATUS_CACHE_HEADERS,
        )

    # Missing and revoked identities share the invalid-signature response.
    id_result = await db.execute(
        select(IdentityRecord).where(
            IdentityRecord.nullifier_hash == req.nullifier_hash,
            IdentityRecord.status == KeyStatus.ACTIVE,
        )
    )
    identity = id_result.scalar_one_or_none()
    payload = build_vote_status_read_payload(bill_id, req.nullifier_hash, req.timestamp_ms)
    if identity is None or not verify_signature(
        identity.public_key_hex, payload, req.signature_hex,
    ):
        raise HTTPException(401, "Μη έγκυρη υπογραφή.", headers=VOTE_STATUS_CACHE_HEADERS)

    result = await _load_vote_status(db, bill_id, req.nullifier_hash)
    logger.info("[VOTE] Signed vote-status read accepted")
    response.headers.update(VOTE_STATUS_CACHE_HEADERS)
    response.headers["X-Vote-Read-Integrity"] = "signed"
    return result


# ─── Vote Correction (einmalig, nur WINDOW_24H) ──────────────────────────────

class CorrectionRequest(BaseModel):
    nullifier_hash: str = Field(..., min_length=64, max_length=64)
    bill_id: str
    vote: str = Field(..., description="YES | NO | ABSTAIN | UNKNOWN")
    signature_hex: str = Field(..., description="Ed25519 Signatur des Payloads")
    # Tier-1 (ADR-022): required iff the stored vote is Tier-1; freshly signed for the new choice
    pk_eph:         str | None = Field(None, description="Ephemeral public key (64 hex)")
    vote_nullifier: str | None = Field(None, description="Bill-specific nullifier (64 hex)")
    linkage_tag:    str | None = Field(None, description="Anti-double-vote proof (64 hex)")
    timestamp_ms:   int | None = Field(None, description="Millisecond timestamp")
    tier1_signature_hex: str | None = Field(
        None,
        description="Tier-1 Ed25519 signature by pk_eph over the canonical ADR-022 payload (128 hex)",
    )


@router.put("/{bill_id}/correct")
@client_flow
@limiter.shared_limit("20/minute", scope="voting:correct_vote")
async def correct_vote(bill_id: str, req: CorrectionRequest, db: AsyncSession = Depends(get_db), request: Request = None):
    """
    Einmalige Stimmkorrektur — nur in WINDOW_24H erlaubt.
    - Bill muss Status WINDOW_24H haben
    - Existing Vote muss existieren
    - is_correction darf nicht bereits True sein (einmal = einmal)
    - Ed25519 Signatur wird validiert
    """
    # 1. Bill laden + Status prüfen
    bill_query = select(ParliamentBill).where(ParliamentBill.id == bill_id)
    if zk_tier1_guard_enabled():
        bill_query = bill_query.with_for_update()
    bill_result = await db.execute(bill_query)
    bill = bill_result.scalar_one_or_none()
    if not bill or not is_public_bill(bill):
        raise HTTPException(404, f"Το νομοσχέδιο {bill_id} δεν βρέθηκε.")

    if bill.status != BillStatus.WINDOW_24H:
        raise HTTPException(
            403,
            f"Η διόρθωση είναι δυνατή μόνο στις τελευταίες 24 ώρες. Τρέχουσα κατάσταση: {bill.status.value}"
        )

    # 2. Identity prüfen
    id_result = await db.execute(
        select(IdentityRecord).where(
            IdentityRecord.nullifier_hash == req.nullifier_hash,
            IdentityRecord.status == KeyStatus.ACTIVE,
        )
    )
    identity = id_result.scalar_one_or_none()
    if not identity:
        raise HTTPException(403, "Δεν έχετε επαληθευτεί ή το κλειδί σας έχει ανακληθεί.")

    # A correction must never bypass the geographic authorization of the vote.
    ensure_bill_scope_allowed(identity, bill)

    # 3. Existing Vote laden und gegen parallele Korrektur sperren
    vote_result = await db.execute(
        select(CitizenVote).where(
            CitizenVote.nullifier_hash == req.nullifier_hash,
            CitizenVote.bill_id == bill_id,
        ).with_for_update()
    )
    existing = vote_result.scalar_one_or_none()
    if not existing:
        raise HTTPException(404, "Δεν βρέθηκε ψήφος — δεν έχετε ψηφίσει ακόμα.")

    # 4. Einmal-Korrektur prüfen
    if existing.is_correction:
        raise HTTPException(
            409,
            "Η διόρθωση έχει ήδη χρησιμοποιηθεί — επιτρέπεται μόνο μία διόρθωση ανά ψηφοφορία."
        )

    # 5. Neuen Vote validieren
    try:
        new_choice = VoteChoice(req.vote.upper())
    except ValueError:
        raise HTTPException(400, f"Μη έγκυρη ψήφος: {req.vote}")

    # 6. Ed25519 Signatur prüfen
    payload = f"{bill_id}:{req.vote.upper()}:{req.nullifier_hash}".encode()

    if not verify_signature(identity.public_key_hex, payload, req.signature_hex):
        raise HTTPException(401, "Μη έγκυρη υπογραφή.")

    await raise_if_zk_tier1_locked(
        db,
        bill_id=bill_id,
        bill_source=getattr(bill, "source", None),
        nullifier_hash=req.nullifier_hash,
    )

    # Replaying the original signature must not spend the one-time correction
    # or alter any metadata, including legacy Tier-1 fields.
    if existing.vote == new_choice:
        raise HTTPException(
            409,
            "Η επιλογή είναι ίδια με την καταχωρημένη ψήφο. Η ψήφος δεν άλλαξε "
            "και η εφάπαξ διόρθωση παραμένει διαθέσιμη.",
        )

    # 6b. Tier-1: the stored tier is kept; a Tier-1 vote needs a fresh signed payload.
    tier1: Tier1Fields | None = None
    if _tier1_effective(req):
        tier1 = await _enforce_tier1_vote(db, req, bill_id=bill_id, vote_choice=new_choice)
    _ensure_same_tier(existing, tier1)

    # 7. Korrektur durchführen — alle Felder in genau einer Transaktion
    existing.original_vote = existing.vote.value
    existing.vote = new_choice
    existing.signature_hex = req.signature_hex
    _apply_tier1_fields(existing, tier1)
    existing.is_correction = True
    existing.corrected_at = datetime.now(timezone.utc).replace(tzinfo=None)
    existing.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)

    await _commit_vote_write(db)

    return {
        "status": "corrected",
        "bill_id": bill_id,
        "original_vote": existing.original_vote,
        "new_vote": new_choice.value,
        "corrected_at": existing.corrected_at.isoformat(),
    }


@router.get("/results/latest", dependencies=[Depends(enforce_route_limit)])
@public_heavy
async def get_latest_result(db: AsyncSession = Depends(get_db), request: Request = None):
    """Most recent bill with at least 1 vote — for landing page live data."""
    from sqlalchemy import desc
    candidate_bill_ids = union(
        select(CitizenVote.bill_id.label("bill_id")),
        select(
            func.substring(ZkVoteReceipt.vote_scope_id, 6).label("bill_id")
        ).where(ZkVoteReceipt.vote_scope_id.like("bill:%")),
    ).subquery()
    tier1_vote_exists = (
        select(CitizenVote.id)
        .where(CitizenVote.bill_id == ParliamentBill.id)
        .exists()
    )
    parliament_zk_vote_exists = and_(
        func.coalesce(ParliamentBill.source, "PARLIAMENT") == "PARLIAMENT",
        (
            select(ZkVoteReceipt.id)
            .where(
                ZkVoteReceipt.vote_scope_id
                == func.concat("bill:", ParliamentBill.id)
            )
            .exists()
        ),
    )
    allowed_filter = True
    if small_cell_k():
        from services.public_result_windows import load_publishable_bill_ids
        allowed_filter = ParliamentBill.id.in_(await load_publishable_bill_ids(db))
    result = await db.execute(
        select(ParliamentBill)
        .join(candidate_bill_ids, candidate_bill_ids.c.bill_id == ParliamentBill.id)
        .where(ParliamentBill.status.in_([
            BillStatus.PARLIAMENT_VOTED, BillStatus.OPEN_END, BillStatus.ACTIVE,
        ]))
        .where(public_bill_filter(), allowed_filter)
        .where(results_visible_filter())
        .where(or_(tier1_vote_exists, parliament_zk_vote_exists))
        .order_by(desc(ParliamentBill.created_at))
        .limit(1)
    )
    bill = result.scalar_one_or_none()
    if bill is None:
        return {"bill_id": None, "total_votes": 0}

    totals = await aggregate_bill_vote_totals(
        db,
        bill.id,
        include_zk=(bill.source or "PARLIAMENT") == "PARLIAMENT",
    )
    total = totals.total
    if total < 1:
        return {"bill_id": None, "total_votes": 0}

    published = suppress_public_cells({
        **parliament_attribution_fields(bill),
        "bill_id": bill.id,
        "title_el": bill.title_el,
        "title_en": bill.title_en,
        "status": bill.status.value,
        "total_votes": total,
        "yes_pct": round(totals.yes / total * 100),
        "no_pct": round(totals.no / total * 100),
        "abstain_pct": round(totals.abstain / total * 100),
        "unknown_pct": round(totals.unknown / total * 100),
        "yes": totals.yes, "no": totals.no,
        "abstain": totals.abstain, "unknown": totals.unknown,
    }, choices=("yes", "no", "abstain", "unknown"), total="total_votes",
        percentages=("yes_pct", "no_pct", "abstain_pct", "unknown_pct"),
        publishable=totals.publishable)
    for key in ("yes", "no", "abstain", "unknown"):
        published.pop(key)
    return published


@router.get("/results/in-progress", dependencies=[Depends(enforce_route_limit)])
@public_heavy
async def get_votes_in_progress(db: AsyncSession = Depends(get_db), request: Request = None):
    """Landing page ticker data. Aggregated counts only; no nullifiers or vote rows."""
    threshold = max(votes_in_progress_threshold(), small_cell_k())
    visibility_sql, visibility_params = public_bill_raw_sql(
        "b",
        param_prefix="in_progress_sensitive",
    )
    allowed = None
    if small_cell_k():
        from services.bill_id_set import raw_bill_ids_filter
        from services.public_result_windows import load_publishable_bill_ids
        allowed = await load_publishable_bill_ids(db)
        # An empty expanding IN renders as an integer NULL on PostgreSQL; bind a typed array.
        ids_sql, ids_params = raw_bill_ids_filter("b.id", allowed, name="publishable_ids", db=db)
        visibility_sql += f" AND {ids_sql}"
        visibility_params.update(ids_params)
    query = text(f"""
        SELECT
            b.id,
            b.title_el,
            b.title_en, b.source, b.parliament_url, b.created_at,
            b.status::text AS status,
            b.governance_level::text AS governance_level,
            (COALESCE(tier.total_votes, 0) + COALESCE(zk.total_votes, 0))::int AS total_votes,
            COALESCE(zk.total_votes, 0)::int AS zk_total,
            (COALESCE(tier.yes_count, 0) + COALESCE(zk.yes_count, 0))::int AS yes_count,
            (COALESCE(tier.no_count, 0) + COALESCE(zk.no_count, 0))::int AS no_count,
            (COALESCE(tier.abstain_count, 0) + COALESCE(zk.abstain_count, 0))::int AS abstain_count,
            (COALESCE(tier.unknown_count, 0) + COALESCE(zk.unknown_count, 0))::int AS unknown_count
        FROM parliament_bills b
        LEFT JOIN (
            SELECT
                bill_id,
                COUNT(id)::int AS total_votes,
                SUM(CASE WHEN vote::text = 'YES' THEN 1 ELSE 0 END)::int AS yes_count,
                SUM(CASE WHEN vote::text = 'NO' THEN 1 ELSE 0 END)::int AS no_count,
                SUM(CASE WHEN vote::text = 'ABSTAIN' THEN 1 ELSE 0 END)::int AS abstain_count,
                SUM(CASE WHEN vote::text = 'UNKNOWN' THEN 1 ELSE 0 END)::int AS unknown_count
            FROM citizen_votes
            GROUP BY bill_id
        ) tier ON tier.bill_id = b.id
        LEFT JOIN (
            SELECT
                regexp_replace(vote_scope_id, '^bill:', '') AS bill_id,
                COUNT(id)::int AS total_votes,
                SUM(CASE WHEN vote_commitment = 'YES' THEN 1 ELSE 0 END)::int AS yes_count,
                SUM(CASE WHEN vote_commitment = 'NO' THEN 1 ELSE 0 END)::int AS no_count,
                SUM(CASE WHEN vote_commitment = 'ABSTAIN' THEN 1 ELSE 0 END)::int AS abstain_count,
                SUM(CASE WHEN vote_commitment = 'UNKNOWN' THEN 1 ELSE 0 END)::int AS unknown_count
            FROM zk_vote_receipts
            WHERE vote_scope_id LIKE 'bill:%'
              AND vote_commitment IN ('YES', 'NO', 'ABSTAIN', 'UNKNOWN')
            GROUP BY regexp_replace(vote_scope_id, '^bill:', '')
        ) zk ON zk.bill_id = b.id
            AND COALESCE(b.source, 'PARLIAMENT') = 'PARLIAMENT'
        WHERE {visibility_sql}
          AND b.id NOT LIKE 'DEMO-%'
          AND (b.parliament_url IS NOT NULL OR b.diavgeia_ada IS NOT NULL)
          AND b.status::text IN ('ACTIVE', 'WINDOW_24H', 'PARLIAMENT_VOTED', 'OPEN_END')
          AND {results_visible_raw_sql('b')}
          AND (COALESCE(tier.total_votes, 0) + COALESCE(zk.total_votes, 0)) >= :threshold
        ORDER BY (COALESCE(tier.total_votes, 0) + COALESCE(zk.total_votes, 0)) DESC, b.created_at DESC
        LIMIT 6
    """)
    result = await db.execute(query, {"threshold": threshold, **visibility_params})
    bills = []
    for row in result.mappings():
        if allowed is not None and row["id"] not in allowed:
            continue
        total = row["total_votes"] or 0
        yes = row["yes_count"] or 0
        no = row["no_count"] or 0
        abstain = row["abstain_count"] or 0
        unknown = row["unknown_count"] or 0
        published = suppress_public_cells({
            **parliament_attribution_fields(row),
            "bill_id": row["id"],
            "title_el": row["title_el"],
            "title_en": row["title_en"],
            "status": row["status"],
            "governance_level": row["governance_level"],
            "total_votes": total,
            "yes_pct": vote_percent(yes, total),
            "no_pct": vote_percent(no, total),
            "abstain_pct": vote_percent(abstain, total),
            "unknown_pct": vote_percent(unknown, total),
            "yes": yes, "no": no, "abstain": abstain, "unknown": unknown,
        }, choices=("yes", "no", "abstain", "unknown"), total="total_votes",
            percentages=("yes_pct", "no_pct", "abstain_pct", "unknown_pct"),
            publishable=True if allowed is not None else None)
        for key in ("yes", "no", "abstain", "unknown"):
            published.pop(key)
        bills.append(published)
    return {
        "threshold": threshold,
        "count": len(bills),
        "bills": bills,
        "message_el": "Σύντομα θα εμφανιστούν εδώ πραγματικές ψηφοφορίες με επαρκή συμμετοχή.",
        "message_en": "Real votes with enough participation will appear here soon.",
    }


@router.get("/{bill_id}/results", response_model=BillResults, dependencies=[Depends(enforce_route_limit)])
@client_flow
@public_bill_response("point", suppression_dependent=True)
async def get_results(bill_id: str, db: AsyncSession = Depends(get_db), request: Request = None):
    """
    Abstimmungsergebnisse + Divergence Score.
    Visibility: HIDDEN (default for ACTIVE), WINDOW (24h), ALWAYS.
    PARLIAMENT_VOTED/OPEN_END always visible.
    """
    async def eligible_bill():
        bill_result = await db.execute(
            select(ParliamentBill).where(ParliamentBill.id == bill_id)
        )
        bill = bill_result.scalar_one_or_none()
        if not bill or not is_public_bill(bill):
            raise HTTPException(status_code=404, detail=f"Το νομοσχέδιο {bill_id} δεν βρέθηκε.")
        return bill

    bill = await results_cache.check_eligibility(eligible_bill)
    include_zk = (bill.source or "PARLIAMENT") == "PARLIAMENT"
    k = small_cell_k()
    totals_key = (bill_id, include_zk, k)

    # Visibility check (shared with every public results surface)
    if results_hidden(bill):
        results_cache.invalidate(totals_key)
        vote_date = bill.parliament_vote_date.strftime("%d/%m/%Y") if bill.parliament_vote_date else None
        return publish_bill_results(BillResults(
            bill_id=bill_id, title_el=bill.title_el, status=bill.status.value,
            source=bill.source or "PARLIAMENT",
            created_at=parliament_attribution_fields(bill)["created_at"],
            submitted_date=parliament_attribution_fields(bill, include_submitted_date=True)["submitted_date"],
            pill_el=bill.pill_el,
            summary_short_el=bill.summary_short_el,
            summary_long_el=bill.summary_long_el,
            ai_summary_reviewed=bool(bill.ai_summary_reviewed),
            parliament_url=bill.parliament_url,
            official_source_url=official_source_url(bill),
            diavgeia_ada=bill.diavgeia_ada,
            total_votes=0, yes_count=0, no_count=0, abstain_count=0, unknown_count=0,
            tier1_vote_count=0,
            zk_vote_count=0,
            yes_percent=0, no_percent=0, abstain_percent=0, unknown_percent=0,
            divergence=None,
            representativity=await representativity_for_bill(db, bill, 0),
            results_hidden=True,
            parliament_vote_date=vote_date,
            disclaimer_el="Τα αποτελέσματα θα είναι ορατά μετά τη λήξη της ψηφοφορίας.",
        ))

    async def load_totals(session):
        async def calculate():
            return await aggregate_bill_vote_totals(session, bill_id, include_zk=include_zk)
        if k:
            return await capture_public_bill_body(calculate, db=session, point_results=bill_id)
        return await calculate()

    async def refresh_totals(session):
        current = (await session.execute(
            select(ParliamentBill).where(ParliamentBill.id == bill_id)
        )).scalar_one_or_none()
        if not current or not is_public_bill(current) or results_hidden(current):
            raise HTTPException(404, "Public results are no longer visible")
        return await load_totals(session)

    async def cached_totals():
        return await results_cache.get_or_fill(
            totals_key, lambda: load_totals(db),
            background_factory=lambda: with_cache_db(refresh_totals),
        )

    totals = await cached_totals()
    if k:
        async def rebuild_totals():
            nonlocal totals
            entry = results_cache.entries.get(totals_key)
            if entry is not None and entry[1] is totals:
                results_cache.invalidate(totals_key)
            totals = await cached_totals()
            return totals

        totals = await serve_public_bill_body(
            totals, db=db, schema="point", bill_ids=(bill_id,),
            point_results=True, refresh=rebuild_totals,
        )
    yes_c = totals.yes
    no_c = totals.no
    abs_c = totals.abstain
    unk_c = totals.unknown
    total = totals.total

    def pct(n): return round(n / total * 100, 1) if total > 0 else 0.0

    divergence = compute_divergence(
        yes_c,
        no_c,
        abs_c,
        bill.party_votes_parliament,
        unknown=unk_c,
    )

    vote_date = bill.parliament_vote_date.strftime("%d/%m/%Y") if bill.parliament_vote_date else None
    result = BillResults(
        bill_id=bill_id,
        title_el=bill.title_el,
        status=bill.status.value,
        source=bill.source or "PARLIAMENT",
        created_at=parliament_attribution_fields(bill)["created_at"],
        submitted_date=parliament_attribution_fields(bill, include_submitted_date=True)["submitted_date"],
        pill_el=bill.pill_el,
        summary_short_el=bill.summary_short_el,
        summary_long_el=bill.summary_long_el,
        ai_summary_reviewed=bool(bill.ai_summary_reviewed),
        parliament_url=bill.parliament_url,
        official_source_url=official_source_url(bill),
        diavgeia_ada=bill.diavgeia_ada,
        total_votes=total,
        tier1_vote_count=totals.tier1_total,
        zk_vote_count=totals.zk_total,
        yes_count=yes_c,
        no_count=no_c,
        abstain_count=abs_c,
        unknown_count=unk_c,
        yes_percent=pct(yes_c),
        no_percent=pct(no_c),
        abstain_percent=pct(abs_c),
        unknown_percent=pct(unk_c),
        divergence=divergence,
        representativity=await representativity_for_bill(db, bill, total),
        results_hidden=False,
        parliament_vote_date=vote_date,
        disclaimer_el="Η ψηφοφορία αυτή δεν είναι νομικά δεσμευτική και εκφράζει μόνο τη γνώμη των εγγεγραμμένων χρηστών της πλατφόρμας.",
    )
    return publish_bill_results(result, publishable=totals.publishable)


@router.post("/{bill_id}/relevance")
@limiter.shared_limit("30/minute", scope="voting:vote_relevance")
async def vote_relevance(
    bill_id: str,
    req: RelevanceRequest,
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """MOD-14: Up/Down Relevanz-Signal. Getrennt von inhaltlicher Stimme."""
    if req.signal not in [1, -1]:
        raise HTTPException(status_code=400, detail="Το σήμα πρέπει να είναι +1 ή -1.")

    # Identity prüfen
    id_result = await db.execute(
        select(IdentityRecord).where(
            IdentityRecord.nullifier_hash == req.nullifier_hash,
            IdentityRecord.status == KeyStatus.ACTIVE
        )
    )
    identity = id_result.scalar_one_or_none()
    if not identity:
        raise HTTPException(status_code=403, detail="Δεν έχετε επαληθευτεί.")

    bill_result = await db.execute(
        select(ParliamentBill).where(ParliamentBill.id == bill_id)
    )
    bill = bill_result.scalar_one_or_none()
    if not bill or not is_public_bill(bill):
        raise HTTPException(status_code=404, detail=f"Το νομοσχέδιο {bill_id} δεν βρέθηκε.")

    # Verify Ed25519 signature
    # Canonical payload: "relevance:{bill_id}:{signal}:{nullifier_hash}"
    payload = f"relevance:{bill_id}:{req.signal}:{req.nullifier_hash}"
    if not verify_signature(identity.public_key_hex, payload, req.signature_hex):
        raise HTTPException(status_code=401, detail="Μη έγκυρη υπογραφή.")

    # Relevance changes public prioritisation and therefore follows the same
    # geographic authorization policy as voting and consensus.
    ensure_bill_scope_allowed(identity, bill)

    # Upsert Relevanz-Signal
    existing = await db.execute(
        select(BillRelevanceVote).where(
            BillRelevanceVote.nullifier_hash == req.nullifier_hash,
            BillRelevanceVote.bill_id == bill_id
        )
    )
    rel_vote = existing.scalar_one_or_none()

    if rel_vote:
        rel_vote.signal = req.signal
    else:
        db.add(BillRelevanceVote(
            nullifier_hash=req.nullifier_hash,
            bill_id=bill_id,
            signal=req.signal
        ))

    await db.commit()
    label = "σημαντικό" if req.signal == 1 else "λιγότερο σημαντικό"
    return {"success": True, "message": f"Το νομοσχέδιο σημειώθηκε ως '{label}'."}


# ─── VoteReceipt (ADR-008 stub) ─────────────────────────────────────────────

@router.get("/{bill_id}/receipt")
@limiter.shared_limit("10/minute", scope="voting:get_vote_receipt_deprecated")
async def get_vote_receipt_deprecated(bill_id: str, request: Request = None):
    """DEPRECATED: Use POST /{bill_id}/receipt with signed body."""
    raise HTTPException(status_code=410, detail="Endpoint deprecated. Use POST with signature_hex.")


class ReceiptRequest(BaseModel):
    nullifier_hash: str = Field(..., min_length=16, max_length=64)
    signature_hex: str = Field(..., min_length=64, description="Ed25519: receipt:{bill_id}:{nullifier_hash}")


@router.post("/{bill_id}/receipt")
@limiter.shared_limit("10/minute", scope="voting:post_vote_receipt")
async def post_vote_receipt(
    bill_id: str,
    req: ReceiptRequest,
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """ADR-008: VoteReceipt — requires Ed25519 signature proof."""
    identity = (await db.execute(
        select(IdentityRecord).where(
            IdentityRecord.nullifier_hash == req.nullifier_hash,
            IdentityRecord.status == KeyStatus.ACTIVE,
        )
    )).scalar_one_or_none()
    if not identity:
        raise HTTPException(status_code=404, detail="Identity not found.")

    # Verify Ed25519 signature: "receipt:{bill_id}:{nullifier_hash}"
    payload = f"receipt:{bill_id}:{req.nullifier_hash}"
    if not verify_signature(identity.public_key_hex, payload, req.signature_hex):
        raise HTTPException(status_code=401, detail="Μη έγκυρη υπογραφή.")

    vote = (await db.execute(
        select(CitizenVote).where(
            CitizenVote.nullifier_hash == req.nullifier_hash,
            CitizenVote.bill_id == bill_id,
        )
    )).scalar_one_or_none()
    if not vote:
        raise HTTPException(status_code=404, detail="Δεν βρέθηκε ψήφος.")

    ts = vote.created_at.isoformat() if vote.created_at else datetime.now(timezone.utc).isoformat()
    salt = os.environ.get("SERVER_SALT", "")
    chain_proof = hmac.new(
        salt.encode(),
        f"{bill_id}:{req.nullifier_hash}:{ts}".encode(),
        hashlib.sha256,
    ).hexdigest()

    return {
        "bill_id": bill_id,
        "nullifier_prefix": req.nullifier_hash[:8] + "...",
        "vote": vote.vote.value,
        "timestamp": ts,
        "chain_proof": chain_proof,
        "status": "confirmed",
    }


# ── Post-Vote Consensus (-5 to +5) for OPEN_END Bills ───────────────────────

class ConsensusRequest(BaseModel):
    score: int = Field(..., ge=-5, le=5)
    nullifier_hash: str = Field(..., min_length=16, max_length=64)
    signature_hex: str = Field(..., min_length=64)


@router.post("/{bill_id}/consensus")
@client_flow
@limiter.shared_limit("20/minute", scope="voting:submit_consensus")
async def submit_consensus(
    bill_id: str,
    req: ConsensusRequest,
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """Post-vote consensus score for OPEN_END bills. Scale: -5 (full resistance) to +5 (full consensus)."""
    from sqlalchemy import text

    # Bill must exist and be OPEN_END
    bill_result = await db.execute(
        select(ParliamentBill).where(ParliamentBill.id == bill_id)
    )
    bill = bill_result.scalar_one_or_none()
    if not bill or not is_public_bill(bill):
        raise HTTPException(404, "Το νομοσχέδιο δεν βρέθηκε")
    if bill.status != BillStatus.OPEN_END:
        raise HTTPException(400, "Η συναίνεση είναι δυνατή μόνο για ψηφισμένα νομοσχέδια (OPEN_END)")

    # Verify identity exists
    id_result = await db.execute(
        select(IdentityRecord).where(
            IdentityRecord.nullifier_hash == req.nullifier_hash,
            IdentityRecord.status == KeyStatus.ACTIVE,
        )
    )
    identity = id_result.scalar_one_or_none()
    if not identity:
        raise HTTPException(403, "Η ταυτότητα δεν βρέθηκε ή έχει ανακληθεί")

    ensure_bill_scope_allowed(identity, bill, action=ScopeAction.CONSENSUS)

    # Ed25519 Signatur verifizieren
    consensus_payload = f"{bill_id}:{req.score}:{req.nullifier_hash}".encode()
    if not verify_signature(identity.public_key_hex, consensus_payload, req.signature_hex):
        raise HTTPException(401, "Μη έγκυρη υπογραφή.")

    # Upsert consensus vote
    await db.execute(text("""
        INSERT INTO consensus_votes (nullifier_hash, bill_id, score)
        VALUES (:nullifier, :bill_id, :score)
        ON CONFLICT (nullifier_hash, bill_id)
        DO UPDATE SET score = :score, created_at = NOW()
    """), {"nullifier": req.nullifier_hash, "bill_id": bill_id, "score": req.score})

    # Update aggregate on bill
    agg = await db.execute(text("""
        SELECT AVG(score)::float, COUNT(*) FROM consensus_votes WHERE bill_id = :bill_id
    """), {"bill_id": bill_id})
    row = agg.fetchone()
    avg_score = round(row[0], 2) if row[0] is not None else 0.0
    count = row[1] or 0

    bill.consensus_score = avg_score
    bill.consensus_count = count

    # Record in cplm_history
    weight = req.score / 5.0
    await db.execute(text("""
        INSERT INTO cplm_history (nullifier_hash, economic_score, social_score, trigger_type, trigger_bill_id)
        VALUES (:nh, :econ, :soc, 'consensus', :bill_id)
    """), {"nh": req.nullifier_hash, "econ": weight * 0.05, "soc": 0.0, "bill_id": bill_id})

    await commit_and_invalidate_representation(db)

    return {
        "bill_id": bill_id,
        "your_score": req.score,
        "consensus_score": avg_score,
        "consensus_count": count,
    }


@router.get("/compass/personal")
@limiter.limit("10/minute")
async def get_personal_compass_deprecated(request: Request = None):
    """DEPRECATED: Use POST /compass/personal with signed body."""
    raise HTTPException(status_code=410, detail="Endpoint deprecated. Use POST with signature_hex.")


class CompassRequest(BaseModel):
    nullifier_hash: str = Field(..., min_length=16, max_length=64)
    signature_hex: str = Field(..., min_length=64, description="Ed25519: compass_personal:{nullifier_hash}")


@router.post("/compass/personal")
@limiter.limit("10/minute")
async def post_personal_compass(
    req: CompassRequest,
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """Personal compass position — requires Ed25519 signature proof."""
    from sqlalchemy import text

    identity = (await db.execute(
        select(IdentityRecord).where(
            IdentityRecord.nullifier_hash == req.nullifier_hash,
            IdentityRecord.status == KeyStatus.ACTIVE,
        )
    )).scalar_one_or_none()
    if not identity:
        raise HTTPException(status_code=404, detail="Identity not found.")

    # Verify Ed25519 signature: "compass_personal:{nullifier_hash}"
    payload = f"compass_personal:{req.nullifier_hash}"
    if not verify_signature(identity.public_key_hex, payload, req.signature_hex):
        raise HTTPException(status_code=401, detail="Μη έγκυρη υπογραφή.")

    history = await db.execute(text("""
        SELECT economic_score, social_score, trigger_type, trigger_bill_id, created_at
        FROM cplm_history WHERE nullifier_hash = :nh ORDER BY created_at DESC LIMIT 50
    """), {"nh": req.nullifier_hash})
    entries = [{"economic": r[0], "social": r[1], "type": r[2], "bill_id": r[3],
                "date": r[4].isoformat() if r[4] else None} for r in history]

    x = sum(e["economic"] for e in entries)
    y = sum(e["social"] for e in entries)

    return {
        "nullifier_prefix": req.nullifier_hash[:8] + "...",
        "position": {"x": round(x, 4), "y": round(y, 4)},
        "history": entries,
        "total_entries": len(entries),
    }
