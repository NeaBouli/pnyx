import asyncio
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qsl, unquote, unquote_plus, urlencode, urlsplit
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.cron import CronTrigger
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException
from rate_limit import client_flow, enforce_route_limit, limiter, public_heavy, rate_limit_exceeded_handler, rate_limit_http_exception_handler
from security_startup import validate_identity_kdf_config, validate_server_salt_config
from security_headers import API_CSP, SecurityHeadersMiddleware
from services.scheduler_state import add_persisted_interval_job, add_observed_job, initialize_job_states, install_schedule_listener
from services.scheduler_observability import configure_logging, report_outcome, attempt

configure_logging()

logger = logging.getLogger(__name__)
local_error_logger = logging.getLogger("ekklesia.errors")

# ── EVA-008: uvicorn access-log redaction ────────────────────────────────────
# Prod runs `uvicorn main:app --workers 2` with the default access log; each
# line embeds path + query string, so citizen identifiers (nullifier_hash) and
# one-time secrets (signatures, SSO/OAuth codes, double-opt-in tokens) would
# land in docker logs. This filter rewrites the request-target argument of
# every uvicorn.access record before formatting. Installed at import time, so
# it is active in every worker process. Zero API-behaviour impact.
_ACCESS_LOG_REDACTED = "[redacted]"
# Query keys whose values are identifiers/secrets. Compared case-insensitively
# as prefixes (covers nullifier_hash, signature_hex, public_key_hex, ...).
_ACCESS_LOG_SENSITIVE_QUERY_PREFIXES = (
    "nullifier", "signature", "sig", "public_key",
    "sso", "nonce", "code", "state", "token",
)
# Path prefixes whose next segment carries a one-time secret.
# The QR session id is a short-lived bearer secret: polling it returns the
# nullifier once the user has authenticated (T-9092 review).
_ACCESS_LOG_SENSITIVE_PATH_MARKERS = ("/newsletter/confirm/", "/polis/qr-session/")
# uvicorn.access format: '%s - "%s %s HTTP/%s" %d' — the request target is the
# argument right before the HTTP-version token.
_ACCESS_LOG_HTTP_VERSIONS = frozenset({"1.0", "1.1", "2", "2.0", "3"})


def _access_log_is_sensitive_query_key(key: str) -> bool:
    lowered = key.lower()
    return any(
        lowered.startswith(prefix) for prefix in _ACCESS_LOG_SENSITIVE_QUERY_PREFIXES
    )


def redact_access_log_path(path: str) -> str:
    """Replace the segment after a sensitive path marker with [redacted]."""
    for marker in _ACCESS_LOG_SENSITIVE_PATH_MARKERS:
        idx = path.find(marker)
        if idx == -1:
            continue
        start = idx + len(marker)
        end = path.find("/", start)
        segment_end = len(path) if end == -1 else end
        # Sentry also runs this on route templates, which contain no secret.
        if re.fullmatch(r"\{[A-Za-z_][A-Za-z_0-9]*\}", path[start:segment_end]):
            continue
        path = path[:start] + _ACCESS_LOG_REDACTED + path[segment_end:]
    return path


def redact_access_log_query(query: str) -> str:
    """Redact values of sensitive keys; keep everything else byte-identical."""
    parts = query.split("&")
    changed = False
    for i, part in enumerate(parts):
        key, eq, _value = part.partition("=")
        if eq and _access_log_is_sensitive_query_key(unquote_plus(key).strip()):
            parts[i] = f"{key}={_ACCESS_LOG_REDACTED}"
            changed = True
    return "&".join(parts) if changed else query


def redact_access_log_target(target: str) -> str:
    """Redact a request target (path + query) while keeping method/path shape."""
    path, sep, query = target.partition("?")
    path = redact_access_log_path(path)
    if not sep:
        return path
    return f"{path}?{redact_access_log_query(query)}"


