"""Pytest bootstrap of the voice-engine suite (ROADMAP T3.3).

Tests import ``voice_engine`` from this checkout without installing the package,
and never need Pipecat, LiveKit or a provider key: the fakes of ``tests/fakes.py``
stand in for every hop of the cascade.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

# Keep the suite output readable: the pipeline logs one line per turn.
logging.getLogger("voice_engine").setLevel(logging.CRITICAL)
