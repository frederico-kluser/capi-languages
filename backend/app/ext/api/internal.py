"""``/internal/*`` — voice-engine to backend contract (T3.3, T4.2, T2.3)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.ext.api.deps import require_service_token

router = APIRouter(tags=["ext:internal"], dependencies=[Depends(require_service_token)])


@router.get("/health")
async def internal_health() -> dict[str, str]:
    """Liveness probe used by the voice-engine before it opens a session."""
    return {"status": "ok"}


# TODO(T3.3): GET /sessions/{id}/context, POST /sessions/{id}/turns, POST /sessions/{id}/end.
# TODO(T4.2): POST /utterances (WAV upload → MinIO → ep.utterances → utterance.recorded).
# TODO(T2.3): POST /usage (worker telemetry).
