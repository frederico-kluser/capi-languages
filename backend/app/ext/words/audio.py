"""HVPT audio of a word (ROADMAP §4.5, §7 T4.6, §3.6 ``tts_hvpt``).

ROADMAP §4.5 asks for every word in the bank to be heard in **at least four
voices and accents**, and the voice must be **drawn again on every appearance**
— that variation is the point of high-variability phonetic training (K1 §1).
This module owns that column, ``ep.words.audio_json`` (§3.5,
``[{voice, accent, speed, url}]``):

* :func:`generate_word_audio` — consumes ``word.enriched`` (the event the T3.6
  enrichment publishes) and renders the clips through the T3.4 service
  (``app.ext.tts.generate_hvpt_audio``, profile ``tts_hvpt``); the min-voice
  count comes from ``flags.yaml['word_game']['hvpt_min_voices']`` (§3.6), never
  from code;
* :func:`ensure_word_audio` — the path the game uses: it asks the T3.4 service
  for the clips again, which is a **cache hit** (content-addressed key
  ``words/{word}/{voice}/{speed}``) and only re-signs the URLs, so no paid
  provider is called twice for the same word (T3.4 acceptance criterion);
* :func:`voice_for_appearance` — the seeded draw of one voice per appearance
  (:func:`app.ext.words.selection.stable_seed`), and :func:`slow_choice` — the
  0.75x clip behind the "listen slower" button (``slow_replay_speed``);
* :func:`handle_word_enriched` — the worker of the ``words_audio`` group.

The learner only ever receives signed URLs; keys and provider credentials stay on
the server (ROADMAP §3.1, rule 6).
"""

from __future__ import annotations

import logging
import random
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.db.models import Word, WordDistractor
from app.ext.db.session import session_scope
from app.ext.events import Envelope
from app.ext.tts import get_service
from app.ext.tts.providers import TTSError
from app.ext.tts.service import TTSService
from app.ext.words import bank
from app.ext.words.selection import WordGameConfig, load_config, stable_seed

logger = logging.getLogger("app.ext.words.audio")

#: Provider profile of ``config/providers.yaml`` used for word audio (§3.6).
AUDIO_PROFILE: Final = "tts_hvpt"

#: Speed of the normal clip; the slow replay comes from ``slow_replay_speed``.
NATIVE_SPEED: Final = 1.0

#: Event of ``packages/contracts/events.yaml`` consumed by this worker (§3.7).
ENRICHED_EVENT: Final = "word.enriched"

#: Event announcing that a word is fully playable (pools *and* audio).
READY_EVENT: Final = "word.ready"


class WordAudioError(RuntimeError):
    """The audio of a word cannot be produced or is not usable."""


class WordAudioNotReady(WordAudioError):
    """The word has no stored clips yet and generation is not allowed here."""


@dataclass(frozen=True, slots=True)
class AudioChoice:
    """One clip of ``ep.words.audio_json``."""

    voice: str
    accent: str
    speed: float
    url: str
    key: str = ""
    format: str = "mp3"
    size: int = 0

    @property
    def native(self) -> bool:
        """True for the 1.0x clip (the one the game plays first)."""
        return abs(self.speed - NATIVE_SPEED) < 1e-6

    def as_dict(self) -> dict[str, Any]:
        """The JSON object stored in ``ep.words.audio_json`` (§3.5).

        ``key`` is the object key in the bucket: it is what lets the game re-sign
        a clip instead of synthesising it again (T3.4 cache contract).
        """
        return {
            "voice": self.voice,
            "accent": self.accent,
            "speed": self.speed,
            "url": self.url,
            "key": self.key,
            "format": self.format,
            "bytes": self.size,
        }

    def public(self) -> dict[str, Any]:
        """The shape the browser gets: signed URL and voice, never the object key."""
        return {
            "voice": self.voice,
            "accent": self.accent,
            "speed": self.speed,
            "url": self.url,
            "format": self.format,
        }


