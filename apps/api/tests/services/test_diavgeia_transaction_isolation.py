"""Exercise the real importer with real local transactions and synthetic data.

SQLite covers SAVEPOINT/commit semantics, not PostgreSQL enum/migration parity.
Only the PostgreSQL ANY predicate is adapted for this one-type fixture.
"""
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import (CheckConstraint, Column, DateTime, Integer, JSON,
                        MetaData, String, Table, event, select, text)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import registry
from sqlalchemy.sql.elements import TextClause

from services import diavgeia_scraper as scraper


@pytest.fixture
async def local_db(monkeypatch, tmp_path):
    metadata = MetaData()
    bills = Table("parliament_bills", metadata,
        Column("id", String(50), primary_key=True),
        Column("diavgeia_ada", String(32), unique=True),
        *(Column(name, String) for name in (
            "title_el", "pill_el", "summary_short_el", "status", "governance_level",
            "parliament_url", "source", "org_label")),
        Column("submitted_date", DateTime), Column("dimos_id", Integer),
        Column("periferia_id", Integer), Column("categories", JSON),
        CheckConstraint("title_el != 'Synthetic rejected row'"),
    )
    decisions = Table("diavgeia_decisions", metadata,
        Column("ada", String(32), primary_key=True),
        *(Column(name, String) for name in (
            "subject", "decision_type_uid", "decision_type_label", "organization_label",
            "document_url", "governance_level", "organization_uid")),
        Column("dimos_id", Integer), Column("periferia_id", Integer),
        Column("publish_timestamp", DateTime), Column("submission_timestamp", DateTime),
        Column("fetched_at", DateTime, default=datetime.now), Column("raw_payload", JSON),
        CheckConstraint("subject != 'Synthetic rejected upsert'"),
    )
    mapper = registry()
    class Bill:
        pass
    class Decision:
        pass
    mapper.map_imperatively(Bill, bills)
    mapper.map_imperatively(Decision, decisions)

    class Session(AsyncSession):
        async def execute(self, statement, params=None, **kwargs):
            if isinstance(statement, TextClause) and "= ANY(:types)" in statement.text:
                assert params["types"] == ["Α.2"]
                statement = text(statement.text.replace("= ANY(:types)", "= :test_type")).columns(
                    publish_timestamp=DateTime())
                params = {"test_type": "Α.2"}
            return await super().execute(statement, params, **kwargs)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'synthetic.db'}")
    # Ensure nested transactions do not become independent SQLite commits.
    @event.listens_for(engine.sync_engine, "connect")
    def connect(dbapi_connection, _):
        dbapi_connection.isolation_level = None
    @event.listens_for(engine.sync_engine, "begin")
    def begin(connection):
        connection.exec_driver_sql("BEGIN")
    async with engine.begin() as connection:
        await connection.run_sync(metadata.create_all)
    sessions = async_sessionmaker(engine, class_=Session, expire_on_commit=False)
    monkeypatch.setattr(scraper, "ParliamentBill", Bill)
    monkeypatch.setattr(scraper, "DiavgeiaDecision", Decision)
    monkeypatch.setattr(scraper, "_sync_existing_decision_bill_scopes", AsyncMock(return_value=0))
    monkeypatch.setattr(scraper, "_resolve_org", AsyncMock(return_value=(None, None, "OTHER")))
    monkeypatch.setattr(scraper, "resolve_org_label", AsyncMock(return_value=None))
    # Keep the transaction real; only the external cache invalidation is offline.
    async def commit_session(session):
        await session.commit()
    commit = AsyncMock(side_effect=commit_session)
    monkeypatch.setattr(scraper, "commit_and_invalidate_representation", commit)
    try:
        yield sessions, Bill, Decision, commit
    finally:
        await engine.dispose()
        mapper.dispose()


async def test_conversion_keeps_good_rows_across_real_constraint_failure_and_rerun(local_db):
    sessions, Bill, Decision, commit = local_db
    prefix = "ABCDEFGHIJKL"
    long_ada = "Α" * 30 + "-1"  # Maximum supported 32-character ADA, UTF-8 input.
    legacy_ada = prefix + "-OLD"
    candidates = [prefix, "REJECTED-ADA", prefix + "-B", long_ada, legacy_ada]
    async with sessions() as session:
        session.add(Bill(id="DIAV-" + prefix, diavgeia_ada=legacy_ada, title_el="Existing synthetic decision"))
        for i, ada in enumerate(candidates):
            session.add(Decision(ada=ada, decision_type_uid="Α.2", governance_level="OTHER",
                subject="Synthetic rejected row" if i == 1 else "Synthetic official decision",
                document_url="https://example.test/decision", organization_uid="1",
                publish_timestamp=datetime(2026, 1, 10 - i)))
        await session.commit()
        result = await scraper.convert_decisions_to_bills(session)
    assert result == {"created": 3, "skipped": 0, "rejected": 1,
                      "scope_synced": 0, "total_checked": 4}
    commit.assert_awaited_once()
    # A new session proves durable rows, rather than a fake's success counters.
    async with sessions() as verifier:
        rows = (await verifier.execute(select(Bill))).scalars().all()
        by_ada = {bill.diavgeia_ada: bill.id for bill in rows}
        assert set(by_ada) == {prefix, prefix + "-B", long_ada, legacy_ada}
        assert by_ada[legacy_ada] == "DIAV-" + prefix
        assert all(len(by_ada[ada]) == 45 for ada in (prefix, prefix + "-B", long_ada))
        assert len(set(by_ada.values())) == 4
        rerun = await scraper.convert_decisions_to_bills(verifier)
        assert rerun["created"] == 0 and rerun["rejected"] == 1
        assert rerun["total_checked"] == 1  # Already-converted ADAs retain their ids.


async def test_raw_upsert_keeps_good_rows_and_reports_rejection_separately(local_db, monkeypatch, caplog):
    sessions, _, Decision, _ = local_db
    class Client:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_):
            return False
        async def iter_decisions(self, **_):
            yield {"subject": "No ADA"}  # Benign input skip, not a DB failure.
            for ada in ("SYNTHETIC-A", "REJECTED-ADA", "SYNTHETIC-B"):
                yield {"ada": ada, "issueDate": "2026-01-01T00:00:00Z",
                       "subject": "Synthetic rejected upsert" if ada == "REJECTED-ADA" else "Synthetic decision"}
    monkeypatch.setattr(scraper, "DiavgeiaClient", Client)
    async with sessions() as session:
        result = await scraper.scrape_decisions(session, decision_type_uids=["Α.2"],
            published_after=datetime(2026, 1, 1))
    assert result.fetched == 4 and result.inserted == 2
    assert result.skipped == 1 and result.failed == 1
    assert result.errors == ["Decision without ADA — skipped", "Upsert failed: IntegrityError"]
    async with sessions() as verifier:
        adas = (await verifier.execute(select(Decision.ada))).scalars().all()
        assert set(adas) == {"SYNTHETIC-A", "SYNTHETIC-B"}
    assert "Synthetic rejected upsert" not in caplog.text
