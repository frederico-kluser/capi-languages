"""``/api/ext/privacy`` — the learner's own audio (ROADMAP §7 T9.2, §3.7).

Two routes, both authenticated with the upstream JWT through
:func:`app.ext.api.deps.current_user` (T3.3/issue #16: a missing or invalid bearer token
answers ``401``; the tests still drive the routes with ``dependency_overrides``):

* ``GET /api/ext/privacy/audio`` — the **policy** (retention window, kill switch,
  which families are preserved and why) and how much raw audio the store holds
  for this learner right now: the facts the settings screen shows before the
  button is pressed;
* ``DELETE /api/ext/privacy/audio`` — **"apagar meus áudios"**: erases every raw
  recording of the authenticated learner (dialogue turns, human-conversation
  turns, pronunciation attempts, review/studio/drill takes), regardless of age,
  and clears ``ep.utterances.audio_s3_uri`` / ``ep.word_game_answers.audio_s3_uri``
  so no stale URL is served.

The contract is deliberately explicit about what the button does **not** delete:
the paid/generated audio of the cards, the word bank, the daily episode, the
dossier documents and the consent manifests survive (ROADMAP §7 T9.2: "trechos
de cards e dossiês preservados").  The evidence survives too — verbatim, metrics,
CAPT JSON, FSRS history — because erasing the voice must not rewrite what was
measured.

Idempotency: a replayed call answers ``200`` with ``deleted_objects: 0`` and
``already_empty: true`` instead of a second destructive pass.  A store failure
answers ``503`` and never silently claims the audio is gone.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.ext.api.deps import CurrentUser, current_user
from app.ext.core.clock import utcnow
from app.ext.db.session import session_scope
from app.ext.privacy.errors import PrivacyConfigurationError, PrivacyStoreError
from app.ext.privacy.retention import (
    PRESERVED_FAMILIES,
    RAW_PREFIXES,
    RetentionPolicy,
    erase_user_audio,
    summarize_user_audio,
)
from app.ext.tts.cache import TTSStorageError
from app.ext.verbatim.storage import get_audio_store

router = APIRouter(tags=["privacy"])


class PreservedFamilyOut(BaseModel):
    """One family of object keys the button never deletes, with its reason."""

    prefix: str = Field(description="Prefixo das chaves preservadas no object store")
    reason: str = Field(description="Por que a família é preservada (texto da tela)")


class AudioPrivacyOut(BaseModel):
    """The audio privacy screen: policy + what is stored for this learner."""

    enabled: bool = Field(description="Retenção automática ligada (kill switch)")
    retention_days: int = Field(description="Janela de retenção dos áudios brutos, em dias")
    purge_after: date = Field(
        description="Gravações anteriores a esta data serão apagadas na próxima varredura"
    )
    raw_prefixes: list[str] = Field(description="Famílias de áudio bruto que a varredura apaga")
    preserved_families: list[PreservedFamilyOut] = Field(
        description="Famílias preservadas e o motivo de cada uma"
    )
    stored_objects: int = Field(description="Objetos de áudio bruto deste usuário no store")
    stored_bytes: int = Field(description="Bytes de áudio bruto deste usuário no store")
    note_pt: str = Field(description="Resumo do contrato da tela")


class EraseAudioOut(BaseModel):
    """Answer of ``DELETE /api/ext/privacy/audio``."""

    user_id: int = Field(description="users.id do titular autenticado")
    purged_at: str = Field(description="Instante UTC da chamada (ISO-8601)")
    deleted_objects: int = Field(description="Objetos de áudio bruto apagados nesta chamada")
    nulled_audio_uris: int = Field(
        description="Linhas de ep.utterances/ep.word_game_answers com audio_s3_uri limpo"
    )
    already_empty: bool = Field(description="Nada restou para apagar (repetição idempotente)")
    retention_days: int = Field(description="Janela de retenção vigente na chamada")


@router.get("/privacy/audio", response_model=AudioPrivacyOut)
async def get_audio_privacy(
    user: Annotated[CurrentUser, Depends(current_user)],
) -> AudioPrivacyOut:
    """The retention policy and the raw audio stored for the authenticated learner."""
    try:
        policy = RetentionPolicy.load()
    except PrivacyConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"a política de retenção está inválida: {error}",
        ) from error
    store = get_audio_store().store
    try:
        async with session_scope() as session:
            summary = await summarize_user_audio(session, store, user.id)
    except (TTSStorageError, PrivacyStoreError) as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "o armazenamento de áudio não respondeu; tente novamente "
                f"({error})"
            ),
        ) from error
    return AudioPrivacyOut(
        enabled=policy.enabled,
        retention_days=policy.retention_days,
        purge_after=policy.cutoff(utcnow()).date(),
        raw_prefixes=list(RAW_PREFIXES),
        preserved_families=[
            PreservedFamilyOut(prefix=prefix, reason=reason)
            for prefix, reason in PRESERVED_FAMILIES
        ],
        stored_objects=summary.objects,
        stored_bytes=summary.bytes,
        note_pt=(
            "Áudios brutos (suas gravações) são apagados depois de "
            f"{policy.retention_days} dias; o áudio pago dos cards, do banco de "
            "palavras, do episódio e os dossiês são preservados. A transcrição e "
            "as métricas continuam: apagar o áudio não reescreve a evidência."
        ),
    )


@router.delete("/privacy/audio", response_model=EraseAudioOut)
async def erase_audio(
    user: Annotated[CurrentUser, Depends(current_user)],
) -> EraseAudioOut:
    """Erase every raw recording of the authenticated learner (idempotent)."""
    try:
        policy = RetentionPolicy.load()
    except PrivacyConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"a política de retenção está inválida: {error}",
        ) from error
    store = get_audio_store().store
    try:
        async with session_scope() as session:
            result = await erase_user_audio(session, store, user.id, policy=policy)
    except (TTSStorageError, PrivacyStoreError) as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "o armazenamento de áudio não respondeu; nada foi apagado ou a "
                f"operação pode ser repetida ({error})"
            ),
        ) from error
    return EraseAudioOut(
        user_id=result.user_id,
        purged_at=result.purged_at.isoformat(),
        deleted_objects=result.deleted_objects,
        nulled_audio_uris=result.nulled_audio_uris,
        already_empty=result.already_empty,
        retention_days=result.retention_days,
    )


__all__ = [
    "AudioPrivacyOut",
    "EraseAudioOut",
    "PreservedFamilyOut",
    "router",
]
