"""Voice pipelines (ROADMAP §3.2): one module per conversation mode.

``mode_a_cascade`` is T3.3 (this task).  ``mode_b_realtime`` (T4.1),
``fork`` (T4.2) and ``flows/four_three_two`` (T5.3) belong to other tasks of the
ownership matrix and are added as separate modules.
"""

from __future__ import annotations

from voice_engine.pipelines.mode_a_cascade import (
    ModeACascadePipeline,
    PipelineResult,
    TurnOutcome,
)

__all__ = ["ModeACascadePipeline", "PipelineResult", "TurnOutcome"]
