"""The audio fork: one WAV per learner turn, off the dialogue path (ROADMAP T4.2).

Track 2 (literal transcript + CAPT) needs the learner's *raw* audio, and the
dialogue must not wait for it.  This module is the ``ParallelPipeline``-shaped
branch of §3.4 step 3: every frame the local VAD gate forwards to the dialogue STT
is also appended to the current turn's buffer; when the turn ends the buffer
becomes a WAV (PCM16, 16 kHz, mono — ADR-006) and a background task uploads it to
``POST /internal/utterances``, which stores it and publishes ``utterance.recorded``.

Why the hot path is two *synchronous* methods
---------------------------------------------
:meth:`AudioFork.push` and :meth:`AudioFork.cut` never ``await``: they copy bytes
into a ``bytearray`` and, at the turn boundary, hand the finished WAV to
``asyncio.create_task``.  There is no queue to fill, no lock to take and no
provider or HTTP call inside them, which is what keeps the fork under the 20 ms
budget of T4.2 (measured by :attr:`ForkStats.push_ns_max`) while the upload
latency is paid by a task the dialogue never awaits.  :meth:`AudioFork.drain` is
what the pipeline calls once, when the session ends, to let the last turn land
before ``session.ended``.

Mode A today, Mode B later
--------------------------
The fork owns *no* turn logic: the caller decides when a turn starts (frames
arrive) and when it ends (:meth:`AudioFork.cut`).  Mode A calls ``cut`` from its
``TurnPolicy`` verdict (``pipelines/mode_a_cascade.py``); Mode B (T4.1) will call
exactly the same two methods from the ``semantic_vad`` events of the Realtime
session, so the rest of this module — WAV, keys, event — is unchanged.

Failure policy
--------------
An upload failure is logged and counted, never raised: the dialogue is already
over by then and losing the conversation because MinIO hiccuped would be worse
than losing one turn's evidence.  A turn larger than ``max_turn_bytes`` is capped
and marked ``truncated`` (the WAV stays valid; no frame is silently reordered).
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import time
import wave
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from voice_engine.adapters import AudioFrame

logger = logging.getLogger(__name__)

#: Speaker of the forked audio (``ep.utterances.speaker``, §3.5).
LEARNER = "learner"

#: A turn bigger than this is capped (~8.7 min of 16 kHz mono PCM16).
DEFAULT_MAX_TURN_BYTES = 16 * 1024 * 1024

#: Uploads allowed in flight; the dialogue never waits on them.
DEFAULT_MAX_PENDING_UPLOADS = 4

#: One retry by default: the endpoint is idempotent, a lost turn is not.
DEFAULT_UPLOAD_RETRIES = 1

#: Seconds between the two attempts of a failed upload.
RETRY_DELAY_S = 0.5

#: ADR-006 audio contract.
PCM16_SAMPLE_WIDTH = 2
DEFAULT_SAMPLE_RATE = 16_000
DEFAULT_CHANNELS = 1


class ForkError(RuntimeError):
    """The fork cannot build a valid turn (bad frame, empty audio)."""


def _env_flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = str(env.get(name, "")).strip().lower()
    if not raw:
        return default
    return raw not in {"0", "false", "no", "off"}


def _env_int(env: Mapping[str, str], name: str, default: int, *, minimum: int = 0) -> int:
    raw = str(env.get(name, "")).strip()
    if not raw:
        return default
    try:
        return max(int(float(raw)), minimum)
    except ValueError:
        return default


@dataclass(frozen=True, slots=True)
class ForkSettings:
    """Knobs of the fork, from the environment (``EP_FORK_*``)."""

    enabled: bool = True
    speaker: str = LEARNER
    max_turn_bytes: int = DEFAULT_MAX_TURN_BYTES
    max_pending_uploads: int = DEFAULT_MAX_PENDING_UPLOADS
    upload_retries: int = DEFAULT_UPLOAD_RETRIES
    retry_delay_s: float = RETRY_DELAY_S

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ForkSettings:
        """Read ``EP_FORK_ENABLED`` / ``EP_FORK_MAX_TURN_BYTES`` / the two limits."""
        source: Mapping[str, str] = os.environ if env is None else env
        return cls(
            enabled=_env_flag(source, "EP_FORK_ENABLED", True),
            max_turn_bytes=_env_int(
                source, "EP_FORK_MAX_TURN_BYTES", DEFAULT_MAX_TURN_BYTES, minimum=1024
            ),
            max_pending_uploads=_env_int(
                source, "EP_FORK_MAX_PENDING_UPLOADS", DEFAULT_MAX_PENDING_UPLOADS, minimum=1
            ),
            upload_retries=_env_int(
                source, "EP_FORK_UPLOAD_RETRIES", DEFAULT_UPLOAD_RETRIES, minimum=0
            ),
        )


@dataclass(frozen=True, slots=True)
class AudioTurn:
    """One finished learner turn, ready to be wrapped in a WAV."""

    session_id: str
    turn_index: int
    speaker: str
    pcm: bytes
    sample_rate: int = DEFAULT_SAMPLE_RATE
    num_channels: int = DEFAULT_CHANNELS
    frames: int = 0
    truncated: bool = False

    @property
    def duration_ms(self) -> float:
        """Turn duration from the payload, not from a clock (deterministic)."""
        if not self.pcm or self.sample_rate <= 0 or self.num_channels <= 0:
            return 0.0
        samples = len(self.pcm) / PCM16_SAMPLE_WIDTH / self.num_channels
        return samples / self.sample_rate * 1000.0

    def to_wav(self) -> bytes:
        """Wrap the PCM16 samples in a RIFF/WAVE container (no transcoding)."""
        if not self.pcm:
            raise ForkError("cannot build a WAV from an empty turn")
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as writer:
            writer.setnchannels(self.num_channels)
            writer.setsampwidth(PCM16_SAMPLE_WIDTH)
            writer.setframerate(self.sample_rate)
            writer.writeframes(self.pcm)
        return buffer.getvalue()


class UtteranceSink(Protocol):
    """Where a finished turn goes (real: ``BackendClient``; fake: the suite's)."""

    async def post_utterance(
        self,
        session_id: str,
        *,
        turn_index: int,
        speaker: str,
        wav: bytes,
        duration_ms: float | None = None,
        content_type: str = "audio/wav",
    ) -> Mapping[str, Any]: ...


@runtime_checkable
class LearnerTurn(Protocol):
    """Mode B's completed turn (T4.1 ``LearnerTurnAudio``, structurally).

    Declared here instead of importing ``mode_b_realtime`` so the fork stays
    independent of the engine that produced the audio: Mode A feeds frames
    through :meth:`AudioFork.push`, Mode B hands the assembled turn to
    :meth:`AudioFork.on_learner_turn`, and both end in the same WAV and event.

    Every member is a read-only property so a ``@dataclass(frozen=True)`` turn
    (``LearnerTurnAudio`` and the suite's doubles) matches structurally: a mutable
    protocol attribute would require an invariance that frozen dataclasses cannot
    provide.
    """

    @property
    def session_id(self) -> str: ...

    @property
    def turn_index(self) -> int: ...

    @property
    def sample_rate(self) -> int: ...

    @property
    def num_channels(self) -> int: ...

    @property
    def frames(self) -> Sequence[Any]: ...

    @property
    def pcm16(self) -> bytes: ...

    @property
    def duration_ms(self) -> float: ...


@dataclass
class ForkStats:
    """Counters of the fork (asserted by the suite and logged at the end)."""

    pushed_frames: int = 0
    dropped_frames: int = 0
    turns_cut: int = 0
    turns_discarded: int = 0
    turns_uploaded: int = 0
    uploads: int = 0
    upload_failures: int = 0
    truncated_turns: int = 0
    #: Worst time ``push`` spent on the dialogue path, in nanoseconds.
    push_ns_max: int = 0
    #: Worst time ``cut`` spent on the dialogue path, in nanoseconds.
    cut_ns_max: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "pushed_frames": self.pushed_frames,
            "dropped_frames": self.dropped_frames,
            "turns_cut": self.turns_cut,
            "turns_discarded": self.turns_discarded,
            "turns_uploaded": self.turns_uploaded,
            "uploads": self.uploads,
            "upload_failures": self.upload_failures,
            "truncated_turns": self.truncated_turns,
            "push_ns_max": self.push_ns_max,
            "cut_ns_max": self.cut_ns_max,
        }

    @property
    def push_overhead_ms(self) -> float:
        """Worst-case milliseconds the fork ever added to one microphone frame."""
        return self.push_ns_max / 1_000_000.0