class AccessLogRedactionFilter(logging.Filter):
    """Keep citizen identifiers and one-time secrets out of uvicorn access logs.

    Rewrites the request-target argument of the access record in place.
    Fail-safe: records that cannot be parsed are logged unchanged, and no log
    line is ever dropped (filter always returns True, never raises).
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            self._redact(record)
        except Exception:  # logging must never break a request
            pass
        return True

    @staticmethod
    def _redact(record: logging.LogRecord) -> None:
        args = record.args
        if not isinstance(args, tuple):
            return
        # uvicorn's own shape: (client, method, target, http_version, status).
        # Use the fixed position first so a crafted method token cannot shift it.
        if len(args) == 5 and isinstance(args[2], str):
            redacted = redact_access_log_target(args[2])
            if redacted != args[2]:
                record.args = (*args[:2], redacted, *args[3:])
            return
        for i in range(1, len(args)):
            version = args[i]
            if isinstance(version, str) and version in _ACCESS_LOG_HTTP_VERSIONS:
                target = args[i - 1]
                if isinstance(target, str):
                    redacted = redact_access_log_target(target)
                    if redacted != target:
                        record.args = (*args[: i - 1], redacted, *args[i:])
                return


def _install_access_log_redaction() -> None:
    """Attach the filter to the uvicorn.access logger (idempotent)."""
    access_logger = logging.getLogger("uvicorn.access")
    if not any(
        isinstance(existing, AccessLogRedactionFilter)
        for existing in access_logger.filters
    ):
        access_logger.addFilter(AccessLogRedactionFilter())


_install_access_log_redaction()

# ── Sentry Cloud Integration (Hybrid: Cloud + lokaler Fallback) ──────────────
SENTRY_ENABLED = False
_SENTRY_DSN = os.getenv("SENTRY_DSN_API", "")

_SENTRY_REDACTED = "[Filtered]"
# Normalisiert (lowercase, ohne "-"/"_"); Teilstring-Treffer werden redigiert.
_SENTRY_SENSITIVE_KEY_PARTS = (
    "adminkey", "apikey", "authorization", "cookie", "password",
    "privatekey", "secret", "token",
)
_SENTRY_DROPPED_HEADERS = {"xforwardedfor", "cookie"}
_SENTRY_URL_ORIGIN_RE = re.compile(r"https?://[^/?#\s]+", re.IGNORECASE)
_SENTRY_CONTACT_PATH_RE = re.compile(
    r"(/(?:v3/contacts|api/subscribers)/)[^/?#\s\"'<>]+", re.IGNORECASE,
)
_SENTRY_PROVIDER_QUERY_RE = re.compile(r"([?&]query=)[^&#]*", re.IGNORECASE)


def _sentry_provider_url(value: str) -> tuple[int, str] | None:
    """Find a configured provider origin, including in HTTP span descriptions."""
    if "://" not in value:
        return None
    from routers.newsletter import LISTMONK_URL
    from services.newsletter_service import BREVO_API

    providers = (BREVO_API, f"{LISTMONK_URL.rstrip('/')}/api")
    for match in _SENTRY_URL_ORIGIN_RE.finditer(value):
        try:
            host = urlsplit(match.group()).hostname
            for base in providers:
                parsed = urlsplit(base)
                if host and host == parsed.hostname:
                    return match.end(), parsed.path.rstrip("/")
        except ValueError:
            continue
    return None


def _sentry_redact_text(value: str) -> str:
    """Scrub provider targets and any value containing @ at any decoding stage."""
    value = redact_access_log_path(value)
    provider = _sentry_provider_url(value)
    if provider:
        end, prefix = provider
        target = value[end:]
        # Consume the entire target, even with unescaped quotes, slashes or
        # whitespace. Provider paths and queries may contain opaque identities.
        path = target.partition("?")[0].partition("#")[0]
        kept_prefix = prefix if path == prefix or path.startswith(f"{prefix}/") else ""
        value = f"{value[:end]}{kept_prefix}/{_SENTRY_REDACTED}"
        if "?" in target:
            value += f"?{_SENTRY_REDACTED}"
    value = _SENTRY_CONTACT_PATH_RE.sub(r"\1[Filtered]", value)
    # Listmonk's SQL filter may identify a subscriber by ID as well as email.
    value = _SENTRY_PROVIDER_QUERY_RE.sub(r"\1[Filtered]", value)
    # Over-redact instead of trying to recognize email syntax. Check every
    # stage because further decoding can change a literal '%' in a local part.
    if "@" in value:
        return _SENTRY_REDACTED
    decoded = value
    for _ in range(5):
        candidate = unquote(decoded)
        if candidate == decoded:
            break
        if "@" in candidate:
            return _SENTRY_REDACTED
        decoded = candidate
    # Retain ordinary URLs' escaping when no stage contains @.
    return value


def _sentry_norm_key(key: Any) -> str:
    return str(key).lower().replace("-", "").replace("_", "")


def _sentry_is_sensitive_key(key: Any) -> bool:
    norm = _sentry_norm_key(key)
    return any(part in norm for part in _SENTRY_SENSITIVE_KEY_PARTS)


def _sentry_redact(value: Any, *, redact_keys: bool = True, provider: bool = False) -> Any:
    """Recursively scrub secrets and email values, including nested telemetry data."""
    if isinstance(value, dict):
        provider = provider or any(
            isinstance(value.get(k), str) and _sentry_provider_url(value[k])
            for k in ("url", "http.url", "description", "message")
        )
        return {
            k: _SENTRY_REDACTED if redact_keys and _sentry_is_sensitive_key(k)
            else _SENTRY_REDACTED if provider and _sentry_norm_key(k) in {"path", "http.path", "http.target"}
            # ASGI-scope in Frame-Locals traegt die rohe Query unter "query_string"
            else (_SENTRY_REDACTED if provider else _sentry_redact_query(v))
            if _sentry_norm_key(k) in {"querystring", "http.query"}
            else _sentry_redact(v, redact_keys=redact_keys, provider=provider)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        redacted = [_sentry_redact(v, redact_keys=redact_keys, provider=provider) for v in value]
        # ASGI-Header in Frame-Locals werden als 2er-Listen serialisiert.
        if redact_keys and len(value) == 2 and isinstance(value[0], (str, bytes)) and _sentry_is_sensitive_key(value[0]):
            redacted[1] = _SENTRY_REDACTED
        return tuple(redacted) if isinstance(value, tuple) else redacted
    if isinstance(value, str):
        return _sentry_redact_text(value)
    return value


_SENTRY_SENSITIVE_QUERY_PREFIXES = tuple(
    prefix.replace("_", "") for prefix in _ACCESS_LOG_SENSITIVE_QUERY_PREFIXES
)
# Citizen identifiers/signatures carried in custom headers, e.g.
# X-Evaluation-Read-Signature (T-9098 review). Substring match on the
# normalized header name; deliberately narrower than the query set.
_SENTRY_SENSITIVE_HEADER_PARTS = ("nullifier", "signature", "publickey", "nonce")


def _sentry_is_sensitive_query_key(key: Any) -> bool:
    """Query keys: the generic secret words plus the EVA-008 access-log set
    (nullifier, signature, public key, SSO, OAuth code/state, nonce), matched
    as prefixes after normalization (case, "_", "-"), so publicKey is covered.
    Applied only to query keys, so dict keys such as status_code stay readable."""
    if _sentry_is_sensitive_key(key):
        return True
    norm = _sentry_norm_key(str(key).strip())
    return norm == "query" or any(norm.startswith(prefix) for prefix in _SENTRY_SENSITIVE_QUERY_PREFIXES)


def _sentry_is_sensitive_header(key: Any) -> bool:
    norm = _sentry_norm_key(key)
    return _sentry_is_sensitive_key(key) or any(part in norm for part in _SENTRY_SENSITIVE_HEADER_PARTS)


def _sentry_redact_url(url: Any) -> Any:
    """EVA-036: same path/query redaction as the access log (QR session id,
    newsletter confirm token, nullifier/signature query values)."""
    if not isinstance(url, str) or not url:
        return url
    return _sentry_redact_text(redact_access_log_target(url))


def _sentry_redact_query(query: Any) -> Any:
    if isinstance(query, str):
        if not query:
            return query
        # Frame-Locals serialisieren Bytes als repr: b'a=1&admin_key=...'
        if len(query) >= 3 and query[0] == "b" and query[1] in "'\"" and query[-1] == query[1]:
            return f"b{query[1]}{_sentry_redact_query(query[2:-1])}{query[1]}"
        pairs = parse_qsl(query, keep_blank_values=True)
        return urlencode([
            (k, _SENTRY_REDACTED if _sentry_is_sensitive_query_key(k) else _sentry_redact_text(v))
            for k, v in pairs
        ])
    if isinstance(query, list):
        return [
            [item[0], _SENTRY_REDACTED]
            if isinstance(item, (list, tuple)) and len(item) == 2
            and isinstance(item[0], str) and _sentry_is_sensitive_query_key(item[0])
            else _sentry_redact(item)
            for item in query
        ]
    return _sentry_redact(query)


# From "[parameters:" up to SQLAlchemy's trailing "(Background on this error ...)"
# line or the end of the text; values may themselves contain brackets.
_SQL_PARAMETERS_RE = re.compile(r"\[parameters: .*?(?=\n\(Background|\Z)", re.DOTALL)
_PG_DETAIL_RE = re.compile(r"(DETAIL:\s*).*?(?=\n|\Z)")


def _before_breadcrumb_filter(breadcrumb, hint):
    """Scrub HTTPX breadcrumbs before they enter Sentry's scope."""
    breadcrumb = _sentry_redact(breadcrumb)
    if not isinstance(breadcrumb, dict):
        return breadcrumb
    if isinstance(breadcrumb.get("description"), str):
        breadcrumb["description"] = _sentry_redact_url(breadcrumb["description"])
    data = breadcrumb.get("data")
    if isinstance(data, dict):
        for key in ("url", "http.url"):
            if key in data:
                data[key] = _sentry_redact_url(data[key])
        if "http.fragment" in data:
            data["http.fragment"] = _SENTRY_REDACTED
    return breadcrumb


def _before_send_filter(event, hint):
    """GDPR: keine PII/Secrets senden (Request-Body, Query, Header, Frame-Locals, Extras)."""
    request = event.get("request")
    if isinstance(request, dict):
        request.pop("env", None)
        headers = request.get("headers")
        if isinstance(headers, dict):
            request["headers"] = _sentry_redact({
                k: _SENTRY_REDACTED if _sentry_is_sensitive_header(k) else v
                for k, v in headers.items()
                if _sentry_norm_key(k) not in _SENTRY_DROPPED_HEADERS
            })
        for field in ("data", "cookies"):
            if field in request:
                request[field] = _sentry_redact(request[field])
        if "query_string" in request:
            request["query_string"] = _sentry_redact_query(request["query_string"])
        if "url" in request:
            request["url"] = _sentry_redact_url(request["url"])
    # Unmatched routes name the transaction after the raw URL (source "url");
    # route templates (source "route") carry no values and stay readable.
    transaction_info = event.get("transaction_info")
    if isinstance(transaction_info, dict) and transaction_info.get("source") == "url":
        event["transaction"] = _sentry_redact_url(event.get("transaction"))
    breadcrumbs = event.get("breadcrumbs")
    crumbs = breadcrumbs.get("values") if isinstance(breadcrumbs, dict) else breadcrumbs
    spans = event.get("spans") if isinstance(event.get("spans"), list) else []
    for item in [*(crumbs or []), *spans]:
        if not isinstance(item, dict):
            continue
        item.update(_before_breadcrumb_filter(item, hint))
    if "extra" in event:
        event["extra"] = _sentry_redact(event["extra"])
    for container in ("exception", "threads"):
        values = (event.get(container) or {}).get("values") or []
        for value in values:
            # Defense in depth next to hide_parameters: SQLAlchemy appends the
            # bound values as "[parameters: ...]" to DBAPI error text.
            # Postgres also echoes the offending values in "DETAIL: Key (...)=(...)"
            # / "Failing row contains (...)", in chained asyncpg exceptions too.
            if isinstance(value, dict) and isinstance(value.get("value"), str):
                text = _SQL_PARAMETERS_RE.sub("[parameters: [Filtered]]", value["value"])
                value["value"] = _PG_DETAIL_RE.sub(r"\1[Filtered]", text)
            frames = ((value or {}).get("stacktrace") or {}).get("frames") or []
            for frame in frames:
                if isinstance(frame, dict) and "vars" in frame:
                    frame["vars"] = _sentry_redact(frame["vars"])
    # Preserve protocol containers such as request.cookies while scrubbing every
    # string. Sensitive keys inside payloads were handled above.
    return _sentry_redact(event, redact_keys=False)


