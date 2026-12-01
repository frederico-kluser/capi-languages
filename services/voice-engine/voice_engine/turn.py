"""The three behaviours a voice turn must get right (ROADMAP T3.3).

1. :class:`VADGate` — **local VAD before any paid STT.**  Nothing is streamed to
   Deepgram until speech is confirmed, and trailing silence is measured locally
   instead of being billed.  A bounded pre-roll keeps the first phoneme from
   being clipped.
2. :class:`TurnPolicy` — **hesitation is not the end of a turn.**  Silence alone
   never ends a turn before ``hesitation_ms`` (2 s by default); before that only
   the semantic detector (Smart Turn v3.2) may close it, and a hard endpoint
   catches the learner who simply walks away.
3. :class:`SpeechOutput` — **barge-in drops the local TTS buffer.**  Chunks are
   produced into a bounded queue and played by a writer task; an interrupt
   drains the queue, tells the transport to flush what it already published and
   makes the producer stop at the next chunk boundary.

:class:`SentenceChunker` sits in front of the TTS: synthesising per sentence
gives the first audio much earlier than waiting for the whole answer (T3.3
p50 < 800 ms) and gives the barge-in something to cut.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from voice_engine.adapters import TTS, VAD, AudioChunk, AudioFrame, Transport

logger = logging.getLogger(__name__)

#: Terminators (plus closing quotes/brackets) — the sentence start decides the cut.
_SENTENCE_END = re.compile(r"[.!?…][\"')\]]*")


@dataclass
class OutputStats:
    """What one spoken answer produced (cost, spans and the turn record)."""

    text: str = ""
    chunks: int = 0
    bytes: int = 0
    audio_ms: float = 0.0
    characters: int = 0
    dropped_chunks: int = 0
    first_chunk_ms: float | None = None
    interrupted: bool = False


class SentenceChunker:
    """Split an LLM delta stream into speakable sentences.

    A cut needs punctuation **followed by whitespace or the end of the buffer**,
    so ``e.g.`` or a decimal point never split a chunk; a very long sentence
    without punctuation is cut on the last space before ``max_chars``.
    """

    def __init__(self, *, max_chars: int = 240) -> None:
        if max_chars < 8:
            raise ValueError("max_chars must be at least 8")
        self._max_chars = int(max_chars)

    def find_cut(self, buffer: str) -> int | None:
        """Index just after the end of the first complete sentence, if any."""
        for match in _SENTENCE_END.finditer(buffer):
            end = match.end()
            rest = buffer[end:]
            # Last piece of the token before the terminator: for "e.g." that is
            # "g" (an initialism, the sentence continues), for "Right." it is the
            # whole word.
            piece = buffer[: match.start()].rsplit(".", 1)[-1].strip()
            if not rest.strip():
                # The model paused right after the terminator: speak it now, unless
                # it looks like an initialism ("e.g.", "U.S.") whose last piece is
                # a single letter and whose sentence probably continues.
                if len(piece) > 1:
                    return end
                continue
            if not rest[0].isspace():
                continue  # `3.14`, `e.g` — not a boundary
            following = rest.lstrip()[:1]
            starts_sentence = bool(following) and (
                following.isupper()
                or following.isdigit()
                or following in {'"', "'", "(", "[", "“", "‘"}
            )
            if starts_sentence:
                return end
        if len(buffer) >= self._max_chars:
            window = buffer[: self._max_chars]
            space = window.rfind(" ")
            return space + 1 if space > 0 else self._max_chars
        return None

    async def chunks(self, deltas: AsyncIterator[str]) -> AsyncIterator[str]:
        """Yield sentence-sized pieces as the model produces them."""
        buffer = ""
        async for delta in deltas:
            if not delta:
                continue
            buffer += delta
            while True:
                cut = self.find_cut(buffer)
                if cut is None:
                    break
                sentence = buffer[:cut].strip()
                buffer = buffer[cut:].lstrip()
                if sentence:
                    yield sentence
        remainder = buffer.strip()
        if remainder:
            yield remainder


@dataclass(frozen=True)
class GateDecision:
    """Verdict of :meth:`VADGate.process` for one frame."""

    speech: bool
    probability: float = 0.0
    #: Frames to forward to the paid STT (empty means "do not send anything").
    frames: tuple[AudioFrame, ...] = ()
    #: Silence dropped so far by the gate, cumulative (never billed).
    dropped_ms: float = 0.0

    @property
    def forwarding(self) -> bool:
        return bool(self.frames)


class VADGate:
    """Local voice-activity gate in front of the paid STT (T3.3 acceptance).

    States: *closed* (buffering at most ``preroll_frames`` of audio, forwarding
    nothing) and *open* (speech confirmed: every speech frame is forwarded).  A
    non-speech frame while open is dropped — the end-of-turn logic measures that
    silence from the frame durations, so Deepgram never bills it.
    """

    def __init__(
        self,
        vad: VAD,
        *,
        threshold: float = 0.5,
        preroll_frames: int = 4,
        min_speech_frames: int = 3,
    ) -> None:
        if min_speech_frames < 1:
            raise ValueError("min_speech_frames must be positive")
        self._vad = vad
        self._threshold = float(threshold)
        self._preroll: deque[AudioFrame] = deque(maxlen=max(int(preroll_frames), 0))
        self._min_speech_frames = int(min_speech_frames)
        self._speech_run = 0
        self._open = False
        self._dropped_ms = 0.0
        self._forwarded_ms = 0.0
        self._forwarded_frames = 0

    @property
    def open(self) -> bool:
        return self._open

    @property
    def dropped_ms(self) -> float:
        """Silence kept away from the provider (what the gate saves)."""
        return self._dropped_ms

    @property
    def forwarded_ms(self) -> float:
        return self._forwarded_ms

    @property
    def forwarded_frames(self) -> int:
        return self._forwarded_frames

    async def process(self, frame: AudioFrame) -> GateDecision:
        """Decide what to do with ``frame`` in the current gate state."""
        score = float(await self._vad.speech_probability(frame))
        speech = score >= self._threshold

        if self._open:
            if speech:
                self._forward(frame)
                return GateDecision(
                    speech=True,
                    probability=score,
                    frames=(frame,),
                    dropped_ms=self._dropped_ms,
                )
            self._dropped_ms += frame.duration_ms
            return GateDecision(
                speech=False, probability=score, dropped_ms=self._dropped_ms
            )

        if speech:
            self._speech_run += 1
            self._preroll.append(frame)
            if self._speech_run < self._min_speech_frames:
                return GateDecision(speech=True, probability=score)
            self._open = True
            frames = tuple(self._preroll)
            self._preroll.clear()
            self._speech_run = 0
            for buffered in frames:
                self._forward(buffered)
            return GateDecision(
                speech=True,
                probability=score,
                frames=frames,
                dropped_ms=self._dropped_ms,
            )

        self._speech_run = 0
        self._dropped_ms += frame.duration_ms
        if self._preroll.maxlen:
            self._preroll.append(frame)
        return GateDecision(speech=False, probability=score, dropped_ms=self._dropped_ms)

    def close_turn(self) -> None:
        """Close the gate at the end of a turn (the next turn starts silent)."""
        self._open = False
        self._speech_run = 0
        self._preroll.clear()

    def _forward(self, frame: AudioFrame) -> None:
        self._forwarded_frames += 1
        self._forwarded_ms += frame.duration_ms


@dataclass(frozen=True)
class TurnDecision:
    """Verdict of :meth:`TurnPolicy.decide`."""

    ended: bool
    reason: str = ""


class TurnPolicy:
    """End-of-turn decision that never mistakes a hesitation for an ending.

    * silence alone is **never** a reason before ``hesitation_ms`` (2 s): up to
      that point only the semantic detector may close the turn, because the
      learner may simply be searching for a word (§3.4, K1 §1);
    * the semantic detector (Smart Turn v3.2 / Deepgram Flux endpointing) closes
      the turn as soon as it is confident and ``min_silence_ms`` has passed —
      that is what keeps the p50 under 800 ms;
    * ``hard_endpoint_ms`` (3.5 s by default, always above ``hesitation_ms``)
      closes a turn the learner abandoned;
    * ``max_turn_ms`` is a safety valve for a stuck stream.
    """

    def __init__(
        self,
        *,
        min_silence_ms: float = 350.0,
        hesitation_ms: float = 2000.0,
        hard_endpoint_ms: float = 3500.0,
        semantic_threshold: float = 0.5,
        max_turn_ms: float = 120_000.0,
    ) -> None:
        if min_silence_ms <= 0:
            raise ValueError("min_silence_ms must be positive")
        if hard_endpoint_ms <= hesitation_ms:
            raise ValueError(
                "hard_endpoint_ms must be greater than hesitation_ms, otherwise a pause "
                "would end the turn (T3.3 acceptance)"
            )
        self.min_silence_ms = float(min_silence_ms)
        self.hesitation_ms = float(hesitation_ms)
        self.hard_endpoint_ms = float(hard_endpoint_ms)
        self.semantic_threshold = float(semantic_threshold)
        self.max_turn_ms = float(max_turn_ms)

    def decide(
        self,
        *,
        silence_ms: float,
        semantic_score: float | None = None,
        turn_ms: float = 0.0,
        heard_speech: bool = True,
    ) -> TurnDecision:
        """Return whether the learner's turn is over, and why."""
        if not heard_speech:
            return TurnDecision(False)
        if silence_ms < self.min_silence_ms:
            return TurnDecision(False)
        if semantic_score is not None and semantic_score >= self.semantic_threshold:
            return TurnDecision(True, "semantic")
        if turn_ms >= self.max_turn_ms:
            return TurnDecision(True, "max_turn")
        if silence_ms >= self.hard_endpoint_ms:
            return TurnDecision(True, "hard_endpoint")
        return TurnDecision(False)