# --------------------------------------------------------------------------- #
# Reading the column
# --------------------------------------------------------------------------- #
def audio_choices(word: Word) -> tuple[AudioChoice, ...]:
    """The clips already stored in ``ep.words.audio_json`` (malformed rows dropped)."""
    stored = word.audio_json
    if not isinstance(stored, list):
        return ()
    choices: list[AudioChoice] = []
    for entry in stored:
        if not isinstance(entry, Mapping):
            continue
        url = entry.get("url")
        voice = entry.get("voice")
        if not isinstance(url, str) or not url or not isinstance(voice, str) or not voice:
            continue
        try:
            speed = float(entry.get("speed", NATIVE_SPEED))
        except (TypeError, ValueError):
            speed = NATIVE_SPEED
        choices.append(
            AudioChoice(
                voice=voice,
                accent=str(entry.get("accent") or ""),
                speed=speed,
                url=url,
                key=str(entry.get("key") or ""),
                format=str(entry.get("format") or "mp3"),
                size=int(entry.get("bytes") or 0),
            )
        )
    return tuple(choices)


def native_voices(choices: Sequence[AudioChoice]) -> tuple[AudioChoice, ...]:
    """One 1.0x clip per voice, first occurrence order (the HVPT set)."""
    seen: set[str] = set()
    result: list[AudioChoice] = []
    for choice in choices:
        if not choice.native or choice.voice in seen:
            continue
        seen.add(choice.voice)
        result.append(choice)
    return tuple(result)


def voice_for_appearance(
    choices: Sequence[AudioChoice], *, seed: object = 0, word_id: uuid.UUID | str = ""
) -> AudioChoice:
    """Draw the voice of one appearance — the HVPT variation of §4.5.

    Deterministic for a given ``(seed, word_id)`` so the same round always plays
    the same voice: the client can retry the request and the recorded
    ``ep.word_game_answers.voice`` stays true.
    """
    voices = native_voices(choices)
    if not voices:
        raise WordAudioNotReady("the word has no 1.0x clip: generate its audio first")
    if len(voices) == 1:
        return voices[0]
    generator = random.Random(stable_seed(seed, word_id, "voice"))  # noqa: S311
    return generator.choice(voices)  # noqa: S311 - reproducible game randomness


def slow_choice(
    choices: Sequence[AudioChoice], *, speed: float | None = None
) -> AudioChoice | None:
    """The 0.75x clip of the appearance (``word_game.slow_replay_speed``)."""
    wanted = speed if speed is not None else load_config().slow_replay_speed
    candidates = [choice for choice in choices if not choice.native]
    if not candidates:
        return None
    return min(candidates, key=lambda choice: (abs(choice.speed - wanted), choice.voice))


# --------------------------------------------------------------------------- #
# Generation (T3.4 service)
# --------------------------------------------------------------------------- #
def _service(service: TTSService | None) -> TTSService:
    return service if service is not None else get_service()


async def generate_word_audio(
    session: AsyncSession,
    word: Word,
    *,
    service: TTSService | None = None,
    speeds: Sequence[float] | None = None,
    config: WordGameConfig | None = None,
    store: bool = True,
) -> tuple[AudioChoice, ...]:
    """Render (or re-sign) every clip of one word and store ``words.audio_json``.

    ``speeds`` defaults to the normal speed plus ``word_game.slow_replay_speed``,
    which is what the "listen slower" button of §4.5 needs.  Raises
    :class:`WordAudioError` when the provider cannot deliver
    ``word_game.hvpt_min_voices`` different voices.
    """
    active = config or load_config()
    requested = list(speeds) if speeds is not None else [NATIVE_SPEED, active.slow_replay_speed]
    ordered = tuple(dict.fromkeys(float(speed) for speed in requested))
    try:
        entries = await _service(service).generate_hvpt_audio(
            word.term, word_id=str(word.id), speeds=ordered
        )
    except TTSError as error:
        raise WordAudioError(f"could not render the audio of word {word.id}: {error}") from error
    choices = tuple(_choice(entry) for entry in entries)
    voices = native_voices(choices)
    if len(voices) < active.hvpt_min_voices:
        raise WordAudioError(
            f"word {word.id} got {len(voices)} voices from profile {AUDIO_PROFILE!r}; "
            f"word_game.hvpt_min_voices requires {active.hvpt_min_voices}"
        )
    if store:
        word.audio_json = [choice.as_dict() for choice in choices]
        await session.flush()
    return choices