def _sentry_init_options(dsn: str) -> dict[str, Any]:
    """sentry_sdk.init-Optionen; Filter gilt fuer Error- UND Transaction-Events."""
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    from sentry_sdk.integrations.starlette import StarletteIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration
    from sentry_sdk.integrations.redis import RedisIntegration

    return {
        "dsn": dsn,
        # EVA-036 (T-9101): only WARNING+ log records become breadcrumbs (INFO
        # lines carry identifier prefixes); redis spans/breadcrumbs would carry
        # keys with QR session ids, SSO nonces and nullifiers, so redis
        # instrumentation is disabled.
        "integrations": [
            FastApiIntegration(),
            StarletteIntegration(),
            LoggingIntegration(level=logging.WARNING, event_level=logging.ERROR),
        ],
        "disabled_integrations": [RedisIntegration()],
        "traces_sample_rate": float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.1")),
        "environment": os.getenv("SENTRY_ENVIRONMENT", "production"),
        "send_default_pii": False,
        # Capture-Grenze: keine Frame-Locals, keine Request-Bodies (Filter unten = zweite Schicht)
        "include_local_variables": False,
        "max_request_body_size": "never",
        "before_send": _before_send_filter,
        "before_send_transaction": _before_send_filter,
        "before_breadcrumb": _before_breadcrumb_filter,
    }


if _SENTRY_DSN:
    try:
        import sentry_sdk

        sentry_sdk.init(**_sentry_init_options(_SENTRY_DSN))
        SENTRY_ENABLED = True
        logger.info("[SENTRY] Cloud aktiv — %s", os.getenv("SENTRY_ENVIRONMENT", "production"))
    except Exception as e:
        logger.warning("[SENTRY] Init fehlgeschlagen — lokaler Fallback: %s", e)


def capture_error(error: Exception, context: dict = None):
    """Hybrid: Sentry wenn aktiv, sonst lokal loggen."""
    if SENTRY_ENABLED:
        import sentry_sdk
        with sentry_sdk.new_scope() as scope:
            if context:
                for k, v in context.items():
                    scope.set_extra(k, v)
            sentry_sdk.capture_exception(error)
    else:
        local_error_logger.error("[LOCAL] %s: %s | %s", type(error).__name__, error, context)

from routers import identity, vaa, parliament, voting
from routers import arweave
from routers import scraper
from routers import public_api
from routers import export
from routers import analytics
from routers import mp
from routers import govgr
from routers import admin
from routers import notifications
from routers import municipal
from routers import payments
from routers import newsletter
from routers import contact
from routers import notify
from routers import diavgeia
from routers import agent
from routers import polis_qr
from routers import polis_tickets
from routers import sso
from routers import claude_agent
from routers import admin_account
from routers import representative
from routers import cplm
from routers import app_version
from routers import evaluation
from routers import newsletter_admin
from routers import zk
from routers import consensus_results

