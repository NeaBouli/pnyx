"""Regression: the actual Web/App-facing GET /api/v1/bills (MOD-03,
routers/parliament.py) must not let an implausible future Diavgeia
issueDate pin a row above genuinely fresh content — the same guard already
applied to the MOD-11 public mirror (/api/v1/public/bills).
"""
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import JSON, MetaData
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from database import Base, get_db
from models import BillStatus, ParliamentBill
from routers import parliament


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


async def _get_bills(db, **params):
    app = FastAPI()
    app.include_router(parliament.router)
    app.dependency_overrides[get_db] = lambda: db
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("198.51.100.9", 1234)),
        base_url="http://test",
    ) as client:
        response = await client.get("/api/v1/bills", params=params)
    assert response.status_code == 200, response.text
    return response.json()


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

    data = await _get_bills(db)

    assert [row["id"] for row in data] == ["PARL-FRESH", "DIAV-FUTURE"]
    # The raw, official submitted_date must stay untouched.
    diav_row = next(row for row in data if row["id"] == "DIAV-FUTURE")
    assert datetime.fromisoformat(diav_row["submitted_date"]) == future_diavgeia.submitted_date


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

    data = await _get_bills(db)

    assert [row["id"] for row in data] == ["PARL-UPCOMING", "DIAV-OLD"]
