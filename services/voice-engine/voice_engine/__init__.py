"""Voice-engine worker for Mode A of the ROADMAP (T3.3, §2.4, §3.4).

The package deliberately imports **no** Pipecat, LiveKit or provider SDK at import
time: ``voice_engine`` must install, import and pass its own test suite on a
machine without those wheels (``requirements.txt`` is only needed to run the
real worker).  The heavy imports live behind ``try: import ...`` inside
:mod:`voice_engine.pipecat_adapters` and :mod:`voice_engine.livekit_transport`,
and the pipeline only sees the protocols of :mod:`voice_engine.adapters`.

Layout:

* :mod:`voice_engine.config` — the ``EP_*``/``LIVEKIT_*`` environment contract;
* :mod:`voice_engine.backend_client` — the ``/internal`` API of the FastAPI app;
* :mod:`voice_engine.context` — prefix + tail, and the prefix-hash check;
* :mod:`voice_engine.turn` — VAD gate, end-of-turn policy, barge-in buffer;
* :mod:`voice_engine.pipelines.mode_a_cascade` — the cascade itself;
* :mod:`voice_engine.pipelines.mode_b_realtime` — ``gpt-realtime-2.1`` bridge and
  the engine selection (``cascade`` / ``realtime`` / ``live``);
* :mod:`voice_engine.pipelines.live` — ``gpt-live-1.1`` bridge on
  ``v1/live/sessions`` (the preferred full-duplex engine of the BYOK release);
* :mod:`voice_engine.app` — the LiveKit Agents worker entrypoint.
"""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = ["__version__"]
