"""Regression: the per-type incremental Diavgeia cursor must never be pushed
past the real horizon by an implausible future issueDate, and the bounded
overlap window must retry recent/late publications idempotently.

SQLite covers cursor arithmetic and upsert dedup; not PostgreSQL parity.
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import Column, DateTime, Integer, JSON, MetaData, String, Table, event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import registry
from sqlalchemy.sql.elements import TextClause

from services import diavgeia_scraper as scraper


@pytest.fixture
async def decisions_db(monkeypatch, tmp_path):
    metadata = MetaData()
    decisions = Table(
        "diavgeia_decisions", metadata,
        Column("ada", String(32), primary_key=True),
        *(Column(name, String) for name in (
            "subject", "decision_type_uid", "decision_type_label",
            "organization_uid", "organization_label", "document_url", "governance_level",
        )),
        Column("submission_timestamp", DateTime), Column("publish_timestamp", DateTime),
        Column("raw_payload", JSON), Column("fetched_at", DateTime, default=datetime.now),
        Column("dimos_id", Integer), Column("periferia_id", Integer),
    )
    mapper = registry()

    class Decision:
        pass

    mapper.map_imperatively(Decision, decisions)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cursor.db'}")
    # Ensure nested transactions do not become independent SQLite commits.
    @event.listens_for(engine.sync_engine, "connect")
    def connect(dbapi_connection, _):
        dbapi_connection.isolation_level = None
    @event.listens_for(engine.sync_engine, "begin")
    def begin(connection):
        connection.exec_driver_sql("BEGIN")
    async with engine.begin() as connection:
        await connection.run_sync(metadata.create_all)
    class CursorSession(AsyncSession):
        async def execute(self, statement, *args, **kwargs):
            # The historical raw MAX query had no SQLAlchemy result type.
            # Give SQLite the same aware-datetime scalar asyncpg returns so
            # baseline regressions exercise the bad cursor, not a SQLite
            # string-codec artifact. Current typed ORM queries are untouched.
            if isinstance(statement, TextClause) and statement.text.strip() == (
                "SELECT MAX(publish_timestamp) FROM diavgeia_decisions"
            ):
                result = await super().execute(
                    statement.columns(max_publish=DateTime()), *args, **kwargs,
                )
                value = result.scalar_one_or_none()

                class LegacyMaxResult:
                    def scalar_one_or_none(self):
                        return value.replace(tzinfo=timezone.utc) if value is not None else None

                return LegacyMaxResult()
            return await super().execute(statement, *args, **kwargs)

    sessions = async_sessionmaker(engine, class_=CursorSession, expire_on_commit=False)
    monkeypatch.setattr(scraper, "DiavgeiaDecision", Decision)
    try:
        yield sessions, Decision
    finally:
        await engine.dispose()
        mapper.dispose()


async def _seed(sessions, Decision, rows):
    async with sessions() as session:
        for ada, type_uid, publish_timestamp in rows:
            session.add(Decision(ada=ada, decision_type_uid=type_uid, publish_timestamp=publish_timestamp))
        await session.commit()


async def test_future_only_row_falls_back_to_initial_lookback_not_now(decisions_db):
    """The exact poisoning scenario: a single implausible future issueDate
    must not become the cursor, and must not be replaced by "now" either —
    that would still silently skip whatever real gap sits behind it. The
    only safe fallback when every stored row is future-only is the same
    bounded initial lookback used for a genuinely empty table."""
    sessions, Decision = decisions_db
    future = datetime.now(timezone.utc) + timedelta(days=25)
    await _seed(sessions, Decision, [("FUTURE-1", "Α.2", future.replace(tzinfo=None))])

    async with sessions() as session:
        cursor = await scraper._resolve_type_cursor(session, "Α.2", scraper.CURSOR_OVERLAP)

    now = datetime.now(timezone.utc)
    expected = now - scraper.CURSOR_INITIAL_LOOKBACK
    assert cursor < future
    assert abs((cursor - expected).total_seconds()) < 5


async def test_mixed_past_and_future_rows_keep_the_valid_checkpoint(decisions_db):
    """A genuine past checkpoint next to a poisoned future row must survive
    unchanged (minus the overlap) — it must not be discarded in favour of
    "now", which would silently reopen the gap since the valid checkpoint."""
    sessions, Decision = decisions_db
    now = datetime.now(timezone.utc)
    past = now - timedelta(days=2)
    future = now + timedelta(days=25)
    await _seed(sessions, Decision, [
        ("PAST-1", "Α.2", past.replace(tzinfo=None)),
        ("FUTURE-1", "Α.2", future.replace(tzinfo=None)),
    ])

    async with sessions() as session:
        cursor = await scraper._resolve_type_cursor(session, "Α.2", scraper.CURSOR_OVERLAP)

    expected = past - scraper.CURSOR_OVERLAP
    assert cursor < future
    assert abs((cursor - expected).total_seconds()) < 5


async def test_negative_overlap_is_rejected(decisions_db):
    sessions, _ = decisions_db
    async with sessions() as session:
        with pytest.raises(ValueError):
            await scraper._resolve_type_cursor(session, "Α.2", timedelta(hours=-1))


async def test_per_type_isolation_a_poisoned_type_does_not_stall_another(decisions_db):
    """A single global MAX(publish_timestamp) across all types would let one
    poisoned type stall every other type's cursor too (NEA-199 defect)."""
    sessions, Decision = decisions_db
    now = datetime.now(timezone.utc)
    future = now + timedelta(days=25)
    recent_past = now - timedelta(hours=5)
    await _seed(sessions, Decision, [
        ("POISON", "Α.2", future.replace(tzinfo=None)),
        ("HEALTHY", "2.4.1", recent_past.replace(tzinfo=None)),
    ])

    async with sessions() as session:
        cursor_poisoned = await scraper._resolve_type_cursor(session, "Α.2", scraper.CURSOR_OVERLAP)
        cursor_healthy = await scraper._resolve_type_cursor(session, "2.4.1", scraper.CURSOR_OVERLAP)

    assert cursor_poisoned < future
    expected_healthy = recent_past.replace(tzinfo=None, microsecond=0) - scraper.CURSOR_OVERLAP
    assert abs((cursor_healthy.replace(tzinfo=None) - expected_healthy).total_seconds()) < 2