class SpeechOutput:
    """Stream TTS audio to the transport with a droppable local buffer.

    The producer (:meth:`speak`) pulls TTS chunks into a bounded queue; the
    writer task plays them in order.  :meth:`interrupt` — the barge-in path —
    sets the flag, drains the queue and flushes the transport, so no residual
    audio is left locally (the roadmap notes Cartesia can already have shipped
    ~764 ms to the transport; flushing there is the transport's job, see
    ``Transport.clear_audio``).
    """

    def __init__(
        self,
        tts: TTS,
        sink: Transport,
        *,
        clock: Callable[[], float] = time.monotonic,
        buffer_chunks: int = 32,
        sentence_max_chars: int = 240,
    ) -> None:
        self._tts = tts
        self._sink = sink
        self._clock = clock
        self._queue: asyncio.Queue[AudioChunk | None] = asyncio.Queue(
            maxsize=max(int(buffer_chunks), 1)
        )
        self._chunker = SentenceChunker(max_chars=sentence_max_chars)
        self._interrupted = asyncio.Event()
        self._speaking = False
        self._stats = OutputStats()
        self._sentinel_enqueued = False

    @property
    def speaking(self) -> bool:
        return self._speaking

    @property
    def stats(self) -> OutputStats:
        return self._stats

    @property
    def buffered_chunks(self) -> int:
        """Chunks generated but not yet played (what a barge-in throws away)."""
        return self._queue.qsize()

    async def speak(self, deltas: AsyncIterator[str]) -> OutputStats:
        """Synthesise and play ``deltas``; returns what was actually spoken."""
        while not self._queue.empty():  # a previous interrupt may have left a marker
            self._queue.get_nowait()
        stats = OutputStats()
        self._stats = stats
        self._interrupted.clear()
        self._sentinel_enqueued = False
        self._speaking = True
        started = self._clock()
        writer = asyncio.create_task(self._write_loop(stats))
        try:
            async for sentence in self._chunker.chunks(deltas):
                if self._interrupted.is_set():
                    break
                stats.characters += len(sentence)
                stats.text = f"{stats.text} {sentence}".strip()
                async for chunk in self._tts.stream(sentence):
                    if self._interrupted.is_set():
                        break
                    if stats.first_chunk_ms is None:
                        stats.first_chunk_ms = (self._clock() - started) * 1000.0
                    await self._produce(chunk)
        finally:
            await self._send_sentinel()
            await writer
            self._speaking = False
            stats.interrupted = self._interrupted.is_set()
        return stats

    async def _send_sentinel(self) -> None:
        """Tell the writer that no more chunks are coming (exactly once)."""
        if self._sentinel_enqueued:
            return
        self._sentinel_enqueued = True
        await self._queue.put(None)

    async def _produce(self, chunk: AudioChunk) -> None:
        if self._interrupted.is_set():
            return
        await self._queue.put(chunk)

    async def _write_loop(self, stats: OutputStats) -> None:
        while True:
            chunk = await self._queue.get()
            if chunk is None:
                return
            if self._interrupted.is_set():
                stats.dropped_chunks += 1
                continue
            await self._sink.write_audio(chunk)
            stats.chunks += 1
            stats.bytes += len(chunk.data)
            stats.audio_ms += chunk.duration_ms

    async def interrupt(self) -> int:
        """Drop the local buffer and flush the transport (barge-in)."""
        if not self._speaking and self._queue.empty():
            return 0
        self._interrupted.set()
        dropped = 0
        sentinel = self._sentinel_enqueued
        while not self._queue.empty():
            item = self._queue.get_nowait()
            if item is None:
                sentinel = True
            else:
                dropped += 1
        if sentinel:
            # The writer waits for this marker: put it back so it can finish.
            self._sentinel_enqueued = True
            self._queue.put_nowait(None)
        self._stats.dropped_chunks += dropped
        await self._sink.clear_audio()
        if dropped:
            logger.info("barge-in: dropped %d buffered TTS chunks", dropped)
        return dropped

    async def aclose(self) -> None:
        self._interrupted.set()
        while not self._queue.empty():
            self._queue.get_nowait()


def summarise(value: Any) -> str:  # pragma: no cover - debugging helper
    """Compact ``repr`` for logs (never dumps audio or transcripts)."""
    if isinstance(value, AudioFrame | AudioChunk):
        return f"<{type(value).__name__} {len(value.data)}B {value.duration_ms:.0f}ms>"
    return repr(value)


__all__ = [
    "GateDecision",
    "OutputStats",
    "SentenceChunker",
    "SpeechOutput",
    "TurnDecision",
    "TurnPolicy",
    "VADGate",
]