class AudioFork:
    """Buffer the learner's frames per turn and upload each turn asynchronously."""

    def __init__(
        self,
        *,
        session_id: str,
        sink: UtteranceSink,
        settings: ForkSettings | None = None,
        clock: Any = time.perf_counter_ns,
    ) -> None:
        self._session_id = str(session_id)
        self._sink = sink
        self._settings = settings or ForkSettings()
        self._clock = clock
        self._pcm = bytearray()
        self._frames = 0
        self._sample_rate = DEFAULT_SAMPLE_RATE
        self._num_channels = DEFAULT_CHANNELS
        self._truncated = False
        self._semaphore = asyncio.Semaphore(self._settings.max_pending_uploads)
        self._tasks: set[asyncio.Task[None]] = set()
        self.stats = ForkStats()

    # -- introspection -------------------------------------------------------
    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def settings(self) -> ForkSettings:
        return self._settings

    @property
    def buffered_frames(self) -> int:
        return self._frames

    @property
    def pending_uploads(self) -> int:
        return len([task for task in self._tasks if not task.done()])

    # -- the dialogue path (synchronous on purpose) --------------------------
    def push(self, frame: AudioFrame) -> None:
        """Append one forwarded frame to the current turn (never awaits).

        Only the frames the VAD gate decided to forward reach this method, so the
        WAV of a turn contains exactly the audio the dialogue STT was billed for.
        An empty or malformed frame is counted and dropped, not buffered.
        """
        if not self._settings.enabled or not frame.data:
            return
        started = self._clock()
        try:
            if len(frame.data) % PCM16_SAMPLE_WIDTH:
                self.stats.dropped_frames += 1
                logger.warning("fork: dropping a frame of %d odd bytes", len(frame.data))
                return
            if frame.sample_rate != self._sample_rate or frame.num_channels != self._num_channels:
                self.stats.dropped_frames += 1
                logger.warning(
                    "fork: dropping a frame of %d Hz/%d ch while the turn is %d Hz/%d ch",
                    frame.sample_rate,
                    frame.num_channels,
                    self._sample_rate,
                    self._num_channels,
                )
                return
            if len(self._pcm) + len(frame.data) > self._settings.max_turn_bytes:
                # Cap the turn instead of emitting a corrupt WAV; the metrics of a
                # truncated turn are still computed from the surviving audio.
                self._truncated = True
                self.stats.dropped_frames += 1
                return
            self._pcm.extend(frame.data)
            self._frames += 1
            self.stats.pushed_frames += 1
        finally:
            elapsed = self._clock() - started
            if elapsed > self.stats.push_ns_max:
                self.stats.push_ns_max = elapsed

    def cut(self, *, turn_index: int, speaker: str | None = None) -> asyncio.Task[None] | None:
        """Close the turn: schedule the WAV upload and free the buffer (never awaits).

        The returned task exists for the suite; the pipeline ignores it.  ``None``
        means "nothing to upload" (no forwarded frame, or the fork is disabled).
        """
        if not self._settings.enabled:
            return None
        started = self._clock()
        try:
            if not self._pcm:
                self.stats.turns_discarded += 1
                return None
            turn = AudioTurn(
                session_id=self._session_id,
                turn_index=turn_index,
                speaker=speaker or self._settings.speaker,
                pcm=bytes(self._pcm),
                sample_rate=self._sample_rate,
                num_channels=self._num_channels,
                frames=self._frames,
                truncated=self._truncated,
            )
            self._reset()
            self.stats.turns_cut += 1
            if turn.truncated:
                self.stats.truncated_turns += 1
                logger.warning(
                    "fork: turn %s of session %s was capped at %d bytes",
                    turn_index,
                    self._session_id,
                    self._settings.max_turn_bytes,
                )
            task = asyncio.create_task(
                self._upload(turn), name=f"fork-upload-{self._session_id}-{turn_index}"
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return task
        finally:
            elapsed = self._clock() - started
            if elapsed > self.stats.cut_ns_max:
                self.stats.cut_ns_max = elapsed

    def discard(self) -> None:
        """Throw the current buffer away (a turn the dialogue itself dropped)."""
        if not self._settings.enabled:
            return
        if self._pcm:
            self.stats.turns_discarded += 1
        self._reset()

    # -- Mode B entrypoint (T4.1) --------------------------------------------
    async def on_learner_turn(self, turn: LearnerTurn) -> None:
        """Fork a turn Mode B already assembled (``LearnerTurnFork``, T4.1).

        The audio arrives as one object instead of frame by frame; the WAV, the
        object key, the event and the failure policy are the same as in Mode A.
        The upload is scheduled and *not* awaited, so the full-duplex loop pays
        nothing beyond the copy — the same 20 ms budget of T4.2 applies.
        """
        if not self._settings.enabled:
            return
        started = self._clock()
        try:
            pcm = bytes(turn.pcm16)
            truncated = False
            limit = self._settings.max_turn_bytes
            if len(pcm) > limit:
                # Keep a whole number of PCM16 samples so the WAV stays valid.
                pcm = pcm[: limit - (limit % PCM16_SAMPLE_WIDTH)]
                truncated = True
            if not pcm:
                self.stats.turns_discarded += 1
                return
            audio = AudioTurn(
                session_id=str(turn.session_id),
                turn_index=int(turn.turn_index),
                speaker=self._settings.speaker,
                pcm=pcm,
                sample_rate=int(turn.sample_rate),
                num_channels=int(turn.num_channels),
                frames=len(turn.frames),
                truncated=truncated,
            )
            self.stats.turns_cut += 1
            if truncated:
                self.stats.truncated_turns += 1
            task = asyncio.create_task(
                self._upload(audio),
                name=f"fork-upload-{self._session_id}-{audio.turn_index}",
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        finally:
            elapsed = self._clock() - started
            if elapsed > self.stats.cut_ns_max:
                self.stats.cut_ns_max = elapsed

    # -- background ----------------------------------------------------------
    async def _upload(self, turn: AudioTurn) -> None:
        """Upload one turn, with the endpoint's idempotency as the safety net."""
        wav = turn.to_wav()
        last_error: BaseException | None = None
        async with self._semaphore:
            for attempt in range(self._settings.upload_retries + 1):
                try:
                    await self._sink.post_utterance(
                        turn.session_id,
                        turn_index=turn.turn_index,
                        speaker=turn.speaker,
                        wav=wav,
                        duration_ms=turn.duration_ms,
                    )
                except Exception as error:  # noqa: BLE001 - never break the dialogue
                    last_error = error
                    if attempt < self._settings.upload_retries:
                        logger.info(
                            "fork: retrying turn %s after %s", turn.turn_index, error
                        )
                        await asyncio.sleep(self._settings.retry_delay_s)
                    continue
                self.stats.uploads += 1
                self.stats.turns_uploaded += 1
                logger.info(
                    "fork: turn %s of session %s uploaded (%.0f ms, %d bytes)",
                    turn.turn_index,
                    self._session_id,
                    turn.duration_ms,
                    len(wav),
                )
                return
        self.stats.upload_failures += 1
        logger.warning(
            "fork: turn %s of session %s was not uploaded: %s",
            turn.turn_index,
            self._session_id,
            last_error,
        )

    async def drain(self) -> None:
        """Wait for every upload currently in flight (called at session end)."""
        while True:
            pending = [task for task in self._tasks if not task.done()]
            if not pending:
                return
            await asyncio.gather(*pending, return_exceptions=True)

    async def aclose(self) -> None:
        """Drain and release: the last turn must land before ``session.ended``."""
        await self.drain()

    # -- internals -----------------------------------------------------------
    def _reset(self) -> None:
        self._pcm = bytearray()
        self._frames = 0
        self._truncated = False


def build_fork(
    *,
    session_id: str,
    sink: UtteranceSink,
    settings: ForkSettings | None = None,
) -> AudioFork | None:
    """Build the fork or ``None`` when ``EP_FORK_ENABLED`` turns it off.

    The pipeline treats ``None`` as "no branch": the dialogue works exactly as it
    did in T3.3, which is the switch used to measure the fork's cost.
    """
    resolved = settings or ForkSettings.from_env()
    if not resolved.enabled:
        logger.info("audio fork disabled by EP_FORK_ENABLED")
        return None
    return AudioFork(session_id=session_id, sink=sink, settings=resolved)


__all__ = [
    "DEFAULT_CHANNELS",
    "DEFAULT_MAX_PENDING_UPLOADS",
    "DEFAULT_MAX_TURN_BYTES",
    "DEFAULT_SAMPLE_RATE",
    "DEFAULT_UPLOAD_RETRIES",
    "LEARNER",
    "PCM16_SAMPLE_WIDTH",
    "AudioFork",
    "AudioTurn",
    "ForkError",
    "ForkSettings",
    "ForkStats",
    "LearnerTurn",
    "UtteranceSink",
    "build_fork",
]
