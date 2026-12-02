"""HTTP surface of the offline CAPT service (ROADMAP §3.2, T6.4).

The backend/voice-engine could call this process when the ``capt_local`` flag is
on: ``GET /health`` reports which weights the real-audio path still needs, and
``POST /assess`` answers canonical ``acoustic_evidence`` (``engine: "local"``).
Nothing here is wired into the backend in T6.4 — that seam is a deployment
decision documented in ``.work/roadmap/T6.4.md`` — but the contract is fixed and
tested offline with synthetic frames.

Launch::

    python -m capt_local.app          # or: capt-local
"""

from __future__ import annotations

import hmac
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Protocol

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile, status
from fastapi.responses import JSONResponse

from capt_local.assess import LocalCaptAssessor
from capt_local.config import MAX_EXPECTED_TEXT_CHARS, Settings, weights_summary
from capt_local.errors import (
    AssessmentError,
    AudioFormatError,
    CaptLocalError,
    G2PUnavailableError,
    ModelUnavailableError,
)
from capt_local.g2p import EspeakG2P
from capt_local.model import Wav2Vec2Engine

logger = logging.getLogger(__name__)

HTTP_422_UNPROCESSABLE: int = int(
    getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)
)


class Assessor(Protocol):
    """What ``POST /assess`` needs (the real assessor or a test fake)."""

    def assess(
        self,
        wav: bytes,
        *,
        expected_text: str,
        utterance_id: str | None = None,
        mode: str = "scripted",
    ) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class Readiness:
    """Whether the real-audio path can run, with the reason when it cannot."""

    ready: bool
    reason: str | None = None


class _LazyAssessor:
    """Build the real assessor on the first request (no weights at import time)."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._assessor: LocalCaptAssessor | None = None

    def _inner(self) -> LocalCaptAssessor:
        if self._assessor is None:
            engine = Wav2Vec2Engine(self._settings)
            g2p = EspeakG2P(language=self._settings.language)
            self._assessor = LocalCaptAssessor(
                engine=engine, g2p=g2p, settings=self._settings
            )
        return self._assessor

    def assess(
        self,
        wav: bytes,
        *,
        expected_text: str,
        utterance_id: str | None = None,
        mode: str = "scripted",
    ) -> dict[str, Any]:
        return self._inner().assess(
            wav, expected_text=expected_text, utterance_id=utterance_id, mode=mode
        )


def _readiness(assessor: Assessor | None) -> Readiness:
    """Ask the injected assessor (tests) or the optional dependencies (real run)."""
    if assessor is not None:
        return Readiness(True)
    model_ready, model_reason = Wav2Vec2Engine.available()
    if not model_ready:
        return Readiness(False, model_reason)
    g2p_ready, g2p_reason = EspeakG2P.available()
    if not g2p_ready:
        return Readiness(False, g2p_reason)
    return Readiness(True)


def create_app(
    assessor: Assessor | None = None,
    *,
    settings: Settings | None = None,
    readiness: Callable[[Assessor | None], Readiness] | None = None,
) -> FastAPI:
    """Build the app; ``assessor`` and ``readiness`` are injected by the tests."""
    resolved = settings or Settings.from_env()
    inst = assessor if assessor is not None else _LazyAssessor(resolved)
    readiness_fn = readiness or _readiness

    application = FastAPI(title="ep-capt-local", version="0.1.0")
    application.state.settings = resolved

    def require_token(
        x_service_token: Annotated[str, Header(alias="X-Service-Token")] = "",
    ) -> None:
        """Guard ``/assess`` when ``EP_CAPT_LOCAL_SERVICE_TOKEN`` is configured."""
        expected = resolved.service_token
        if not expected:
            return
        if not hmac.compare_digest(x_service_token, expected):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid service token"
            )

    @application.get("/health")
    def health() -> dict[str, Any]:
        """Liveness plus the weights/licences the real path still needs."""
        state = readiness_fn(assessor)
        return {
            "status": "ok",
            "service": "capt-local",
            "model": resolved.model_id,
            "sample_rate": resolved.sample_rate,
            "device": resolved.device,
            "ready": state.ready,
            "reason": state.reason,
            "weights": weights_summary(),
        }

    @application.post("/assess", dependencies=[Depends(require_token)])
    def assess(
        audio: Annotated[UploadFile | None, File()] = None,
        expected_text: Annotated[
            str | None, Form(max_length=MAX_EXPECTED_TEXT_CHARS)
        ] = None,
        mode: Annotated[str, Form()] = "scripted",
        language: Annotated[str, Form()] = "en-us",
        utterance_id: Annotated[str | None, Form(max_length=64)] = None,
    ) -> JSONResponse:
        """Assess one WAV against its expected text; canonical evidence out."""
        del language  # the G2P language is a service setting (Settings.language)
        if audio is None:
            raise HTTPException(
                status_code=HTTP_422_UNPROCESSABLE, detail="audio is required"
            )
        data = audio.file.read()
        if not data:
            raise HTTPException(
                status_code=HTTP_422_UNPROCESSABLE, detail="audio is empty"
            )
        if len(data) > resolved.max_audio_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=(
                    f"audio must be at most {resolved.max_audio_bytes} bytes, "
                    f"got {len(data)}"
                ),
            )
        text = (expected_text or "").strip()
        if not text:
            raise HTTPException(
                status_code=HTTP_422_UNPROCESSABLE,
                detail="expected_text is required: the CAPT needs a reference",
            )
        try:
            evidence = inst.assess(
                data, expected_text=text, utterance_id=utterance_id, mode=mode
            )
        except (ModelUnavailableError, G2PUnavailableError) as error:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"offline CAPT unavailable: {error}",
            ) from error
        except (AudioFormatError, AssessmentError) as error:
            raise HTTPException(
                status_code=HTTP_422_UNPROCESSABLE, detail=str(error)
            ) from error
        except CaptLocalError as error:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"offline CAPT failed: {error}",
            ) from error
        # The canonical document of §3.5 admits no extra keys (additionalProperties:
        # false); provenance travels in headers and in GET /health instead.
        return JSONResponse(
            evidence,
            headers={
                "X-Capt-Local-Engine": "capt-local",
                "X-Capt-Local-Model": resolved.model_id,
            },
        )

    return application


app = create_app()


def main() -> None:  # pragma: no cover - process entrypoint
    """Run the standalone service (``capt-local`` / ``python -m capt_local.app``)."""
    import uvicorn

    settings = Settings.from_env()
    uvicorn.run(app, host=settings.host, port=settings.port)


__all__: Sequence[str] = ["Assessor", "Readiness", "app", "create_app", "main"]
