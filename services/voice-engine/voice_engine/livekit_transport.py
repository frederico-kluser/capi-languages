"""LiveKit room transport (ROADMAP T3.3, §2.4, §3.4).

The learner's browser connects to the LiveKit **edge in São Paulo**; the worker
runs in ``us-east`` and joins the same room as a participant.  This module owns
the ``livekit.rtc`` details:

* :meth:`LiveKitTransport.connect` joins and subscribes to the learner's track;
* :meth:`LiveKitTransport.frames` yields :class:`AudioFrame` (16 kHz PCM16) in
  order, which is what the VAD gate consumes;
* :meth:`LiveKitTransport.write_audio` captures TTS chunks into an
  ``rtc.AudioSource`` and :meth:`LiveKitTransport.clear_audio` flushes it — the
  transport half of the barge-in requirement (the local half is
  ``voice_engine.turn.SpeechOutput``);
* :meth:`LiveKitTransport.publish_data` carries room data messages (the subtitle
  of the tutor's line; T4.2 will use it for the acoustic-evidence push).

Every SDK import happens inside ``connect``/``__init__``: importing this module
never needs ``livekit`` installed.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Mapping
from typing import Any

from voice_engine.adapters import AudioChunk, AudioFrame
from voice_engine.config import DEFAULT_NUM_CHANNELS, DEFAULT_SAMPLE_RATE
from voice_engine.errors import EngineDependencyError

logger = logging.getLogger(__name__)

INSTALL_HINT = "install `livekit` (see services/voice-engine/requirements.txt)"


class LiveKitTransport:
    """``livekit.rtc.Room`` behind :class:`voice_engine.adapters.Transport`."""

    def __init__(
        self,
        room: Any,
        *,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        num_channels: int = DEFAULT_NUM_CHANNELS,
        queue_size: int = 512,
    ) -> None:
        self._room = room
        self._sample_rate = sample_rate
        self._num_channels = num_channels
        self._frames: asyncio.Queue[AudioFrame | None] = asyncio.Queue(maxsize=queue_size)
        self._stream_tasks: set[asyncio.Task[None]] = set()
        self._source: Any = None
        self._track: Any = None
        self._closed = False

    # -- construction --------------------------------------------------------
    @classmethod
    async def connect(
        cls,
        *,
        url: str,
        token: str,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        num_channels: int = DEFAULT_NUM_CHANNELS,
    ) -> LiveKitTransport:
        """Join ``url`` with ``token`` (standalone process, e.g. a local run)."""
        try:
            from livekit import rtc
        except ImportError as error:  # pragma: no cover - depends on the image
            raise EngineDependencyError(f"LiveKit is required for the transport; {INSTALL_HINT}") from error
        joined = rtc.Room()
        await joined.connect(url, token)
        return await cls.attach(joined, sample_rate=sample_rate, num_channels=num_channels)

    @classmethod
    async def attach(
        cls,
        room: Any,
        *,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        num_channels: int = DEFAULT_NUM_CHANNELS,
    ) -> LiveKitTransport:
        """Wrap the room the LiveKit Agents SDK already connected for this job."""
        try:
            from livekit import rtc
        except ImportError as error:  # pragma: no cover - depends on the image
            raise EngineDependencyError(f"LiveKit is required for the transport; {INSTALL_HINT}") from error
        transport = cls(room, sample_rate=sample_rate, num_channels=num_channels)
        await transport._start_audio(rtc)
        room.on("track_subscribed", transport._on_track_subscribed)
        room.on("disconnected", transport._on_disconnected)
        return transport

    async def _start_audio(self, rtc: Any) -> None:  # pragma: no cover - SDK
        self._source = rtc.AudioSource(self._sample_rate, self._num_channels)
        self._track = rtc.LocalAudioTrack.create_audio_track("ep-agent", self._source)
        options = rtc.TrackPublishOptions()
        options.source = rtc.TrackSource.SOURCE_MICROPHONE
        await self._room.local_participant.publish_track(self._track, options)

    # -- room events ---------------------------------------------------------
    def _on_track_subscribed(self, track: Any, *_args: Any) -> None:  # pragma: no cover - SDK
        if getattr(track, "kind", None) != 1:  # TrackKind.KIND_AUDIO
            return
        task = asyncio.create_task(self._pump_track(track))
        self._stream_tasks.add(task)
        task.add_done_callback(self._stream_tasks.discard)

    def _on_disconnected(self, *_args: Any) -> None:  # pragma: no cover - SDK
        self._frames.put_nowait(None)

    async def _pump_track(self, track: Any) -> None:  # pragma: no cover - SDK
        from livekit import rtc

        stream = rtc.AudioStream(track)
        async for event in stream:
            frame = getattr(event, "frame", event)
            await self._frames.put(
                AudioFrame(
                    data=bytes(frame.data),
                    sample_rate=int(getattr(frame, "sample_rate", self._sample_rate)),
                    num_channels=int(getattr(frame, "num_channels", self._num_channels)),
                )
            )

    # -- Transport protocol --------------------------------------------------
    async def frames(self) -> AsyncIterator[AudioFrame]:  # pragma: no cover - SDK
        while True:
            frame = await self._frames.get()
            if frame is None:
                return
            yield frame

    async def write_audio(self, chunk: AudioChunk) -> None:  # pragma: no cover - SDK
        if self._source is None:
            return
        from livekit import rtc

        frame = rtc.AudioFrame(
            data=chunk.data,
            sample_rate=chunk.sample_rate,
            num_channels=chunk.num_channels,
            samples_per_channel=len(chunk.data) // 2 // max(chunk.num_channels, 1),
        )
        await self._source.capture_frame(frame)

    async def clear_audio(self) -> None:  # pragma: no cover - SDK
        """Flush the published buffer (barge-in)."""
        clear = getattr(self._source, "clear_queue", None)
        if callable(clear):
            clear()

    async def publish_data(self, topic: str, payload: Mapping[str, Any]) -> None:  # pragma: no cover
        import json

        await self._room.local_participant.publish_data(
            json.dumps(dict(payload)), topic=topic
        )

    async def close(self) -> None:  # pragma: no cover - SDK
        if self._closed:
            return
        self._closed = True
        for task in list(self._stream_tasks):
            task.cancel()
        for task in list(self._stream_tasks):
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - best effort
                logger.debug("audio stream task ended with an error", exc_info=True)
        self._stream_tasks.clear()
        self._frames.put_nowait(None)
        try:
            await self._room.disconnect()
        except Exception:  # noqa: BLE001 - leaving a dead room is not an error
            logger.warning("error leaving the LiveKit room", exc_info=True)


__all__ = ["INSTALL_HINT", "LiveKitTransport"]