scheduler = AsyncIOScheduler()
FORUM_SYNC_LOCK_KEY = "scheduler:forum_sync:lock"
FORUM_SYNC_LOCK_TTL_SECONDS = int(os.getenv("FORUM_SYNC_LOCK_TTL_SECONDS", "540"))
FORUM_SYNC_JOB_TIMEOUT_SECONDS = max(FORUM_SYNC_LOCK_TTL_SECONDS - 30, 1)
_RELEASE_LOCK_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('del', KEYS[1])
end
return 0
"""


async def _acquire_forum_sync_lock() -> tuple[Any | None, str | None]:
    """Acquire a cross-worker lease for the forum sync scheduler job."""
    import redis.asyncio as aioredis

    redis_url = os.getenv("REDIS_URL", "redis://redis:6379")
    client = aioredis.from_url(redis_url, decode_responses=True)
    token = secrets.token_urlsafe(24)
    try:
        acquired = await client.set(
            FORUM_SYNC_LOCK_KEY,
            token,
            nx=True,
            ex=FORUM_SYNC_LOCK_TTL_SECONDS,
        )
    except Exception:
        await client.aclose()
        raise
    if acquired:
        return client, token
    await client.aclose()
    return None, None


async def _release_forum_sync_lock(client: Any, token: str) -> None:
    """Release only the forum-sync lease owned by this worker."""
    try:
        await client.eval(_RELEASE_LOCK_SCRIPT, 1, FORUM_SYNC_LOCK_KEY, token)
    except Exception as exc:
        logger.warning("[Forum] Could not release forum-sync lease: %s", exc)
    finally:
        try:
            await client.aclose()
        except Exception as exc:
            logger.warning("[Forum] Could not close forum-sync Redis client: %s", exc)


async def scheduled_scrape():
    """Scrape parliament bills every 24 hours (MOD-03 cron + MOD-10 scraper).
    Fetches from hellenicparliament.gr API and upserts new bills into DB.
    """
    from services.representation_cache import commit_and_invalidate_representation
    from routers.scraper import prefer_scraped_title, scrape_parliament_bills
    from services.scraper_state import record_run, record_success, record_failure, is_circuit_open
    from services.content_provenance import apply_official_summary
    from services.error_pages import looks_like_error_page
    from services.source_identity import find_existing_parliament_bill
    from database import AsyncSessionLocal
    from models import ParliamentBill, BillStatus
    from sqlalchemy import select
    import hashlib

    name = "parliament"
    try:
        if await is_circuit_open(name):
            logger.warning("[MOD-03] Circuit breaker OPEN for %s — skipping", name)
            report_outcome("skipped")
            return
        await record_run(name)
        bills = await scrape_parliament_bills(limit=20, require_dates=True)
        logger.info(f"[MOD-03] Scheduled scrape: {len(bills)} bills fetched from API")

        if not bills:
            await record_failure(name, "no dated Parliament bills fetched")
            return

        inserted = 0
        updated = 0
        inserted_notifications = []
        async with AsyncSessionLocal() as db:
            for b in bills:
                title = (b.get("title_el") or "").strip()
                if not title or len(title) < 10:
                    continue

                # Generate stable ID: law_num > law_id (from Jina URL) > title hash
                law_num = b.get("law_num")
                law_id = b.get("law_id")  # UUID from parliament URL
                if law_num:
                    bill_id = f"GR-{law_num}".replace(" ", "-")[:50]
                elif law_id:
                    bill_id = f"GR-{law_id[:8]}"
                else:
                    h = hashlib.sha256(title.encode()).hexdigest()[:8]
                    bill_id = f"GR-AUTO-{h}"

                b = dict(b)
                if looks_like_error_page(b.get("summary_long_el")):
                    b["summary_long_el"] = None

                # Parse vote date if available (strip tz for naive DB column)
                vote_date = None
                if b.get("date"):
                    try:
                        from datetime import datetime as dt
                        vote_date = dt.fromisoformat(b["date"]).replace(tzinfo=None)
                    except (ValueError, TypeError):
                        pass

                # Parse submitted_date (strip tz for naive DB column)
                submitted_date = None
                if b.get("submitted_date"):
                    try:
                        from datetime import datetime as dt
                        submitted_date = dt.fromisoformat(b["submitted_date"]).replace(tzinfo=None)
                    except (ValueError, TypeError):
                        pass

                # Existing rows keep votes/forum/status, but scraper metadata may move
                # forward as Parliament phases change on all-laws.
                existing_bill = await find_existing_parliament_bill(
                    db, bill_id=bill_id, url=b.get("url"),
                )
                if existing_bill:
                    changed = False
                    preferred_title = prefer_scraped_title(existing_bill.title_el, title)
                    if preferred_title and preferred_title != existing_bill.title_el:
                        existing_bill.title_el = preferred_title
                        changed = True
                    if b.get("url") and existing_bill.parliament_url != b.get("url"):
                        existing_bill.parliament_url = b.get("url")
                        changed = True
                    if b.get("summary_long_el") and not existing_bill.summary_long_el:
                        existing_bill.summary_long_el = b.get("summary_long_el")
                        changed = True
                    if apply_official_summary(
                        existing_bill, "summary_short_el", b.get("summary_short_el")
                    ):
                        changed = True
                    if apply_official_summary(existing_bill, "pill_el", b.get("pill_el")):
                        changed = True
                    if submitted_date and existing_bill.submitted_date != submitted_date:
                        existing_bill.submitted_date = submitted_date
                        changed = True
                    if vote_date and existing_bill.parliament_vote_date != vote_date:
                        existing_bill.parliament_vote_date = vote_date
                        changed = True
                    if b.get("ministry") and not existing_bill.categories:
                        existing_bill.categories = [b["ministry"]]
                        changed = True
                    if changed:
                        updated += 1
                    continue

                new_bill = ParliamentBill(
                    id=bill_id,
                    title_el=title,
                    status=BillStatus.ANNOUNCED,
                    parliament_url=b.get("url"),
                    parliament_vote_date=vote_date,
                    submitted_date=submitted_date,
                    pill_el=b.get("pill_el"),
                    summary_short_el=b.get("summary_short_el"),
                    summary_long_el=b.get("summary_long_el"),
                    categories=[b["ministry"]] if b.get("ministry") else None,
                )
                db.add(new_bill)
                inserted += 1
                inserted_notifications.append(b)

            if inserted > 0 or updated > 0:
                await commit_and_invalidate_representation(db)
                logger.info("[MOD-03] Upserted %d new, updated %d existing bills into DB", inserted, updated)
                # Notify community about new bills
                try:
                    from services.telegram_community import notify_announced
                    for b in inserted_notifications:
                        title = (b.get("title_el") or "")[:150]
                        if title:
                            await notify_announced(b.get("law_id", "")[:8] or "new", title, b.get("submitted_date"))
                except Exception as e:
                    logger.warning("[MOD-03] Telegram notify failed: %s", e)

                # Parliament may surface bills after the vote date has already
                # passed. Run the existing lifecycle catch-up immediately after
                # scrape/upsert so monitor does not alert before the hourly job.
                try:
                    from services.bill_lifecycle import run_bill_lifecycle

                    lifecycle_stats = await run_bill_lifecycle(db)
                    if lifecycle_stats.get("transitioned", 0) > 0:
                        logger.info("[MOD-03] Post-scrape lifecycle catch-up: %s", lifecycle_stats)
                except Exception as e:
                    logger.warning("[MOD-03] Post-scrape lifecycle catch-up failed: %s", e)

        await record_success(name)
    except Exception as e:
        logger.error(f"[MOD-03] Scheduled scrape failed: {e}")
        await record_failure(name, str(e))


async def scheduled_notify_new_bills():
    """Check for new ACTIVE bills and push-notify registered devices."""
    import redis.asyncio as aioredis
    from sqlalchemy import select
    from database import AsyncSessionLocal
    from models import ParliamentBill, BillStatus
    from routers.notify import notify_all
    from services.bill_visibility import public_bill_filter
    from services.scraper_state import record_run, record_success, record_failure

    name = "notify_new_bills"
    try:
        await record_run(name)
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379"), decode_responses=True)
        async with AsyncSessionLocal() as db:
            result = await db.execute(
                select(ParliamentBill).where(ParliamentBill.status == BillStatus.ACTIVE, public_bill_filter())
            )
            for bill in result.scalars().all():
                key = f"notified:new_bill:{bill.id}"
                if await r.exists(key):
                    continue
                await notify_all("new_bill", {
                    "title": "🗳️ Νέα Ψηφοφορία",
                    "body": bill.title_el[:100],
                    "bill_id": bill.id,
                })
                await r.setex(key, 604800, "1")  # 7 days TTL
                logger.info(f"[MOD-20] Notified: new bill {bill.id}")
        await r.aclose()
        await record_success(name)
    except Exception as e:
        logger.error(f"[MOD-20] Notify new bills failed: {e}")
        await record_failure(name, str(e))


async def scheduled_push_categories():
    """Data-only pushes for bill_announced and system_update (T-652).

    Off unless PUSH_DATA_ONLY_CATEGORIES=1; then only bills announced in the
    last 48 h are considered, each event is sent once (Redis claim/dedup).
    Also catches up vote_24h for public WINDOW_24H bills whose transition push
    was deferred (cap) or not accepted, and a missed Monday weekly digest.
    """
    from services.push_categories import (
        announced_recently,
        data_only_enabled,
        push_bill_announced,
        push_system_update,
        push_vote_24h,
        weekly_digest_due,
    )

    if not data_only_enabled():
        report_outcome("skipped")
        return
    from datetime import datetime, timezone
    import redis.asyncio as aioredis
    from sqlalchemy import select
    from database import AsyncSessionLocal
    from models import ParliamentBill, BillStatus
    from routers.app_version import LATEST_VERSION
    from services.bill_visibility import public_bill_filter

    r = aioredis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379"), decode_responses=True)
    try:
        now = datetime.now(timezone.utc)
        async with AsyncSessionLocal() as db:
            result = await db.execute(
                select(ParliamentBill).where(
                    ParliamentBill.status == BillStatus.ANNOUNCED, public_bill_filter(),
                )
            )
            for bill in result.scalars().all():
                if announced_recently(bill, now):
                    await push_bill_announced(r, bill)
            window = await db.execute(
                select(ParliamentBill).where(
                    ParliamentBill.status == BillStatus.WINDOW_24H, public_bill_filter(),
                )
            )
            for bill in window.scalars().all():
                await push_vote_24h(r, bill)
        await push_system_update(r, LATEST_VERSION)
    except Exception as e:
        logger.error(f"[MOD-20] Data-only category push failed: {e}")
        report_outcome("failed")
    finally:
        await r.aclose()
    if weekly_digest_due(datetime.now(timezone.utc)):
        await scheduled_weekly_digest()


async def scheduled_weekly_digest():
    """Weekly data-only digest push, at most once per ISO week (T-652)."""
    from services.push_categories import data_only_enabled, push_weekly_digest

    if not data_only_enabled():
        report_outcome("skipped")
        return
    from datetime import datetime, timedelta, timezone
    import redis.asyncio as aioredis
    from sqlalchemy import func, select
    from database import AsyncSessionLocal
    from models import ParliamentBill, BillStatus
    from services.bill_visibility import public_bill_filter

    r = aioredis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379"), decode_responses=True)
    try:
        now = datetime.now(timezone.utc)
        async with AsyncSessionLocal() as db:
            active = await db.scalar(select(func.count()).select_from(ParliamentBill).where(
                ParliamentBill.status.in_([BillStatus.ACTIVE, BillStatus.WINDOW_24H]), public_bill_filter(),
            ))
            results = await db.scalar(select(func.count()).select_from(ParliamentBill).where(
                ParliamentBill.status == BillStatus.PARLIAMENT_VOTED,
                ParliamentBill.status_changed_at >= (now - timedelta(days=7)).replace(tzinfo=None),
                public_bill_filter(),
            ))
        await push_weekly_digest(r, int(active or 0), int(results or 0), now=now)
    except Exception as e:
        logger.error(f"[MOD-20] Weekly digest push failed: {e}")
        report_outcome("failed")
    finally:
        await r.aclose()


async def scheduled_notify_results():
    """Check for new PARLIAMENT_VOTED bills and push-notify results."""
    import redis.asyncio as aioredis
    from sqlalchemy import select
    from database import AsyncSessionLocal
    from models import ParliamentBill, BillStatus
    from routers.notify import notify_all
    from services.bill_visibility import public_bill_filter
    from services.scraper_state import record_run, record_success, record_failure

    name = "notify_results"
    try:
        await record_run(name)
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379"), decode_responses=True)
        async with AsyncSessionLocal() as db:
            result = await db.execute(
                select(ParliamentBill).where(ParliamentBill.status == BillStatus.PARLIAMENT_VOTED, public_bill_filter())
            )
            for bill in result.scalars().all():
                key = f"notified:result:{bill.id}"
                if await r.exists(key):
                    continue
                await notify_all("result", {
                    "title": "📊 Αποτέλεσμα Ψηφοφορίας",
                    "body": bill.title_el[:100],
                    "bill_id": bill.id,
                })
                await r.setex(key, 604800, "1")
                logger.info(f"[MOD-20] Notified: result {bill.id}")
        await r.aclose()
        await record_success(name)
    except Exception as e:
        logger.error(f"[MOD-20] Notify results failed: {e}")
        await record_failure(name, str(e))


async def scheduled_diavgeia_scrape():
    """Scrape Diavgeia municipal decisions every 48h (MOD-21)."""
    from services.scraper_state import record_run, record_success, record_failure, is_circuit_open
    from services.diavgeia_scraper import scrape_decisions
    from database import AsyncSessionLocal

    scrape_error_count = 0
    scrape_capped_types = []
    conversion_failed = False
    name = "diavgeia_municipal"
    try:
        if await is_circuit_open(name):
            logger.warning("[MOD-21] Circuit breaker OPEN for %s — skipping", name)
            report_outcome("skipped")
            return
        await record_run(name)
        async with AsyncSessionLocal() as session:
            result = await scrape_decisions(
                session=session,
                decision_type_uids=["Α.1.1", "Α.2", "2.4.1", "2.4.2"],
                max_pages=5,
                dry_run=False,
            )
            logger.info("[MOD-21] Scheduled Diavgeia scrape: %d fetched, %d inserted, %d errors",
                        result.fetched, result.inserted, len(result.errors))
            if result.errors:
                scrape_error_count = len(result.errors)
                logger.warning("[MOD-21] Scrape errors: %s", result.errors[:3])
            if result.capped_types:
                # The page budget was fully spent for these types — this run
                # is not provably complete; surface it rather than claiming
                # a clean success for a possibly-partial fetch.
                scrape_capped_types = result.capped_types
                logger.warning("[MOD-21] Hit max_pages for types: %s", result.capped_types)

        # NEA-199: Convert new decisions to votable bills
        try:
            from services.diavgeia_scraper import backfill_diavgeia_bill_dates, convert_decisions_to_bills
            async with AsyncSessionLocal() as session:
                conv = await convert_decisions_to_bills(session)
                if conv["created"] > 0:
                    logger.info("[NEA-199] Converted %d Diavgeia decisions to bills", conv["created"])
                if conv.get("rejected", 0) > 0:
                    # Rows rejected by the DB (constraint/PK) are a real
                    # failure, not a benign skip — the savepoint keeps the
                    # batch moving, but a permanently-rejected row must
                    # still surface as degraded, not a clean success.
                    conversion_failed = True
                    logger.warning("[NEA-199] %d decisions rejected during conversion", conv["rejected"])
                backfilled = await backfill_diavgeia_bill_dates(session)
                if backfilled > 0:
                    logger.info("[NEA-199] Backfilled %d Diavgeia bill source dates", backfilled)
        except Exception as e:
            conversion_failed = True
            logger.warning("[NEA-199] Conversion failed (non-blocking): %s", type(e).__name__)

        if scrape_error_count:
            await record_success(name, "degraded", "scrape_errors", scrape_error_count)
        elif conversion_failed:
            await record_success(name, "degraded", "conversion_failed", 1)
        elif scrape_capped_types:
            await record_success(name, "degraded", "page_cap_reached", len(scrape_capped_types))
        else:
            await record_success(name)
    except Exception as e:
        logger.error("[MOD-21] Scheduled Diavgeia scrape failed: %s", type(e).__name__)
        await record_failure(name, type(e).__name__)


async def scheduled_forum_sync():
    """Sync bills to Discourse forum every 10 min."""
    from services.discourse_sync import (
        DISCOURSE_API_KEY,
        FORUM_SYNC_ENABLED,
        _category_cache,
        sync_changed_bills_to_forum,
        sync_new_bills_to_forum,
    )
    from services.scraper_state import record_run, record_success, record_failure
    _category_cache.clear()
    name = "forum_sync"
    lock_client = None
    lock_token = None
    try:
        if not FORUM_SYNC_ENABLED or not DISCOURSE_API_KEY:
            await record_run(name)
            await record_success(name)
            report_outcome("skipped")
            logger.debug("[Forum] Sync disabled — recording idle state")
            return
        if attempt.get() is not None:
            lock_token = "scheduler-owned"
        else:
            lock_client, lock_token = await _acquire_forum_sync_lock()
        if not lock_token:
            report_outcome("lock_busy")
            logger.debug("[Forum] Another worker owns the forum-sync lease — skipping")
            return
        await record_run(name)
        from database import engine
        from sqlalchemy.ext.asyncio import async_sessionmaker
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        async with asyncio.timeout(FORUM_SYNC_JOB_TIMEOUT_SECONDS):
            async with session_factory() as db:
                creation_stats = await sync_new_bills_to_forum(db)
                refresh_stats = await sync_changed_bills_to_forum(db)
                if creation_stats["created"] or creation_stats["failed"]:
                    logger.info("[Forum] New topic sync: %s", creation_stats)
                if refresh_stats["refreshed"] or refresh_stats["failed"]:
                    logger.info("[Forum] Existing topic refresh: %s", refresh_stats)
                if creation_stats["failed"] or refresh_stats["failed"]:
                    raise RuntimeError(
                        "Forum sync completed with failures: "
                        f"new={creation_stats['failed']}, refresh={refresh_stats['failed']}"
                    )
        await record_success(name)
    except Exception as e:
        error = (
            f"Forum sync exceeded {FORUM_SYNC_JOB_TIMEOUT_SECONDS}s lease deadline"
            if isinstance(e, TimeoutError)
            else str(e)
        )
        logger.error("[Forum] Sync failed: %s", error)
        await record_failure(name, error)
    finally:
        if lock_client is not None and lock_token is not None:
            await _release_forum_sync_lock(lock_client, lock_token)


async def scheduled_bill_lifecycle():
    """Auto-transition bills based on parliament_vote_date (every 1h)."""
    from services.bill_lifecycle import run_bill_lifecycle
    from services.scraper_state import record_run, record_success, record_failure
    from database import AsyncSessionLocal
    name = "bill_lifecycle"
    try:
        await record_run(name)
        async with AsyncSessionLocal() as db:
            stats = await run_bill_lifecycle(db)
            if stats["transitioned"] > 0:
                logger.info("[LIFECYCLE] %s", stats)
        await record_success(name)
    except Exception as e:
        logger.error("[LIFECYCLE] Failed: %s", e)
        await record_failure(name, str(e))


async def scheduled_cplm_refresh():
    """Refresh CPLM aggregate cache every 6 hours."""
    from services.cplm import refresh_cplm_cache
    from services.scraper_state import record_run, record_success, record_failure
    from database import AsyncSessionLocal
    name = "cplm_refresh"
    try:
        await record_run(name)
        async with AsyncSessionLocal() as db:
            result = await refresh_cplm_cache(db)
            logger.info("[CPLM] Refreshed: x=%.4f y=%.4f voters=%d", result["x"], result["y"], result["total_voters"])
        await record_success(name)
    except Exception as e:
        logger.error("[CPLM] Refresh failed: %s", e)
        await record_failure(name, str(e))


async def scheduled_greek_topics():
    """Scrape Greek news RSS and create forum topics every 6 hours."""
    from services.scraper_state import record_run, record_success, record_failure, is_circuit_open
    name = "greek_topics"
    try:
        try:
            from services.greek_topics_scraper import scrape_greek_topics, GREEK_SCRAPER_ENABLED
        except ImportError:
            logger.debug("[GreekScraper] Module nicht verfuegbar — Job deaktiviert")
            await record_run(name)
            await record_success(name)
            report_outcome("skipped")
            return

        if not GREEK_SCRAPER_ENABLED:
            await record_run(name)
            await record_success(name)
            logger.debug("[GreekScraper] Disabled — recording idle state")
            report_outcome("skipped")
            return
        if await is_circuit_open(name):
            logger.warning("[GreekScraper] Circuit breaker OPEN — skipping")
            report_outcome("skipped")
            return
        await record_run(name)
        stats = await scrape_greek_topics()
        logger.info("[GreekScraper] %s", stats)
        await record_success(name)
    except Exception as e:
        logger.error("[GreekScraper] Failed: %s", e)
        await record_failure(name, str(e))


async def scheduled_newsletter_reconfirm_expiry() -> None:
    """Daily idempotent expiry, guarded by the scheduler's cross-worker lease."""
    from routers.newsletter import expire_reconfirmations
    try:
        counts = await expire_reconfirmations(dry_run=False)
        logger.info("[NEWSLETTER] Reconfirmation expiry expired=%d deleted=%d pending=%d failed=%d",
                    counts["expired"], counts["deleted"], counts["pending"], counts["failed"])
        if counts["failed"]:
            report_outcome("failed")
    except Exception:
        logger.error("[NEWSLETTER] Reconfirmation expiry unavailable; retry retained")
        report_outcome("failed")


