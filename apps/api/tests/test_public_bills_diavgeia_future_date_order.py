"""Regression: an implausible future Diavgeia issueDate must not pin a row
above genuinely fresh content in the public /api/v1/bills sort order.
"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import JSON, MetaData
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from database import Base
from models import BillStatus, ParliamentBill
from routers.public_api import public_bills


@pytest.fixture
async def bills_db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    metadata = MetaData()
    for table in Base.metadata.tables.values():
        table.to_metadata(metadata)
    for table in metadata.tables.values():
        for column in table.columns:
            if isinstance(column.type, JSONB):
                column.type = JSON()
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: metadata.create_all(sync, tables=[metadata.tables["parliament_bills"]])
        )
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            yield db
    finally:
        await engine.dispose()


async def test_future_diavgeia_issue_date_never_pins_above_fresh_parliament_bill(bills_db):
    db = bills_db
    now = datetime.utcnow()
    future_diavgeia = ParliamentBill(
        id="DIAV-FUTURE", title_el="Future-dated decision", source="DIAVGEIA",
        status=BillStatus.OPEN_END, submitted_date=now + timedelta(days=25),
        created_at=now - timedelta(days=4),
    )
    fresh_parliament = ParliamentBill(
        id="PARL-FRESH", title_el="Fresh bill", source="PARLIAMENT",
        status=BillStatus.ACTIVE, submitted_date=now - timedelta(days=1),
        created_at=now - timedelta(days=1),
    )
    db.add_all([future_diavgeia, fresh_parliament])
    await db.commit()

    result = await public_bills(limit=20, offset=0, _key=True, db=db)

    assert [row["id"] for row in result["data"]] == ["PARL-FRESH", "DIAV-FUTURE"]
    # The raw, official submitted_date must stay untouched — only the sort
    # position is affected by the implausible future date.
    diav_row = next(row for row in result["data"] if row["id"] == "DIAV-FUTURE")
    assert datetime.fromisoformat(diav_row["display_date"]) == future_diavgeia.submitted_date


async def test_future_parliament_vote_date_keeps_legitimate_schedule_on_top(bills_db):
    """Parliament's own upcoming vote_date is a real schedule, not an anomaly."""
    db = bills_db
    now = datetime.utcnow()
    upcoming_parliament = ParliamentBill(
        id="PARL-UPCOMING", title_el="Scheduled vote", source="PARLIAMENT",
        status=BillStatus.ACTIVE, parliament_vote_date=now + timedelta(days=10),
        created_at=now - timedelta(days=2),
    )
    older_diavgeia = ParliamentBill(
        id="DIAV-OLD", title_el="Older decision", source="DIAVGEIA",
        status=BillStatus.OPEN_END, submitted_date=now - timedelta(days=5),
        created_at=now - timedelta(days=5),
    )
    db.add_all([upcoming_parliament, older_diavgeia])
    await db.commit()

    result = await public_bills(limit=20, offset=0, _key=True, db=db)

    assert [row["id"] for row in result["data"]] == ["PARL-UPCOMING", "DIAV-OLD"]