async def test_empty_table_falls_back_to_initial_lookback(decisions_db):
    sessions, _ = decisions_db
    async with sessions() as session:
        cursor = await scraper._resolve_type_cursor(session, "Α.2", scraper.CURSOR_OVERLAP)
    now = datetime.now(timezone.utc)
    expected = now - scraper.CURSOR_INITIAL_LOOKBACK
    assert abs((cursor - expected).total_seconds()) < 5


class _CapturingClient:
    """A real scrape_decisions() entrypoint fixture — this is the same
    class the production scheduler/admin router call, not a stand-in for
    `_resolve_type_cursor` alone."""

    captured: dict = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def iter_decisions(self, decision_type_uid, published_after, **_):
        self.captured[decision_type_uid] = published_after
        return
        yield  # pragma: no cover - makes this an async generator


async def test_scrape_decisions_entrypoint_uses_bounded_per_type_cursor_not_the_poisoned_max(
    decisions_db, monkeypatch,
):
    """End-to-end through the real public entrypoint used by
    scheduled_diavgeia_scrape/admin_scrape_diavgeia: scrape_decisions() must
    hand each type its own bounded cursor, never the raw (possibly future)
    MAX(publish_timestamp). On the pre-fix baseline this entrypoint computes
    one global, unbounded MAX up front and passes the future value straight
    through to the client."""
    sessions, Decision = decisions_db
    now = datetime.now(timezone.utc)
    future = now + timedelta(days=25)
    await _seed(sessions, Decision, [("POISON", "Α.2", future.replace(tzinfo=None))])

    _CapturingClient.captured = {}
    monkeypatch.setattr(scraper, "DiavgeiaClient", _CapturingClient)

    async with sessions() as session:
        result = await scraper.scrape_decisions(
            session, decision_type_uids=["Α.2"], dry_run=True,
        )

    expected = now - scraper.CURSOR_INITIAL_LOOKBACK
    assert result.fetched == 0
    assert _CapturingClient.captured["Α.2"] < future
    assert abs((_CapturingClient.captured["Α.2"] - expected).total_seconds()) < 5


async def test_scrape_decisions_entrypoint_isolates_a_poisoned_type_from_a_healthy_one(
    decisions_db, monkeypatch,
):
    """Through the real entrypoint, with two types scraped in one call: a
    future-only poisoned type must not drag down (to "now") nor otherwise
    affect the independently-resolved cursor of a healthy type that has its
    own genuine checkpoint."""
    sessions, Decision = decisions_db
    now = datetime.now(timezone.utc)
    future = now + timedelta(days=25)
    recent_past = now - timedelta(hours=5)
    await _seed(sessions, Decision, [
        ("POISON", "Α.2", future.replace(tzinfo=None)),
        ("HEALTHY", "2.4.1", recent_past.replace(tzinfo=None)),
    ])

    _CapturingClient.captured = {}
    monkeypatch.setattr(scraper, "DiavgeiaClient", _CapturingClient)

    async with sessions() as session:
        await scraper.scrape_decisions(
            session, decision_type_uids=["Α.2", "2.4.1"], dry_run=True,
        )

    expected_poisoned = now - scraper.CURSOR_INITIAL_LOOKBACK
    expected_healthy = recent_past - scraper.CURSOR_OVERLAP
    assert abs((_CapturingClient.captured["Α.2"] - expected_poisoned).total_seconds()) < 5
    assert abs((_CapturingClient.captured["2.4.1"] - expected_healthy).total_seconds()) < 5