async def scheduled_newsletter_list_cleanup() -> None:
    """Remove isolated campaign lists left behind for more than 24 hours."""
    from services.newsletter_dispatch import cleanup_temporary_campaign_lists
    try:
        counts = await cleanup_temporary_campaign_lists()
        if counts["failed"]:
            report_outcome("failed")
    except Exception:
        logger.error("[NEWSLETTER] Temporary list cleanup unavailable")
        report_outcome("failed")


async def scheduled_monthly_newsletter() -> None:
    """Send monthly report newsletter on 1st of each month at 09:00 UTC."""
    from services.newsletter_service import send_monthly_report
    from database import AsyncSessionLocal
    try:
        async with AsyncSessionLocal() as db:
            success = await send_monthly_report(db)
            if success:
                logger.info("[NEWSLETTER] Monthly report sent")
            else:
                logger.warning("[NEWSLETTER] Monthly report failed")
                report_outcome("failed")
    except Exception:
        logger.error("[NEWSLETTER] Monthly report unavailable")
        report_outcome("failed")


async def scheduled_completeness_check():
    """Check PARLIAMENT_VOTED bills for missing party_votes/summary and re-scrape."""
    from services.representation_cache import commit_and_invalidate_representation
    from services.scraper_state import record_run, record_success, record_failure
    from database import AsyncSessionLocal
    name = "completeness_check"
    counts = {"fetched": 0, "skipped": 0, "failed": 0}
    try:
        await record_run(name)
        async with AsyncSessionLocal() as db:
            from sqlalchemy import select, or_
            from models import ParliamentBill, BillStatus
            from services.parliament_fetcher import (
                _DOCUMENT_BLOCK_HEADING,
                _is_parliament_document_block_only,
                store_fetched_text,
                _fetch_bill_text_result,
            )

            text_candidate_statuses = [
                BillStatus.ACTIVE,
                BillStatus.WINDOW_24H,
                BillStatus.PARLIAMENT_VOTED,
                BillStatus.OPEN_END,
            ]
            result = await db.execute(
                select(ParliamentBill).where(
                    ParliamentBill.source == "PARLIAMENT",
                    ParliamentBill.parliament_url.isnot(None),
                    ParliamentBill.status.in_(text_candidate_statuses),
                    or_(
                        ParliamentBill.summary_long_el.is_(None),
                        ParliamentBill.summary_long_el.like(f"{_DOCUMENT_BLOCK_HEADING}%"),
                    ),
                )
            )
            text_candidates = [
                bill for bill in result.scalars().all()
                if bill.summary_long_el is None or _is_parliament_document_block_only(bill.summary_long_el)
            ]

            # Find PARLIAMENT_VOTED/OPEN_END bills with missing party votes
            result = await db.execute(
                select(ParliamentBill).where(
                    ParliamentBill.source == "PARLIAMENT",
                    ParliamentBill.status.in_([BillStatus.PARLIAMENT_VOTED, BillStatus.OPEN_END]),
                    ParliamentBill.party_votes_parliament.is_(None),
                )
            )
            party_vote_candidates = result.scalars().all()
            incomplete = list({bill.id: bill for bill in [*text_candidates, *party_vote_candidates]}.values())
            if not incomplete:
                await record_success(name)
                return

            logger.info("[COMPLETENESS] %d bills with missing data", len(incomplete))
            text_errors = 0
            for bill in incomplete:
                # Try to scrape parliament text if summary missing
                if (
                    bill.parliament_url
                    and (bill.summary_long_el is None or _is_parliament_document_block_only(bill.summary_long_el))
                ):
                    try:
                        text, outcome = await _fetch_bill_text_result(bill.id, bill.parliament_url, source=bill.source)
                        if outcome == "skipped":
                            counts["skipped"] += 1
                        elif outcome == "fetched" and store_fetched_text(bill, text, limit=10000):
                            counts["fetched"] += 1
                        else:
                            counts["failed"] += 1
                            text_errors += 1
                    except Exception as e:
                        logger.warning("[COMPLETENESS] Text fetch error=%s", type(e).__name__)
                        counts["failed"] += 1
                        text_errors += 1
                else:
                    counts["skipped"] += 1

                # Log missing party votes (manual entry required via dashboard)
                if not bill.party_votes_parliament:
                    logger.info("[COMPLETENESS] Parliament party votes missing; awaiting admin input")

            await commit_and_invalidate_representation(db)
        await record_success(
            name,
            outcome="degraded" if text_errors else "clean",
            reason="scrape_errors" if text_errors else "none",
            count=text_errors,
        )
    except Exception as e:
        counts["failed"] += 1
        logger.error("[COMPLETENESS] error=%s", type(e).__name__)
        await record_failure(name, type(e).__name__)
    finally:
        logger.info("[COMPLETENESS] fetched=%d skipped=%d failed=%d",
                    counts["fetched"], counts["skipped"], counts["failed"])


