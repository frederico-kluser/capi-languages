"""Voice pipelines (ROADMAP §3.2): one module per conversation engine.

``mode_a_cascade`` is the Mode A cascade (T3.3).  ``mode_b_realtime`` is the
``gpt-realtime-2.1`` full-duplex bridge (T4.1) and ``live`` is the
``gpt-live-1.1`` full-duplex bridge on ``v1/live/sessions`` (BYOK plan §4, the
preferred engine when ``config/providers.yaml`` declares ``realtime.api: live``).
``fork`` (T4.2) and ``flows/four_three_two`` (T5.3) keep their own tasks; the
engine selection lives in ``mode_b_realtime.select_engine`` and is applied by
``voice_engine.app.build_pipeline``.
"""

from __future__ import annotations

from voice_engine.pipelines.mode_a_cascade import (
    ModeACascadePipeline,
    PipelineResult,
    TurnOutcome,
)

__all__ = ["ModeACascadePipeline", "PipelineResult", "TurnOutcome"]
