"""Prefix + tail assembly and the KV-cache invariant (ROADMAP T3.3, T2.1, A.2)."""

from __future__ import annotations

import hashlib

import pytest

from tests.fakes import PREFIX, make_context
from voice_engine.context import Message, ProviderRef, SessionContext, SessionFlags
from voice_engine.errors import ContextIntegrityError


def test_payload_is_parsed_into_a_context() -> None:
    payload = {
        "session_id": "abc",
        "user_id": 7,
        "kind": "roleplay",
        "engine": "cascade",
        "mode": "A",
        "persona": "busy_client",
        "scenario": "prag_refuse_01",
        "prefix": PREFIX,
        "prefix_sha256": hashlib.sha256(PREFIX.encode()).hexdigest(),
        "tail": "TAIL",
        "profile": {
            "mode": "A",
            "llm": {"profile": "voice_fast", "provider": "openrouter", "model": "m"},
            "stt": {"profile": "stt_stream", "provider": "deepgram", "model": "flux-general-en"},
            "tts": {"profile": "tts_reference", "provider": "cartesia", "model": "sonic-3.6"},
        },
        "flags": {"active_profile": "lite", "voice_profile": "voice_fast", "unknown_future": 1},
        "hidden_targets": [{"target_sentence": "x"}],
        "acoustic_evidence": '{"score": 58}',
    }
    context = SessionContext.from_payload(payload)

    assert context.session_id == "abc"
    assert context.mode == "A"
    assert context.profile.llm.model == "m"
    assert context.profile.stt.profile == "stt_stream"
    assert context.flags.active_profile == "lite"
    assert context.hidden_targets == ({"target_sentence": "x"},)
    assert context.verify_prefix() == payload["prefix_sha256"]


def test_missing_session_id_or_prefix_is_rejected() -> None:
    with pytest.raises(ContextIntegrityError, match="session_id"):
        SessionContext.from_payload({"prefix": "x"})
    with pytest.raises(ContextIntegrityError, match="prefix"):
        SessionContext.from_payload({"session_id": "abc"})


def test_verify_prefix_detects_a_changed_system_prompt() -> None:
    context = make_context()
    context.verify_prefix()  # consistent by construction

    tampered = make_context(prefix_sha256="0" * 64)
    with pytest.raises(ContextIntegrityError, match="static prefix changed"):
        tampered.verify_prefix()


def test_prefix_hash_is_stable_and_independent_of_the_tail() -> None:
    first = make_context()
    second = make_context(persona="procurement_lead", tail="other tail", kind="conversation")
    assert first.prefix_hash == second.prefix_hash
    assert first.prefix == second.prefix == PREFIX
    assert first.tail != second.tail


def test_messages_put_the_prefix_first_and_the_tail_last() -> None:
    context = make_context()
    history = [Message("user", "hello"), Message("assistant", "hi")]
    messages = context.messages(history)

    assert messages[0] == Message("system", PREFIX)
    # The tail is the last message and travels as a user turn, exactly like the
    # canonical assembler of app.ext.tutor.prompting.build_context.
    assert messages[-1] == Message("user", context.tail)
    assert [message.role for message in messages] == ["system", "user", "assistant", "user"]


def test_a_turn_puts_the_learner_line_between_prefix_and_tail() -> None:
    context = make_context()
    history = [Message("user", "earlier"), Message("assistant", "ok")]
    messages = context.turn_messages("  I need two weeks. ", history)

    assert messages[0].content == PREFIX
    assert messages[-1].content == context.tail
    assert messages[-2] == Message("user", "I need two weeks.")
    assert [message.content for message in messages[1:-2]] == ["earlier", "ok"]


def test_flags_tolerate_unknown_and_missing_keys() -> None:
    assert SessionFlags.from_payload(None).active_profile == ""
    flags = SessionFlags.from_payload({"active_profile": "elite", "future_flag": True})
    assert flags.active_profile == "elite"
    assert flags.session_audit_timeout_s == 90


def test_provider_ref_defaults_are_empty() -> None:
    assert ProviderRef.from_payload(None) == ProviderRef()
    assert ProviderRef.from_payload({"model": "x"}).model == "x"