async def scheduled_zk_arweave_publication():
    """Publish eligible pending ZK receipts once their anonymity set is large enough."""
    from database import AsyncSessionLocal
    from services.zk_arweave_publisher import publish_auto_zk_arweave_receipts

    try:
        async with AsyncSessionLocal() as db:
            results = await publish_auto_zk_arweave_receipts(db)
        if results:
            published = sum(item.published for item in results)
            skipped = sum(item.skipped_small_group for item in results)
            failed = sum(item.failed for item in results)
            if failed:
                report_outcome("failed")
            logger.info(
                "[ZK-ARWEAVE] Auto publication checked %d scopes: published=%d skipped_small_group=%d failed=%d",
                len(results),
                published,
                skipped,
                failed,
            )
    except Exception as e:
        logger.warning("[ZK-ARWEAVE] Auto publication failed: %s", e)
        report_outcome("failed")


async def scheduled_finance_export() -> None:
    """Export PII-free donation events when the private runtime gate is open."""
    from routers.payments import _get_redis
    from services.finance_export import FinanceExportError, export_pending_finance_events

    try:
        result = await export_pending_finance_events(await _get_redis())
        if result.exported:
            logger.info("[FINANCE-EXPORT] Exported %d PII-free events", result.exported)
        if result.quarantined:
            logger.error("[FINANCE-EXPORT] Quarantined %d invalid event; private review required", result.quarantined)
            report_outcome("failed")
    except FinanceExportError as exc:
        logger.warning("[FINANCE-EXPORT] Batch retained: %s", exc)
        report_outcome("failed")
    except Exception as exc:
        logger.warning("[FINANCE-EXPORT] Batch retained after %s", type(exc).__name__)
        report_outcome("failed")


