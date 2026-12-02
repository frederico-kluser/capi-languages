"""Offline CAPT service (ROADMAP §3.2, §7 T6.4).

Optional, behind the backend's ``capt_local`` flag: CTC forced alignment plus GOP
over the transplanted SpeaKoach numpy core (MIT, see THIRD_PARTY_NOTICES.txt
block [7]), CPU-only.  The heavy inference/G2P imports are lazy, so this package,
its HTTP app and its test suite import without torch, transformers or espeak-ng.
"""

from capt_local.align import AlignedPhoneme, align
from capt_local.assess import LocalCaptAssessor
from capt_local.config import WEIGHTS, Settings, weights_summary
from capt_local.errors import (
    AssessmentError,
    AudioFormatError,
    CaptLocalError,
    G2PUnavailableError,
    ModelUnavailableError,
)
from capt_local.gop import PhonemeScore, score_phonemes

__version__ = "0.1.0"

__all__ = [
    "WEIGHTS",
    "AlignedPhoneme",
    "AssessmentError",
    "AudioFormatError",
    "CaptLocalError",
    "G2PUnavailableError",
    "LocalCaptAssessor",
    "ModelUnavailableError",
    "PhonemeScore",
    "Settings",
    "__version__",
    "align",
    "score_phonemes",
    "weights_summary",
]