async def test_scrape_decisions_rejects_an_accidental_future_explicit_cursor(decisions_db):
    """An explicit but future `published_after` would otherwise silently
    request zero rows from Diavgeia and look like a clean, empty run
    instead of surfacing the caller's mistake."""
    sessions, _ = decisions_db
    future = datetime.now(timezone.utc) + timedelta(days=5)
    async with sessions() as session:
        with pytest.raises(ValueError):
            await scraper.scrape_decisions(session, decision_type_uids=["Α.2"], published_after=future)


async def test_scrape_decisions_rejects_negative_cursor_overlap(decisions_db):
    sessions, _ = decisions_db
    async with sessions() as session:
        with pytest.raises(ValueError):
            await scraper.scrape_decisions(
                session, decision_type_uids=["Α.2"], cursor_overlap=timedelta(hours=-1),
            )


async def test_explicit_offset_cursor_is_sent_as_utc(decisions_db, monkeypatch):
    sessions, _ = decisions_db
    explicit = datetime(2026, 1, 2, 0, 30, tzinfo=timezone(timedelta(hours=2)))
    _CapturingClient.captured = {}
    monkeypatch.setattr(scraper, "DiavgeiaClient", _CapturingClient)
    async with sessions() as session:
        await scraper.scrape_decisions(
            session, decision_type_uids=["Α.2"], published_after=explicit, dry_run=True,
        )
    captured = _CapturingClient.captured["Α.2"]
    assert captured == explicit.astimezone(timezone.utc)
    assert captured.tzinfo == timezone.utc
    assert captured.strftime("%Y-%m-%d") == "2026-01-01"


async def test_overlap_window_retry_is_idempotent_across_two_runs(decisions_db, monkeypatch):
    """A late/backdated decision inside the overlap window must be safely
    re-fetchable: re-running the scrape must not create duplicates or grow
    failure counts, since the upsert dedups by ADA."""
    sessions, Decision = decisions_db
    now = datetime.now(timezone.utc)
    await _seed(sessions, Decision, [("OLD", "Α.2", (now - timedelta(days=10)).replace(tzinfo=None))])

    late_decision = {
        "ada": "LATE-ARRIVAL", "organizationId": "1",
        "issueDate": (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "subject": "Late-published synthetic decision",
    }

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def iter_decisions(self, **_):
            yield late_decision

    monkeypatch.setattr(scraper, "DiavgeiaClient", Client)
    monkeypatch.setattr(scraper, "_resolve_org", _async_const((None, None, "OTHER")))
    monkeypatch.setattr(scraper, "resolve_org_label", _async_const(None))

    async with sessions() as session:
        first = await scraper.scrape_decisions(session, decision_type_uids=["Α.2"])
    async with sessions() as session:
        second = await scraper.scrape_decisions(session, decision_type_uids=["Α.2"])

    assert first.fetched == 1 and first.failed == 0 and first.inserted == 1
    # Re-fetched inside the overlap window: the upsert dedups by ADA, so a
    # second idempotent run touches the same row rather than duplicating it
    # (SQLite's rowcount cannot distinguish the insert/update branch here —
    # the durable row count is the behavior that actually matters).
    assert second.fetched == 1 and second.failed == 0
    async with sessions() as verifier:
        adas = (await verifier.execute(select(Decision.ada))).scalars().all()
        assert sorted(adas) == ["LATE-ARRIVAL", "OLD"]


def _async_const(value):
    async def _inner(*_args, **_kwargs):
        return value
    return _inner


@pytest.mark.parametrize("count,expected_cap", [(99, []), (100, ["Α.2"])])
async def test_scrape_reports_full_page_budget_as_unknown_completeness(
    decisions_db, monkeypatch, count, expected_cap,
):
    sessions, _ = decisions_db
    now = datetime.now(timezone.utc)

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def iter_decisions(self, **_):
            for i in range(count):
                yield {
                    "ada": f"CAP-{i}", "organizationId": "1",
                    "issueDate": (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "subject": "Synthetic capped decision",
                }

    monkeypatch.setattr(scraper, "DiavgeiaClient", Client)
    monkeypatch.setattr(scraper, "_resolve_org", _async_const((None, None, "OTHER")))
    monkeypatch.setattr(scraper, "resolve_org_label", _async_const(None))
    async with sessions() as session:
        result = await scraper.scrape_decisions(
            session, decision_type_uids=["Α.2"], max_pages=1, dry_run=True,
        )
    assert result.fetched == count
    assert result.failed == 0 and result.errors == []
    assert result.capped_types == expected_cap


async def test_scrape_rejects_empty_page_budget(decisions_db):
    sessions, _ = decisions_db
    async with sessions() as session:
        with pytest.raises(ValueError):
            await scraper.scrape_decisions(session, max_pages=0)