@asynccontextmanager
async def lifespan(app):
    # Startup
    validate_server_salt_config()
    validate_identity_kdf_config()
    sso.validate_forum_sso_config()
    await add_persisted_interval_job(scheduler, scheduled_completeness_check, hours=6, name="completeness_check")
    await add_persisted_interval_job(scheduler, scheduled_scrape, hours=24, name="parliament", job_id="parliament_scrape")
    add_observed_job(scheduler, scheduled_notify_new_bills, IntervalTrigger(minutes=30), name="notify_new_bills")
    add_observed_job(scheduler, scheduled_notify_results, IntervalTrigger(hours=1), name="notify_results")
    add_observed_job(scheduler, scheduled_push_categories, IntervalTrigger(minutes=30), name="push_categories")
    add_observed_job(scheduler, scheduled_weekly_digest, CronTrigger(day_of_week="mon", hour=7, minute=0), name="weekly_digest")
    await add_persisted_interval_job(scheduler, scheduled_diavgeia_scrape, hours=48, name="diavgeia_municipal")
    add_observed_job(scheduler, scheduled_forum_sync, IntervalTrigger(minutes=10), name="forum_sync")
    add_observed_job(scheduler, scheduled_bill_lifecycle, IntervalTrigger(hours=1), name="bill_lifecycle")
    add_observed_job(scheduler, scheduled_zk_arweave_publication, IntervalTrigger(minutes=30), name="zk_arweave_publication")
    add_observed_job(scheduler, scheduled_finance_export, IntervalTrigger(minutes=5), name="finance_export")
    await add_persisted_interval_job(scheduler, scheduled_cplm_refresh, hours=6, name="cplm_refresh")
    await add_persisted_interval_job(scheduler, scheduled_greek_topics, hours=6, name="greek_topics")
    add_observed_job(scheduler, scheduled_monthly_newsletter, CronTrigger(day=1, hour=9, minute=0), name="monthly_newsletter")
    add_observed_job(scheduler, scheduled_newsletter_reconfirm_expiry, CronTrigger(minute=0, timezone="UTC"), name="newsletter_reconfirm_expiry")
    add_observed_job(scheduler, scheduled_newsletter_list_cleanup, CronTrigger(minute=15, timezone="UTC"), name="newsletter_list_cleanup")
    await initialize_job_states(scheduler)
    install_schedule_listener(scheduler)
    scheduler.start()
    logger.info("[Scheduler] Started — completeness 6h, lifecycle 1h, ZK-Arweave 30m, parliament 24h, diavgeia 48h, notify-bills 30m, notify-results 1h, forum-sync 10m, greek-topics 6h, newsletter 1st/month")

    # Short-interval catch-up only. Long intervals already have their first run
    # restored above; a separate immediate job would bypass the startup delay.
    try:
        import redis.asyncio as aioredis
        r = aioredis.Redis(host=os.getenv("REDIS_HOST", "redis"), port=6379, db=0, decode_responses=True)
        catchup_jobs = {
            "bill_lifecycle": (scheduled_bill_lifecycle, 3600),
            "forum_sync": (scheduled_forum_sync, 600),
        }
        for name, (func, interval_sec) in catchup_jobs.items():
            last_run = await r.get(f"scraper:{name}:last_run")
            if last_run:
                from datetime import datetime, timezone
                try:
                    lr = datetime.fromisoformat(last_run)
                    age = (datetime.now(timezone.utc) - lr).total_seconds()
                    if age >= interval_sec:
                        logger.info("[Scheduler] Catch-up: %s overdue by %.0fh, triggering now", name, age / 3600)
                        scheduler.modify_job(name, next_run_time=datetime.now(timezone.utc))
                except Exception:
                    pass
        await r.aclose()
    except Exception as e:
        logger.warning("[Scheduler] Catch-up check failed: %s", e)

    yield
    # Shutdown
    scheduler.shutdown()
    logger.info("[Scheduler] Shut down")


_is_dev = os.getenv("ENVIRONMENT", "production") != "production"

