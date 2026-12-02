"""Lazy wav2vec2 CTC inference of the offline CAPT service (ROADMAP T6.4).

The model is the donor's published default,
``facebook/wav2vec2-lv-60-espeak-cv-ft`` (Apache-2.0 weights, ~1.2 GB), loaded
with ``transformers`` on CPU.  Every heavy import happens **inside** ``load()``:
the module, the HTTP app and the whole offline suite import fine without torch,
and a missing wheel/weight is a :class:`ModelUnavailableError` naming what to
install — never a traceback at import time (same rule as the voice-engine SDKs).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import numpy as np

from capt_local.config import DEFAULT_MODEL_ID, DEFAULT_SAMPLE_RATE, Settings
from capt_local.errors import ModelUnavailableError

log = logging.getLogger(__name__)

#: Tokens that are not phonemes in the wav2vec2 label space.
SPECIAL_TOKENS = frozenset({"<pad>", "<s>", "</s>", "<unk>", "|"})


@dataclass(frozen=True, slots=True)
class PhonemeInference:
    """What one real-audio forward pass yields."""

    log_probs: np.ndarray  # [T, V] frame log-probabilities
    vocab: tuple[str, ...]  # index = token id
    blank_id: int
    frame_stride_sec: float


def _missing_dependencies() -> list[str]:
    import importlib.util

    missing: list[str] = []
    for name in ("torch", "transformers"):
        try:
            found = importlib.util.find_spec(name) is not None
        except ModuleNotFoundError:
            found = False
        if not found:
            missing.append(name)
    return missing


class Wav2Vec2Engine:
    """CTC phoneme inference over one float32 waveform (real weights required)."""

    model_id: str

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or Settings()
        self.model_id = self._settings.model_id or DEFAULT_MODEL_ID
        self._processor: Any = None
        self._model: Any = None
        self._device = self._settings.device
        self._vocab: tuple[str, ...] | None = None
        self._blank_id = 0

    # -- availability --------------------------------------------------------
    @staticmethod
    def available() -> tuple[bool, str | None]:
        """Whether the real engine can load here, and what is missing otherwise."""
        missing = _missing_dependencies()
        if missing:
            return False, "missing optional wheels: " + ", ".join(missing)
        return True, None

    # -- lazy loading --------------------------------------------------------
    def load(self) -> None:
        """Import torch/transformers and load the weights (first real request)."""
        if self._model is not None:
            return
        missing = _missing_dependencies()
        if missing:
            raise ModelUnavailableError(
                "offline CAPT needs the weights "
                f"{self.model_id} (Apache-2.0, ~1.2 GB) and the optional wheels "
                f"{', '.join(missing)}; install services/capt-local/requirements.txt "
                "and let the first request download the weights"
            )
        try:
            from transformers import AutoModelForCTC, AutoProcessor
        except ImportError as error:  # pragma: no cover - find_spec already checked
            raise ModelUnavailableError(f"transformers is not installed: {error}") from error

        cache_dir = self._settings.model_cache_dir or None
        log.info("loading phoneme model %s on %s", self.model_id, self._device)
        processor = AutoProcessor.from_pretrained(self.model_id, cache_dir=cache_dir)
        model = AutoModelForCTC.from_pretrained(self.model_id, cache_dir=cache_dir)
        model.eval()
        try:
            model.to(self._device)
        except (RuntimeError, ValueError) as error:  # device unavailable -> cpu
            log.warning("cannot move the model to %s (%s); using cpu", self._device, error)
            model.to("cpu")
            self._device = "cpu"

        tokenizer = processor.tokenizer
        size = int(tokenizer.vocab_size)
        self._vocab = tuple(str(token) for token in tokenizer.convert_ids_to_tokens(list(range(size))))
        self._blank_id = int(tokenizer.pad_token_id or 0)
        self._processor = processor
        self._model = model

    # -- inference -----------------------------------------------------------
    def infer(
        self, samples: np.ndarray, *, sample_rate: int = DEFAULT_SAMPLE_RATE
    ) -> PhonemeInference:
        """Frame log-probabilities of one waveform (real torch inference)."""
        self.load()
        import torch  # noqa: PLC0415 - lazy by design, the offline suite never gets here
        import torch.nn.functional as functional

        waveform = np.asarray(samples, dtype=np.float32)
        inputs = self._processor(waveform, sampling_rate=sample_rate, return_tensors="pt")
        values = inputs.input_values.to(self._device)
        with torch.no_grad():
            logits = self._model(values).logits  # [1, T, V]
            log_probs = functional.log_softmax(logits, dim=-1)
        matrix = log_probs.squeeze(0).detach().cpu().float().numpy()
        frame_count = int(matrix.shape[0])
        stride = float(len(waveform)) / float(sample_rate) / max(frame_count, 1)
        vocab = self._vocab
        if vocab is None:  # pragma: no cover - load() guarantees it
            raise ModelUnavailableError("the phoneme model did not expose a vocabulary")
        return PhonemeInference(
            log_probs=matrix,
            vocab=vocab,
            blank_id=self._blank_id,
            frame_stride_sec=stride,
        )


def greedy_decode(inference: PhonemeInference) -> list[str]:
    """Collapse the greedy argmax of the frame posteriors (debug/health aid)."""
    outputs: list[str] = []
    last: int | None = None
    for token_id in inference.log_probs.argmax(axis=-1).tolist():
        if token_id == last:
            continue
        last = token_id
        if token_id == inference.blank_id:
            continue
        token = inference.vocab[token_id] if token_id < len(inference.vocab) else ""
        if token and token not in SPECIAL_TOKENS:
            outputs.append(token)
    return outputs


__all__ = ["PhonemeInference", "SPECIAL_TOKENS", "Wav2Vec2Engine", "greedy_decode"]
