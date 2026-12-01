"""``GET /api/ext/usage`` — cost, cap and latency report (ROADMAP T2.3, §3.7).

The route is intentionally thin: the aggregation lives in
:func:`app.ext.telemetry.report.build_usage_report` so it can be unit-tested
without HTTP and reused by ``scripts/usage_report.py``.  Access is per-user (the
report only adds up the usage rows of the caller's voice sessions); an
admin-style cross-user view is out of scope for T2.3.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.ext.api.deps import CurrentUser, current_user
from app.ext.db.session import session_scope
from app.ext.telemetry.report import DEFAULT_DAYS, UsageReport, build_usage_report

router = APIRouter(tags=["ext:usage"])


@router.get("/usage", response_model=UsageReport)
async def get_usage(
    days: int = Query(default=DEFAULT_DAYS, ge=1, le=366),
    user: CurrentUser = Depends(current_user),
) -> UsageReport:
    """Cost per day and per provider, share of the monthly cap and BRL per hour.

    Query parameters: ``days`` (window, default 30).  The response also carries
    the p50/p95 latency spans by voice mode and the month-to-date budget state.
    """
    async with session_scope() as session:
        return await build_usage_report(days=days, user_id=user.id, session=session)


__all__ = ["router"]