app = FastAPI(
    title="Ekklesia.gr API",
    description="Ψηφιακή Πλατφόρμα Αμέσης Δημοκρατίας — Backend API",
    version="0.1.0",
    docs_url="/docs" if _is_dev else None,
    redoc_url="/redoc" if _is_dev else None,
    openapi_url="/openapi.json" if _is_dev else None,
    lifespan=lifespan,
    # FastAPI >=0.142 ships native OpenTelemetry that auto-exports when OTEL_*
    # endpoints are set. Request spans would carry paths, timings and client
    # metadata, so keep it off explicitly (anonymity is non-negotiable).
    telemetry={
        "tracing": False,
        "metrics": False,
        "logs": False,
        "operation_spans": False,
        "auto_configure": False,
    },
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
app.add_exception_handler(StarletteHTTPException, rate_limit_http_exception_handler)


@app.exception_handler(Exception)
async def server_error_response(request: Request, exc: Exception) -> PlainTextResponse:
    # Starlette creates unhandled 500 responses outside user middleware.
    # Preserve its default body and status while covering those responses too.
    return PlainTextResponse(
        "Internal Server Error", status_code=500,
        headers={"Content-Security-Policy": API_CSP, "X-Content-Type-Options": "nosniff"},
    )


# Middleware enforces defaults on direct routes (e.g. /health), not on current
# FastAPI _IncludedRouter entries. Router coverage requires explicit decorators
# or handler-level Redis guards; do not assume an API-wide 60/min ceiling.
# Added before CORSMiddleware so 429 responses still carry CORS headers.
app.add_middleware(SlowAPIMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://ekklesia.gr",
        "https://www.ekklesia.gr",
        "https://api.ekklesia.gr",
        "https://dashboard.ekklesia.gr",
        "https://test.ekklesia.gr",
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-API-Key"],
    expose_headers=["X-Data-License", "X-Rep-Role", "X-Vote-Read-Integrity", "Retry-After"],
)


@app.middleware("http")
async def add_noindex_header(request: Request, call_next):
    """Prevent search engines from indexing API responses."""
    response = await call_next(request)
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


# CSP belongs to the app so HTML documents can use a narrower resource policy.
# Keep this outside CORS and SlowAPI, including their early responses.
app.add_middleware(
    SecurityHeadersMiddleware,
    documentation_paths={
        "/docs": "swagger", "/redoc": "redoc", "/docs/oauth2-redirect": "oauth2",
    } if _is_dev else None,
)


app.include_router(identity.router)
app.include_router(identity.router_v2)
app.include_router(vaa.router)
app.include_router(parliament.router)
app.include_router(voting.router)
app.include_router(arweave.router)
app.include_router(scraper.router)
app.include_router(public_api.router)
app.include_router(export.router)
app.include_router(analytics.router)
app.include_router(mp.router)
app.include_router(govgr.router)
app.include_router(admin.router)
app.include_router(notifications.router)
app.include_router(municipal.router)
app.include_router(payments.router)
app.include_router(newsletter.router)
app.include_router(contact.router)
app.include_router(notify.router)
app.include_router(diavgeia.router)
app.include_router(agent.router)
app.include_router(polis_qr.router)
app.include_router(polis_tickets.router)
app.include_router(sso.router)
app.include_router(claude_agent.router)
app.include_router(admin_account.router)
app.include_router(representative.router)
app.include_router(cplm.router)
app.include_router(app_version.router)
app.include_router(evaluation.router)
app.include_router(newsletter_admin.router)
app.include_router(zk.router)
app.include_router(consensus_results.router)

@app.get("/health")
@limiter.exempt
async def health():
    return {
        "status": "ok",
        "service": "ekklesia-api",
        "version": "0.1.0",
        "modules": [
            "MOD-01 Identity (HLR + Ed25519)",
            "MOD-02 VAA (Political Compass)",
            "MOD-03 Parliament Scraper",
            "MOD-04 CitizenVote (Ed25519 Signing)",
            "MOD-05 Divergence Score",
            "MOD-06 Analytics",
            "MOD-07 Notifications",
            "MOD-08 Arweave Archive",
            "MOD-09 gov.gr OAuth (deferred)",
            "MOD-10 AI Scraper (4-Channel Pipeline)",
            "MOD-11 Public API (CC BY 4.0)",
            "MOD-12 MP Comparison",
            "MOD-14 Relevance + Data Export",
            "MOD-15 Admin Panel",
            "MOD-16 Municipal Governance",
            "MOD-18 Community Donations (Stripe)",
            "MOD-19 Newsletter (Listmonk + Brevo)",
            "MOD-20 Push Notifications (Expo)",
            "MOD-21 Diavgeia Integration",
            "MOD-22 RAG Agent",
            "MOD-23 Greek Topics Scraper (disabled)",
            "MOD-24 CPLM (Citizens Political Liquid Mirror)",
            "MOD-25 Politikoi — Liquid Evaluation",
        ]
    }

@app.get("/api/v1/health/modules", dependencies=[Depends(enforce_route_limit)])
@public_heavy
async def health_modules(request: Request = None):
    """Detailed per-module health status for live wiki indicators."""
    import redis.asyncio as aioredis
    import httpx

    redis_url = os.getenv("REDIS_URL", "redis://redis:6379")
    r = aioredis.from_url(redis_url, decode_responses=True)

    modules = {}

    # Helper: check scraper state from Redis
    async def scraper_status(name: str) -> dict:
        from services.scraper_state import classify, parse_error_count, safe_outcome
        try:
            raw_count = await r.get(f"scraper:{name}:error_count")
            last_ok = await r.get(f"scraper:{name}:last_success")
            last_err = await r.get(f"scraper:{name}:last_error")
            outcome = safe_outcome(*[await r.get(f"scraper:{name}:{k}") for k in (
                "last_outcome", "last_outcome_reason", "last_outcome_count",
                "last_outcome_time", "last_nonclean_time")])
        except Exception:
            # Redis unreachable: no telemetry, never a false ok.
            return {"status": "unknown"}
        err_count = parse_error_count(raw_count)
        state = classify(err_count, outcome["last_outcome"])
        if state == "circuit_open":
            return {"status": "error", "error": last_err or "circuit breaker open", "error_count": err_count, **outcome}
        if state == "warning" and err_count:
            return {"status": "degraded", "error": last_err, "error_count": err_count, **outcome}
        if state == "warning":
            return {"status": "degraded", "error_count": 0, **outcome}
        if state == "ok":
            return {"status": "ok", "last_success": last_ok, **outcome}
        return {"status": "unknown", **outcome}

    # MOD-01 Identity
    modules["MOD-01"] = {"name": "HLR Identity", "status": "ok"}

    # MOD-02 VAA
    modules["MOD-02"] = {"name": "VAA Compass", "status": "ok"}

    # MOD-03 Parliament Scraper
    parl = await scraper_status("parliament")
    modules["MOD-03"] = {"name": "Parliament Scraper", **parl}

    # MOD-04 CitizenVote
    modules["MOD-04"] = {"name": "Citizen Vote", "status": "ok"}

    # MOD-05 Divergence
    modules["MOD-05"] = {"name": "Divergence Score", "status": "ok"}

    # MOD-06 Analytics
    modules["MOD-06"] = {"name": "Analytics", "status": "ok"}

    # MOD-07 Notifications
    modules["MOD-07"] = {"name": "Notifications", "status": "ok"}

    # MOD-08 Arweave
    modules["MOD-08"] = {"name": "Arweave Archive", "status": "ok"}

    # MOD-09 gov.gr
    modules["MOD-09"] = {"name": "gov.gr OAuth", "status": "deferred"}

    # MOD-10 AI Scraper
    modules["MOD-10"] = {"name": "AI Scraper", "status": "ok"}

    # MOD-11 Public API
    modules["MOD-11"] = {"name": "Public API", "status": "ok"}

    # MOD-12 MP Comparison
    modules["MOD-12"] = {"name": "MP Comparison", "status": "ok"}

    # MOD-14 Relevance + Export
    modules["MOD-14"] = {"name": "Relevance + Export", "status": "ok"}

    # MOD-15 Admin
    modules["MOD-15"] = {"name": "Admin Panel", "status": "ok"}

    # MOD-16 Municipal
    modules["MOD-16"] = {"name": "Municipal Governance", "status": "ok"}

    # MOD-18 Stripe
    modules["MOD-18"] = {"name": "Community Donations", "status": "ok"}

    # MOD-19 Newsletter
    modules["MOD-19"] = {"name": "Newsletter", "status": "ok"}

    # MOD-20 Push
    modules["MOD-20"] = {"name": "Push Notifications", "status": "ok"}

    # MOD-21 Diavgeia
    diav = await scraper_status("diavgeia_municipal")
    modules["MOD-21"] = {"name": "Diavgeia Integration", **diav}

    # MOD-22 Ollama + DeepL
    try:
        from services.ollama_service import ollama_available, deepl_available
        ollama_ok = await ollama_available()
        deepl_ok = await deepl_available()
        if ollama_ok and deepl_ok:
            modules["MOD-22"] = {"name": "RAG Agent", "status": "ok", "ollama": True, "deepl": True}
        elif ollama_ok:
            modules["MOD-22"] = {"name": "RAG Agent", "status": "degraded", "ollama": True, "deepl": False, "error": "Translation unavailable"}
        else:
            modules["MOD-22"] = {"name": "RAG Agent", "status": "error", "ollama": False, "deepl": deepl_ok, "error": "Assistant offline"}
    except Exception:
        modules["MOD-22"] = {"name": "RAG Agent", "status": "error", "error": "Assistant unavailable"}

    # MOD-24 Forum Sync
    forum_st = await scraper_status("forum_sync")
    modules["MOD-24"] = {"name": "Discourse Forum Sync", **forum_st}

    # MOD-25 Politician Evaluation
    modules["MOD-25"] = {"name": "Politikoi — Liquid Evaluation", "status": "ok"}

    # MOD-23 Greek Topics Scraper
    greek_enabled = os.getenv("GREEK_SCRAPER_ENABLED", "false").lower() == "true"
    if greek_enabled:
        greek_st = await scraper_status("greek_topics")
        modules["MOD-23"] = {"name": "Greek Topics Scraper", **greek_st}
    else:
        modules["MOD-23"] = {"name": "Greek Topics Scraper", "status": "disabled"}

    # Overall
    active_statuses = [m["status"] for m in modules.values() if m["status"] not in ("disabled", "deferred")]
    if "error" in active_statuses:
        overall = "error"
    elif "degraded" in active_statuses:
        overall = "degraded"
    elif "unknown" in active_statuses:
        overall = "unknown"
    else:
        overall = "ok"

    return {"modules": modules, "overall": overall, "total": len(modules)}


@app.get("/api/v1/version")
@client_flow
async def legacy_app_version(request: Request):
    """Legacy endpoint — redirects to canonical /api/v1/app/version data."""
    from routers.app_version import LATEST_VERSION, LATEST_VERSION_CODE, MIN_REQUIRED_VERSION_CODE
    from routers.app_version import RELEASE_NOTES_EL, RELEASE_NOTES_EN, PLAYSTORE_URL, DIRECT_APK_URL
    return {
        "version": LATEST_VERSION,
        "versionCode": LATEST_VERSION_CODE,
        "minSupportedCode": MIN_REQUIRED_VERSION_CODE,
        "releaseNotes": {"el": RELEASE_NOTES_EL, "en": RELEASE_NOTES_EN},
        "downloadUrl": DIRECT_APK_URL,
        "playStoreUrl": PLAYSTORE_URL,
    }

@app.get("/api/v1/admin/sentry/status", dependencies=[Depends(enforce_route_limit)])
@public_heavy
async def sentry_status(request: Request = None):
    """Sentry Cloud Status fuer Dashboard."""
    return {
        "enabled": SENTRY_ENABLED,
        "dsn_configured": bool(_SENTRY_DSN),
        "environment": os.getenv("SENTRY_ENVIRONMENT", "unknown"),
        "traces_sample_rate": float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.1")),
        "provider": "sentry.io Cloud" if SENTRY_ENABLED else "lokaler Fallback",
    }


@app.get("/robots.txt", include_in_schema=False)
@limiter.exempt
async def robots_txt():
    """Block all crawlers from indexing the API subdomain."""
    return PlainTextResponse(
        "User-agent: *\nDisallow: /\n",
        media_type="text/plain",
    )


@app.get("/")
@limiter.exempt
async def root():
    return {"message": "Ekklesia.gr API — εκκλησία του δήμου"}
