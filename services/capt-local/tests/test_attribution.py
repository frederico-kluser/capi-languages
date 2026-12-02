"""The MIT attribution of the transplanted SpeaKoach modules must survive edits."""

from __future__ import annotations

from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "capt_local"


def test_the_aligner_keeps_the_mit_attribution() -> None:
    header = (PACKAGE / "align.py").read_text(encoding="utf-8")[:2_000]
    assert "SpeaKoach" in header
    assert "MIT License" in header
    assert "5ce9aba82c19aa09a0a04e37e0366f837e4edd6d" in header
    assert "THIRD_PARTY_NOTICES.txt" in header


def test_the_gop_module_keeps_the_mit_attribution() -> None:
    header = (PACKAGE / "gop.py").read_text(encoding="utf-8")[:2_000]
    assert "SpeaKoach" in header
    assert "MIT License" in header
    assert "5ce9aba82c19aa09a0a04e37e0366f837e4edd6d" in header
    assert "Witt & Young" in header
