"""Grapheme-to-phoneme conversion of the offline CAPT service (ROADMAP T6.4).

The wav2vec2 model was trained on espeak-produced IPA transcripts, so espeak-ng
(GPLv3+, a system package) is the only G2P whose label space aligns exactly with
the model.  Like the rest of the service, the import is lazy: the offline suite
never needs the wheel or the binary, and their absence is a typed error naming
the install hint (donor: ``speakcoach/pronunciation/g2p.py``, MIT; the word
tokenizer is kept, the label heuristics of the donor's mandarin-oriented copy are
not part of this task).
"""

from __future__ import annotations

import logging
import re
import shutil
from collections.abc import Sequence
from functools import lru_cache

from capt_local.errors import G2PUnavailableError

log = logging.getLogger(__name__)

#: A word is letters and apostrophes (the same tokenisation the donor used).
WORD_RE = re.compile(r"[A-Za-z']+")


def tokenize_words(text: str) -> list[str]:
    """Split expected text into the words the assessment reports."""
    return WORD_RE.findall(text)


def espeak_binary() -> str | None:
    """Path of the ``espeak-ng``/``espeak`` binary, or ``None``."""
    return shutil.which("espeak-ng") or shutil.which("espeak")


@lru_cache(maxsize=1)
def _separator() -> object:
    from phonemizer.separator import Separator

    # One space between phonemes, a pipe between words (we phonemize one word at a
    # time, so the word separator is only a guard).
    return Separator(phone=" ", word="|", syllable="")


@lru_cache(maxsize=2048)
def phonemize_word(word: str, language: str = "en-us") -> tuple[str, ...]:
    """IPA phonemes of one English word (espeak label space, no stress marks)."""
    if espeak_binary() is None:
        raise G2PUnavailableError(
            "espeak-ng is not on PATH: the offline G2P needs the system package "
            "(GPLv3+, e.g. `apt install espeak-ng` or `brew install espeak-ng`) "
            "and the `phonemizer` wheel from services/capt-local/requirements.txt"
        )
    try:
        from phonemizer import phonemize
    except ImportError as error:
        raise G2PUnavailableError(
            "phonemizer is not installed: run "
            "`pip install -r services/capt-local/requirements.txt` for real audio"
        ) from error
    phones = phonemize(
        word.lower(),
        language=language,
        backend="espeak",
        strip=True,
        preserve_punctuation=False,
        with_stress=False,
        separator=_separator(),
    )
    return tuple(token for token in phones.strip().split(" ") if token)


class EspeakG2P:
    """Deterministic word-by-word G2P through espeak-ng."""

    def __init__(self, *, language: str = "en-us") -> None:
        self.language = language

    @staticmethod
    def available() -> tuple[bool, str | None]:
        """Whether the real G2P can run here, and the missing piece otherwise."""
        binary = espeak_binary()
        if binary is None:
            return False, "espeak-ng not found on PATH"
        try:
            import phonemizer  # noqa: F401
        except ImportError:
            return False, "phonemizer is not installed"
        return True, None

    def text_to_ipa(self, text: str) -> list[tuple[str, Sequence[str]]]:
        """Phonemize the expected text word by word; the assessment keeps the order."""
        return [
            (word, phonemize_word(word, self.language)) for word in tokenize_words(text)
        ]


def words_with_phonemes(text: str, g2p: EspeakG2P) -> Sequence[tuple[str, Sequence[str]]]:
    """Typed alias of :meth:`EspeakG2P.text_to_ipa` for the assessor."""
    return g2p.text_to_ipa(text)


__all__ = [
    "EspeakG2P",
    "G2PUnavailableError",
    "WORD_RE",
    "espeak_binary",
    "phonemize_word",
    "tokenize_words",
    "words_with_phonemes",
]
