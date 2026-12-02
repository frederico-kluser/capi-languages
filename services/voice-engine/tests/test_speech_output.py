"""Barge-in: the local TTS buffer is dropped and the room is flushed (T3.3)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from tests.fakes import (
    BlockingTTS,
    BlockingTransport,
    FakeTransport,
    FakeTTS,
    wait_until,
)
from voice_engine.turn import SpeechOutput


async def _deltas(text: str) -> AsyncIterator[str]:
    """Yield ``text`` as two deltas, the way an LLM would stream it."""
    half = max(len(text) // 2, 1)
    yield text[:half]
    yield text[half:]


async def test_playback_writes_every_chunk_in_order() -> None:
    tts = FakeTTS(chunk_chars=4)
    transport = FakeTransport()
    output = SpeechOutput(tts, transport, buffer_chunks=8, sentence_max_chars=40)

    stats = await output.speak(_deltas("Right. What is the number?"))

    assert stats.interrupted is False
    assert stats.chunks == len(transport.written) > 0
    # The chunker strips the inter-sentence space before synthesis.
    assert stats.characters == len("Right.") + len("What is the number?")
    assert stats.audio_ms == pytest.approx(transport.written_ms)
    assert stats.first_chunk_ms is not None and stats.first_chunk_ms >= 0
    assert transport.clears == 0
    assert output.speaking is False


async def test_barge_in_drops_the_buffered_chunks_and_flushes_the_room() -> None:
    tts = FakeTTS(chunk_chars=1)
    transport = BlockingTransport()
    output = SpeechOutput(tts, transport, buffer_chunks=4, sentence_max_chars=20)

    task = asyncio.create_task(output.speak(_deltas("A sentence that keeps going. " * 4)))
    await asyncio.wait_for(transport.first_write.wait(), timeout=2)
    await wait_until(lambda: output.buffered_chunks > 0)
    assert output.speaking is True

    dropped = await output.interrupt()

    assert dropped >= 1
    assert output.buffered_chunks == 0, "the local buffer is empty after a barge-in"
    assert transport.clears == 1, "the transport flushes what it had already published"

    transport.write_release.set()
    stats = await asyncio.wait_for(task, timeout=2)

    assert stats.interrupted is True
    assert stats.dropped_chunks >= dropped
    assert len(transport.written) <= 1, "only the in-flight chunk may reach the room"
    assert output.speaking is False


async def test_interrupt_without_playback_is_a_noop() -> None:
    transport = FakeTransport()
    output = SpeechOutput(FakeTTS(), transport)
    assert await output.interrupt() == 0
    assert transport.clears == 0


async def test_a_second_answer_after_a_barge_in_plays_normally() -> None:
    # The barge-in window has to be deterministic: with a fast fake the whole first
    # answer can finish before ``wait_until`` observes ``speaking`` (a real race on
    # the faster CI runner).  ``BlockingTTS`` blocks before the first audio chunk,
    # so the interrupt below always lands mid-speech.
    tts = BlockingTTS(chunk_chars=20)
    transport = FakeTransport()
    output = SpeechOutput(tts, transport, buffer_chunks=8, sentence_max_chars=200)

    first = asyncio.create_task(output.speak(_deltas("One two three.")))
    await asyncio.wait_for(tts.started.wait(), timeout=10.0)
    await output.interrupt()
    tts.release.set()
    await asyncio.wait_for(first, timeout=10.0)

    stats = await output.speak(_deltas("Four five six."))

    assert stats.interrupted is False
    assert stats.chunks > 0
