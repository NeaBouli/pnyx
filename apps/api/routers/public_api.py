"""
MOD-11: Public API + Rate Limiting + API Keys
Öffentliche REST API für NGOs, Journalisten, Forscher.

Public reads declaring Depends(rate_limit_check):
  - Shared public-data quota: anonymous IP 100 / valid API key 1000 per 60s
  - Explicit shared read/heavy classes run before key validation and database work.
  - Cheap health/version endpoints are exempt; API keys do not bypass read classes.
  - The shared quota is not a production throughput guarantee.
  - API Keys:    community-generiert, kein Konto nötig

Client guide: docs/operations/PUBLIC_API_CLIENT_GUIDE.md

@ai-anchor MOD11_PUBLIC_API
"""
import hashlib
import os
import json
import secrets
import logging
import time
from datetime import date, datetime, time as datetime_time, timezone
from fastapi import APIRouter, Depends, HTTPException, Header, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, or_
from typing import Annotated, Optional
import httpx

from database import get_db
from slowapi.errors import RateLimitExceeded
from rate_limit import enforce_route_limit, limiter, public_heavy, public_read
from ip_utils import rate_limit_key_for_ip, redis_fixed_window_limit
from services.bill_visibility import (
    is_public_bill,
    public_bill_filter,
    public_bill_with_demo_filter,
    results_hidden,
)
from services.bill_sort_date import diavgeia_safe_sort_date
from services.zk_vote_aggregation import VoteTotals, aggregate_bill_vote_totals, count_public_votes
from services.small_cell import suppress_public_cells
from models import (
    ParliamentBill, CitizenVote, Party,
    BillStatus, VoteChoice
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/public", tags=["MOD-11 Public API"])


# ── Redis-backed API Key Store ────────────────────────────────────────────────

import redis.asyncio as aioredis

_redis_client: Optional[aioredis.Redis] = None
REDIS_KEY_HASH = "public_api:keys"
DEFAULT_MIRROR_TARGETS = [
    ("sandbox-1", "1.ekklesia.gr", "https://1.ekklesia.gr"),
    ("sandbox-2", "2.ekklesia.gr", "https://2.ekklesia.gr"),
    ("sandbox-3", "3.ekklesia.gr", "https://3.ekklesia.gr"),
]
MIRROR_STATUS_CACHE_SECONDS = 20
_mirror_status_cache: dict[str, object] | None = None
_mirror_status_cache_until = 0.0


async def get_redis() -> aioredis.Redis:
    global _redis_client
    if _redis_client is None:
        url = os.getenv("REDIS_URL", "redis://localhost:6379")
        _redis_client = aioredis.from_url(url, decode_responses=True)
    return _redis_client


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


async def verify_api_key(key: str) -> bool:
    r = await get_redis()
    return await r.hexists(REDIS_KEY_HASH, hash_key(key))


def _classify_mirror_status(checks: dict[str, bool]) -> str:
    """Return traffic-light state for a fixed read-only mirror."""
    if not checks.get("health"):
        return "offline"
    if checks.get("status") and checks.get("api"):
        return "online"
    return "degraded"


def _mirror_targets() -> list[tuple[str, str, str]]:
    """Return configured public read-only mirrors as id, label, base-url triples."""
    configured = os.getenv("MIRROR_READONLY_URLS")
    if configured:
        targets: list[tuple[str, str, str]] = []
        for index, raw_url in enumerate(configured.split(","), start=1):
            url = raw_url.strip().rstrip("/")
            if not url:
                continue
            host = url.split("://", 1)[-1].split("/", 1)[0]
            targets.append((f"sandbox-{index}", host, url))
        if targets:
            return targets

    legacy_url = os.getenv("MIRROR_SANDBOX_URL")
    if legacy_url:
        url = legacy_url.rstrip("/")
        host = url.split("://", 1)[-1].split("/", 1)[0]
        return [("sandbox-1", "1.ekklesia.gr", url if host == "1.ekklesia.gr" else url)]

    return DEFAULT_MIRROR_TARGETS


async def _mirror_get_ok(client: httpx.AsyncClient, url: str) -> bool:
    response = await client.get(url)
    return response.status_code == 200


async def _check_mirror_target(
    client: httpx.AsyncClient,
    mirror_id: str,
    name: str,
    base_url: str,
) -> dict[str, object]:
    checks = {"health": False, "status": False, "api": False}
    latency_ms: int | None = None
    started = time.monotonic()
    try:
        checks["health"] = await _mirror_get_ok(client, f"{base_url}/health")
        if checks["health"]:
            checks["status"] = await _mirror_get_ok(client, f"{base_url}/mirror-status.json")
            checks["api"] = await _mirror_get_ok(client, f"{base_url}/api/v1/bills?limit=1")
        latency_ms = int((time.monotonic() - started) * 1000)
    except httpx.HTTPError:
        latency_ms = int((time.monotonic() - started) * 1000)

    return {
        "id": mirror_id,
        "name": name,
        "url": base_url,
        "role": "sandbox-read-only-mirror",
        "status": _classify_mirror_status(checks),
        "latency_ms": latency_ms,
        "checks": checks,
    }


async def _build_mirror_status() -> dict[str, object]:
    global _mirror_status_cache, _mirror_status_cache_until

    now = time.monotonic()
    if _mirror_status_cache is not None and now < _mirror_status_cache_until:
        return _mirror_status_cache

    checked_at = datetime.now(timezone.utc)
    mirrors: list[dict[str, object]] = []
    try:
        async with httpx.AsyncClient(timeout=3.0, follow_redirects=True) as client:
            for mirror_id, name, base_url in _mirror_targets():
                mirrors.append(await _check_mirror_target(client, mirror_id, name, base_url))
    except httpx.HTTPError as exc:
        logger.warning("mirror status check failed before target loop completed: %s", exc)

    payload: dict[str, object] = {
        "updated_at": checked_at.isoformat(),
        "cache_seconds": MIRROR_STATUS_CACHE_SECONDS,
        "mirrors": mirrors,
    }
    _mirror_status_cache = payload
    _mirror_status_cache_until = now + MIRROR_STATUS_CACHE_SECONDS
    return payload


# ── Rate Limiter (Redis fixed window, privacy-preserving IP buckets) ─────────


async def rate_limit_check(
    request: Request,
    x_api_key: Optional[str] = Header(None, alias="X-API-Key")
):
    """Shared public-data quota across routes declaring this dependency.

    A valid X-API-Key selects a 1000/60s key bucket across dependent routes;
    missing or invalid keys use the anonymous IP bucket (100/60s). Current
    reads also have an explicit shared read/heavy class before this dependency.
    Unavailable key validation uses the anonymous IP counter conservatively.
    """
    r = await get_redis()
    try:
        valid_key = bool(x_api_key and await verify_api_key(x_api_key))
    except (aioredis.RedisError, OSError):
        # Key-store failure must not bypass the anonymous outage counter.
        valid_key = False
    limit = 1000 if valid_key else 100
    if valid_key and x_api_key:
        rate_key = f"ratelimit:public_api:key:{hash_key(x_api_key)}"
    else:
        rate_key = rate_limit_key_for_ip(request, "public_api:anon")

    try:
        await redis_fixed_window_limit(r, rate_key, limit, 60)
    except HTTPException:
        raise HTTPException(
            status_code=429,
            detail={
                "error": "Rate limit exceeded",
                "limit": limit,
                "window": "60s",
                "tip": "POST /api/v1/public/keys/generate for 1000 req/min"
            }
        )
    return x_api_key if valid_key else None


# ── API Key Management ────────────────────────────────────────────────────────

@router.post("/keys/generate")
async def generate_api_key(request: Request, label: str = "ekklesia-client"):
    """Generate a key without an account; at most 5/hour per IP.

    The returned rate_limit describes the shared public-data read quota.
    Key generation has its own 5/hour counter, not the public read dependency.
    """
    # Rate limit: max 5 key generations per hour per IP
    r = await get_redis()
    rate_key = rate_limit_key_for_ip(request, "public_api:keygen")
    try:
        await redis_fixed_window_limit(r, rate_key, 5, 3600)
    except HTTPException:
        raise HTTPException(status_code=429, detail="Zu viele Key-Generierungen. Max 5 pro Stunde.")
    key = f"ek_{secrets.token_urlsafe(32)}"
    hashed = hash_key(key)
    r = await get_redis()
    await r.hset(REDIS_KEY_HASH, hashed, json.dumps({
        "label":      label[:50],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }))
    logger.info(f"[MOD-11] API Key generiert: label={label}")
    return {
        "api_key":    key,
        "label":      label,
        "rate_limit": "1000 req/min",
        "warning":    "Dieser Key wird nur einmal angezeigt. Sicher verwahren!",
        "usage":      "Header: X-API-Key: <key>",
    }


@router.get("/keys/status")
@limiter.limit("10/minute")
async def api_key_status(x_api_key: Optional[str] = Header(None, alias="X-API-Key"), request: Request = None):
    """Check key status; rate_limit describes only the shared public-data quota.

    Unlike dependent public-data reads, an invalid key here returns HTTP 401.
    This route does not install the shared public read dependency.
    """
    if not x_api_key:
        return {"authenticated": False, "rate_limit": "100 req/min"}

    hashed = hash_key(x_api_key)
    r = await get_redis()
    raw = await r.hget(REDIS_KEY_HASH, hashed)
    if not raw:
        raise HTTPException(401, "Ungültiger API Key")

    info = json.loads(raw)
    return {"authenticated": True, "label": info["label"], "rate_limit": "1000 req/min"}


# ── Public Endpoints ──────────────────────────────────────────────────────────

@router.get("/bills", dependencies=[Depends(enforce_route_limit)])
@public_heavy
async def public_bills(
    status: Optional[str] = None,
    governance: Optional[str] = None,
    source: Optional[str] = None,
    q: Annotated[Optional[str], Query(min_length=1, max_length=200)] = None,
    category: Annotated[Optional[str], Query(min_length=1, max_length=100)] = None,
    results_visibility: Annotated[Optional[str], Query(max_length=10)] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    sort: Annotated[str, Query(max_length=16)] = "DATE_DESC",
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _key=Depends(rate_limit_check),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """Alle Gesetzentwürfe — öffentlich, CC BY 4.0."""
    query = select(ParliamentBill).where(public_bill_filter())

    if status:
        try:
            query = query.where(ParliamentBill.status == BillStatus(status.upper()))
        except ValueError:
            raise HTTPException(400, f"Ungültiger Status: {status}")

    if governance:
        from models import GovernanceLevel
        try:
            query = query.where(ParliamentBill.governance_level == GovernanceLevel(governance.upper()))
        except ValueError:
            raise HTTPException(400, f"Ungültige Governance-Ebene: {governance}") from None

    if source:
        query = query.where(ParliamentBill.source == source.upper())

    if q and q.strip():
        pattern = f"%{q.strip()}%"
        query = query.where(or_(
            ParliamentBill.id.ilike(pattern),
            ParliamentBill.title_el.ilike(pattern),
            ParliamentBill.title_en.ilike(pattern),
            ParliamentBill.summary_short_el.ilike(pattern),
        ))

    if category and category.strip():
        query = query.where(ParliamentBill.categories.contains([category.strip()]))

    if results_visibility:
        visibility = results_visibility.upper()
        if visibility not in {"HIDDEN", "WINDOW", "ALWAYS"}:
            raise HTTPException(400, f"Ungültige Ergebnissichtbarkeit: {results_visibility}")
        query = query.where(func.coalesce(ParliamentBill.results_visibility, "HIDDEN") == visibility)

    effective_date = func.coalesce(
        ParliamentBill.parliament_vote_date,
        ParliamentBill.submitted_date,
        ParliamentBill.created_at,
    )
    if date_from and date_to and date_from > date_to:
        raise HTTPException(400, "date_from darf nicht nach date_to liegen")
    if date_from:
        query = query.where(effective_date >= datetime.combine(date_from, datetime_time.min))
    if date_to:
        query = query.where(
            effective_date <= datetime.combine(date_to, datetime_time.max)
        )

    sort_date = diavgeia_safe_sort_date(effective_date, now=datetime.utcnow())

    sort_value = sort.upper()
    if sort_value == "DATE_DESC":
        order_by = (sort_date.desc().nullslast(), ParliamentBill.created_at.desc())
    elif sort_value == "DATE_ASC":
        order_by = (sort_date.asc().nullslast(), ParliamentBill.created_at.asc())
    elif sort_value == "TITLE_ASC":
        order_by = (ParliamentBill.title_el.asc(), sort_date.desc().nullslast())
    elif sort_value == "ID_ASC":
        order_by = (ParliamentBill.id.asc(),)
    else:
        raise HTTPException(400, f"Ungültige Sortierung: {sort}")

    total = int(await db.scalar(
        select(func.count()).select_from(query.order_by(None).subquery())
    ) or 0)
    result = await db.execute(
        query.order_by(*order_by).limit(limit).offset(offset)
    )
    bills = result.scalars().all()

    return {
        "data": [{
            "id":                  b.id,
            "title_el":            b.title_el,
            "title_en":            b.title_en,
            "pill_el":             b.pill_el,
            "pill_en":             b.pill_en,
            "categories":          b.categories,
            "status":              b.status.value,
            "governance_level":    b.governance_level.value if b.governance_level else "NATIONAL",
            "vote_date":           b.parliament_vote_date.isoformat() if b.parliament_vote_date else None,
            "created_at":          b.created_at.isoformat() if b.created_at else None,
            "display_date":        (
                b.parliament_vote_date or b.submitted_date or b.created_at
            ).isoformat() if (b.parliament_vote_date or b.submitted_date or b.created_at) else None,
            "arweave_tx":          b.arweave_tx_id,
            "arweave_url":         f"https://arweave.net/{b.arweave_tx_id}" if b.arweave_tx_id else None,
            "source":              b.source or "PARLIAMENT",
            "diavgeia_ada":        b.diavgeia_ada,
            "results_visibility":  b.results_visibility or "HIDDEN",
            "consensus_score":     b.consensus_score,
            "consensus_count":     b.consensus_count or 0,
            "flag_count":          b.flag_count or 0,
        } for b in bills],
        "meta": {"total": total, "limit": limit, "offset": offset,
                 "source": "ekklesia.gr", "license": "CC BY 4.0"},
    }


@router.get("/bills/{bill_id}/results", dependencies=[Depends(enforce_route_limit)])
@public_heavy
async def public_bill_results(
    bill_id: str,
    _key=Depends(rate_limit_check),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """Citizen Vote Ergebnisse — öffentlich."""
    bill = await db.get(ParliamentBill, bill_id)
    if not bill or not is_public_bill(bill):
        raise HTTPException(404, f"Bill {bill_id} nicht gefunden")

    hidden = results_hidden(bill)
    totals = VoteTotals(0, 0, 0, 0, 0, 0) if hidden else await aggregate_bill_vote_totals(
        db,
        bill_id,
        include_zk=(bill.source or "PARLIAMENT") == "PARLIAMENT",
    )
    yes = totals.yes
    no = totals.no
    abstain = totals.abstain
    unknown = totals.unknown
    total = totals.total

    def pct(n): return round(n / total * 100, 1) if total > 0 else 0.0

    divergence = None
    if (total > 0 and bill.party_votes_parliament and totals.publishable):
        yes_pct = yes / total
        parl_yes = sum(1 for v in bill.party_votes_parliament.values() if v in ("ΝΑΙ", "YES"))
        parl_no  = sum(1 for v in bill.party_votes_parliament.values() if v in ("ΟΧΙ", "NO"))
        divergence = round(abs(yes_pct - (1.0 if parl_yes >= parl_no else 0.0)), 3)

    return {
        "bill_id": bill_id, "title_el": bill.title_el, "status": bill.status.value,
        "citizen_votes": suppress_public_cells({
            "yes": yes,
            "no": no,
            "abstain": abstain,
            "unknown": unknown,
            "total": total,
            "tier1_total": totals.tier1_total,
            "zk_total": totals.zk_total,
            "yes_pct": pct(yes),
            "no_pct": pct(no),
            "abstain_pct": pct(abstain),
            "unknown_pct": pct(unknown),
        }, choices=("yes", "no", "abstain", "unknown"), total="total",
            percentages=("yes_pct", "no_pct", "abstain_pct", "unknown_pct"),
            partitions=("tier1_total", "zk_total"), publishable=totals.publishable),
        "results_hidden": hidden,
        "parliament_votes": bill.party_votes_parliament,
        "divergence_score": divergence,
        "arweave_tx": bill.arweave_tx_id,
        "data_license": "CC BY 4.0", "source": "ekklesia.gr",
    }


@router.get("/stats", dependencies=[Depends(enforce_route_limit)])
@public_heavy
async def public_stats(_key=Depends(rate_limit_check), db: AsyncSession = Depends(get_db), request: Request = None):
    """Plattform-Statistiken — öffentlich."""
    total_bills  = await db.scalar(
        select(func.count(ParliamentBill.id)).where(public_bill_with_demo_filter())
    ) or 0
    total_votes = await count_public_votes(db)
    active_bills = await db.scalar(
        select(func.count(ParliamentBill.id)).where(
            ParliamentBill.status.in_([BillStatus.ACTIVE, BillStatus.WINDOW_24H]),
            public_bill_filter(),
        )
    ) or 0

    parliament_bills = await db.scalar(
        select(func.count(ParliamentBill.id)).where(
            ParliamentBill.source == "PARLIAMENT", public_bill_with_demo_filter()
        )
    ) or 0
    diavgeia_bills = await db.scalar(
        select(func.count(ParliamentBill.id)).where(
            ParliamentBill.source == "DIAVGEIA", public_bill_filter()
        )
    ) or 0
    archived_bills = await db.scalar(
        select(func.count(ParliamentBill.id)).where(
            ParliamentBill.status.in_([BillStatus.OPEN_END, BillStatus.PARLIAMENT_VOTED]),
            public_bill_with_demo_filter(),
        )
    ) or 0
    arweave_archived = await db.scalar(
        select(func.count(ParliamentBill.id)).where(
            ParliamentBill.arweave_tx_id.isnot(None), public_bill_filter()
        )
    ) or 0
    forum_topics = await db.scalar(
        select(func.count(ParliamentBill.id)).where(
            ParliamentBill.forum_topic_id.isnot(None), public_bill_with_demo_filter()
        )
    ) or 0

    return {
        "platform": "ekklesia.gr", "version": "Beta",
        "stats": suppress_public_cells({
            "total_bills": total_bills,
            "parliament_bills": parliament_bills,
            "diavgeia_bills": diavgeia_bills,
            "active_bills": active_bills,
            "archived_bills": archived_bills,
            "arweave_archived": arweave_archived,
            "total_votes": total_votes,
            "forum_topics": forum_topics,
        }, choices=(), total="total_votes"),
        "license": "MIT", "source_code": "https://github.com/NeaBouli/pnyx",
        "data_license": "CC BY 4.0",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/vaa/parties", dependencies=[Depends(enforce_route_limit)])
@public_read
async def public_parties(_key=Depends(rate_limit_check), db: AsyncSession = Depends(get_db), request: Request = None):
    """Alle Parteien — öffentlich."""
    result = await db.execute(select(Party).order_by(Party.name_el))
    parties = result.scalars().all()
    return {
        "data": [{
            "id": p.id, "name_el": p.name_el, "name_en": p.name_en,
            "abbreviation": p.abbreviation, "color_hex": p.color_hex,
        } for p in parties],
        "data_license": "CC BY 4.0",
    }


@router.get("/cplm", dependencies=[Depends(enforce_route_limit)])
@public_heavy
async def public_cplm(
    _key=Depends(rate_limit_check),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """CPLM — Citizens Political Liquid Mirror. Aggregate political position of society. CC BY 4.0."""
    from services.cplm import get_cplm_cached
    data = dict(await get_cplm_cached(db))
    data["data_license"] = "CC BY 4.0"
    data["source"] = "ekklesia.gr"
    data["description"] = {
        "el": "Ο CPLM αντικατοπτρίζει την πολιτική θέση της κοινωνίας βάσει των ψήφων πολιτών. "
              "X = Οικονομία (Αριστερά/Δεξιά), Y = Κοινωνία (Αυταρχικό/Ελευθεριακό). "
              "Κλίμακα: -10 έως +10. Ανανεώνεται κάθε 6 ώρες.",
        "en": "The CPLM reflects society's political position based on citizen votes. "
              "X = Economy (Left/Right), Y = Society (Authoritarian/Libertarian). "
              "Scale: -10 to +10. Updated every 6 hours.",
    }
    return data


@router.get("/scraper/status")
@limiter.limit("30/minute")
async def public_scraper_status(db: AsyncSession = Depends(get_db), request: Request = None):
    """Public scraper & archival health status."""
    import redis.asyncio as aioredis
    import os
    from config import settings

    r = aioredis.from_url(os.getenv("REDIS_URL", "redis://redis:6379"), decode_responses=True)

    last_run = await r.get("scraper:parliament:last_run") or None
    last_success = await r.get("scraper:parliament:last_success") or None

    # Bills stats
    total = await db.scalar(select(func.count(ParliamentBill.id)).where(public_bill_filter())) or 0
    with_arweave = await db.scalar(
        select(func.count(ParliamentBill.id)).where(
            ParliamentBill.arweave_tx_id.isnot(None), public_bill_filter()
        )
    ) or 0

    # Arweave balance
    arweave_balance = None
    try:
        if settings.arweave_wallet_path:
            import arweave
            w = arweave.Wallet(settings.arweave_wallet_path)
            arweave_balance = float(w.balance)
    except Exception:
        pass

    await r.aclose()
    return {
        "parliament_scraper": {
            "last_run": last_run,
            "last_success": last_success,
        },
        "bills_total": total,
        "arweave_archived": with_arweave,
        "arweave_balance_ar": arweave_balance,
    }


@router.get("/mirrors/status")
@limiter.limit("30/minute")
async def public_mirror_status(request: Request = None):
    """Live read-only mirror health for the community page traffic light."""
    return await _build_mirror_status()


@router.get("/deepl/usage", summary="Translation usage")
@limiter.limit("30/minute")
async def public_deepl_usage(request: Request = None):
    """Public: aggregate translation usage (available/count/limit only; key stays server-side)."""
    api_key = os.getenv("DEEPL_API_KEY", "")
    if not api_key:
        return {"available": False, "character_count": 0, "character_limit": 0}
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(
                "https://api-free.deepl.com/v2/usage",
                headers={"Authorization": f"DeepL-Auth-Key {api_key}"},
            )
            resp.raise_for_status()
            data = resp.json()
            return {
                "available": True,
                "character_count": data.get("character_count", 0),
                "character_limit": data.get("character_limit", 0),
            }
    except Exception:
        return {"available": False, "character_count": 0, "character_limit": 0}


@router.post("/share")
@limiter.limit("30/minute")
async def record_share(request: Request = None):
    """Anonymous share counter — no tracking, just a number."""
    import redis.asyncio as aioredis
    import os
    r = aioredis.from_url(os.getenv("REDIS_URL", "redis://redis:6379"), decode_responses=True)
    count = await r.incr("stats:share_count")
    await r.aclose()
    return {"share_count": count}


@router.get("/cplm/history", dependencies=[Depends(enforce_route_limit)])
@public_heavy
async def public_cplm_history(
    days: int = 30,
    _key=Depends(rate_limit_check),
    request: Request = None,
    db: AsyncSession = Depends(get_db),
):
    """CPLM historical snapshots. CC BY 4.0."""
    from services.cplm import get_cplm_history
    entries = await get_cplm_history(min(days, 365), db=db)
    return {"snapshots": entries, "count": len(entries), "data_license": "CC BY 4.0"}


@router.get("/representation", dependencies=[Depends(enforce_route_limit)])
@public_heavy
async def public_representation(
    _key=Depends(rate_limit_check),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """Parliament Representativeness — cumulative divergence. CC BY 4.0."""
    from routers.analytics import get_cached_representation
    try:
        data = dict(await get_cached_representation(db))
        data["data_license"] = "CC BY 4.0"
        data["source"] = "ekklesia.gr"
        return data
    except (HTTPException, RateLimitExceeded):
        raise
    except Exception:
        return {"error": "Representation data not available", "data_license": "CC BY 4.0"}


@router.get("/info", dependencies=[Depends(enforce_route_limit)])
@public_read
async def api_info(request: Request = None):
    """API overview; rate_limits describes the shared public-data quota only.

    Only routes declaring rate_limit_check consume that shared budget.
    The advertised budget is not a production throughput guarantee.
    """
    return {
        "name": "Ekklesia.gr Public API", "version": "1.0.0-beta",
        "description": "Ψηφιακή Άμεση Δημοκρατία — Public Data API",
        "license": "MIT (Code) + CC BY 4.0 (Data)",
        "source_code": "https://github.com/NeaBouli/pnyx",
        "docs": "/docs",
        "read_classes": {"public-read": "120 req/min/IP", "public-heavy": "20 req/min/IP"},
        "rate_limits": {
            "anonymous": "100 req/min", "with_key": "1000 req/min",
            "get_key": "POST /api/v1/public/keys/generate",
        },
        "endpoints": {
            "GET /api/v1/public/info":               "Diese Seite",
            "GET /api/v1/public/stats":              "Plattform Statistiken",
            "GET /api/v1/public/bills":              "Alle Gesetzentwürfe",
            "GET /api/v1/public/bills/{id}/results": "Abstimmungsergebnisse",
            "GET /api/v1/public/vaa/parties":        "Parteien",
            "GET /api/v1/public/cplm":              "CPLM — Political Mirror (X/Y Aggregate)",
            "GET /api/v1/public/cplm/history":      "CPLM Historical Snapshots",
            "GET /api/v1/public/representation":    "Parliament Representativeness",
            "GET /api/v1/public/mirrors/status":    "Read-only Mirror Health",
            "POST /api/v1/public/keys/generate":     "API Key generieren",
            "GET /api/v1/public/keys/status":        "API Key Status",
        },
        "data_policy": {
            "stored": ["nullifier_hash", "public_key", "vote_choice"],
            "never": ["phone", "name"],
            "votes": "Ordinary votes are stored with a pseudonymous code (nullifier), "
                     "without a name or phone number. The operator can link votes "
                     "under the same code; only aggregates are published.",
            "ip_address": "Not stored with the vote. Rate-limit counters use daily HMAC "
                          "IP identifiers and expire. Access logs may contain the IP "
                          "and are rotated by size, without a fixed retention period.",
            "arweave": "Ordinary votes: only aggregates. ZK votes (currently paused): "
                       "individual choices with a ZK proof, without identity.",
        },
        "contact": "github.com/NeaBouli/pnyx/issues",
    }
