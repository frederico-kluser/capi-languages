"""CAPT engines of the extension (ROADMAP T5.1, §3.4 step 6, §6.3).

The package separates the four concerns of an acoustic assessment:

* :mod:`app.ext.capt.azure` — the Azure Speech transport (short-audio REST by
  default, optional Speech SDK adapter), the pronunciation-assessment config,
  audio segmentation and the free-tier/usage accounting (T5.1);
* :mod:`app.ext.capt.normalize` — the provider payload → ``acoustic_evidence``
  normaliser (validated against the generated contract model);
* :mod:`app.ext.capt.taxonomy_map` — phoneme deviations → PB→EN taxonomy
  (``content/taxonomy/pb_en.yaml`` + ``keys.yaml``, read-only);
* :mod:`app.ext.capt.sync_takes` — the fast, synchronous take re-evaluation
  entry point that T6.1/T6.2 call.

The worker group of the audit track is :mod:`app.ext.capt.worker`
(``utterance.verbatim_ready`` → ``ep.utterances.azure_capt_json`` →
``utterance.capt_ready``).
"""