async def ensure_word_audio(
    session: AsyncSession,
    word: Word,
    *,
    service: TTSService | None = None,
    config: WordGameConfig | None = None,
    allow_generation: bool = True,
    force: bool = False,
) -> tuple[AudioChoice, ...]:
    """The clips of one word, re-signed through the T3.4 cache when possible.

    Signed URLs expire (``EP_SIGNED_URL_TTL_S``), so the game cannot simply replay
    what is stored in the column: asking the T3.4 service again walks the
    content-addressed cache and only mints new URLs — a cache hit never calls a
    paid provider.  When the service is unavailable the stored clips are used (a
    stale signature is better than a silent round); ``force=True`` turns that
    fallback off.
    """
    active = config or load_config()
    stored = audio_choices(word)
    enough = len(native_voices(stored)) >= active.hvpt_min_voices
    if not allow_generation:
        if enough:
            return stored
        raise WordAudioNotReady(
            f"word {word.id} has no audio yet; word.enriched/words_audio generates it"
        )
    try:
        return await generate_word_audio(session, word, service=service, config=active)
    except WordAudioError as error:
        logger.warning("could not re-sign the audio of word %s: %s", word.id, error)
        if enough and not force:
            return stored
        raise WordAudioError(f"audio unavailable for word {word.id}: {error}") from error


def _choice(entry: Mapping[str, Any]) -> AudioChoice:
    """Map one ``AudioEntry`` of the T3.4 service onto :class:`AudioChoice`."""
    try:
        return AudioChoice(
            voice=str(entry["voice"]),
            accent=str(entry.get("accent") or ""),
            speed=float(entry.get("speed", NATIVE_SPEED)),
            url=str(entry["url"]),
            key=str(entry.get("key") or ""),
            format=str(entry.get("format") or "mp3"),
            size=int(entry.get("bytes") or 0),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise WordAudioError(f"the TTS service returned an unusable clip: {entry!r}") from error


# --------------------------------------------------------------------------- #
# Word readiness and the worker
# --------------------------------------------------------------------------- #
async def pools_ready(
    session: AsyncSession, word_id: uuid.UUID, *, config: WordGameConfig | None = None
) -> bool:
    """True when both steps have at least ``options_per_step - 1`` validated options."""
    active = config or load_config()
    for step in ("listen", "translate"):
        total = (
            await session.execute(
                select(func.count())
                .select_from(WordDistractor)
                .where(
                    WordDistractor.word_id == word_id,
                    WordDistractor.step == step,
                    WordDistractor.validated.is_(True),
                )
            )
        ).scalar_one()
        if int(total) < active.distractors_per_set:
            return False
    return True


async def publish_word_ready(word: Word) -> bool:
    """``word.ready`` — the word can be played (pools and audio exist)."""
    try:
        await bank.publish_word_ready(word)
    except Exception:  # noqa: BLE001 - a bus outage must not lose the audio
        logger.warning("could not publish %s for word %s", READY_EVENT, word.id, exc_info=True)
        return False
    return True


async def handle_word_enriched(envelope: Envelope) -> None:
    """Worker handler for ``word.enriched`` (group ``words_audio``, §3.7)."""
    word_id = envelope.payload.get("word_id")
    if not word_id:
        logger.error("word.enriched without word_id: %s", envelope.payload)
        return
    try:
        async with session_scope() as session:
            word = await bank.require_word(session, word_id)
            await generate_word_audio(session, word)
            if await pools_ready(session, word.id):
                await publish_word_ready(word)
    except (bank.WordNotFoundError, WordAudioError) as error:
        logger.error("word.enriched for %s could not be voiced: %s", word_id, error)


__all__ = [
    "AUDIO_PROFILE",
    "ENRICHED_EVENT",
    "NATIVE_SPEED",
    "READY_EVENT",
    "AudioChoice",
    "WordAudioError",
    "WordAudioNotReady",
    "audio_choices",
    "ensure_word_audio",
    "generate_word_audio",
    "handle_word_enriched",
    "native_voices",
    "pools_ready",
    "publish_word_ready",
    "slow_choice",
    "voice_for_appearance",
]
