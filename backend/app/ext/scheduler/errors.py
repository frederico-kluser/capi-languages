"""Typed failures of the tick scheduler (ROADMAP §3.4/§3.7, issue #18).

The CLI maps :class:`SchedulerConfigError` onto exit code 2 (a deployment that
cannot be honoured) and logs any other failure with exit code 1.  Nothing here
carries a credential.
"""

from __future__ import annotations


class SchedulerError(RuntimeError):
    """Base of the scheduler failures."""


class SchedulerConfigError(SchedulerError):
    """The scheduler configuration cannot be honoured (time zone, cadence, ticks)."""


__all__ = [
    "SchedulerConfigError",
    "SchedulerError",
]
