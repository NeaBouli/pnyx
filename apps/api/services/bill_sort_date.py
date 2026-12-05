"""Shared Diavgeia-safe sort-date fallback for public bill listings.

A Diavgeia issueDate can be entered in the future by the source agency (a
metadata error, not a real schedule) and must never let that implausible
date pin the row above genuinely fresh content. Both public bill listing
endpoints (MOD-03 `/api/v1/bills` and MOD-11 `/api/v1/public/bills`) share
this one fallback so the fix cannot drift between them.
"""
from datetime import datetime

from sqlalchemy import case
from sqlalchemy.sql.elements import ColumnElement

from models import ParliamentBill


def diavgeia_safe_sort_date(effective_date: ColumnElement, *, now: datetime) -> ColumnElement:
    """Cap an implausible future Diavgeia issueDate for sorting only.

    Falls back to created_at (when ekklesia actually observed/imported the
    decision) for DIAVGEIA rows whose effective date lies in the future.
    Parliament's own upcoming parliament_vote_date is a legitimate schedule
    and is never touched. The raw submitted_date is never rewritten — only
    this derived sort key is affected.
    """
    return case(
        (
            (ParliamentBill.source == "DIAVGEIA") & (effective_date > now),
            ParliamentBill.created_at,
        ),
        else_=effective_date,
    )
