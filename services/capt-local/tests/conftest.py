"""Pytest bootstrap of the offline CAPT suite (ROADMAP §7 T6.4).

Tests import ``capt_local`` from this checkout without installing the package,
and never need torch, transformers or espeak-ng: the inferencer and the G2P of
``tests/fakes.py`` stand in for the model, and the frames are synthetic.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

# Keep the suite output readable: the assessor logs one line per request.
logging.getLogger("capt_local").setLevel(logging.CRITICAL)
