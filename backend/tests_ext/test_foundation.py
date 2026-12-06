"""Contract tests for the foundation: ROADMAP sync, schema, events, config."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from sqlalchemy import text

from app.ext.core import config as ext_config
from app.ext.db.models import ExtBase
from app.ext.events.bus import EventBus, UnknownEventError

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Mirrors ``CANONICAL_RE`` of ``scripts/roadmap_sync.py``: a marker counts only as
#: a whole line, so the inline mentions of the syntax in ROADMAP §3.8 are ignored.
CANONICAL_MARKER_RE = re.compile(r"^<!-- canonical: (?P<path>\S+) -->$", re.MULTILINE)


def canonical_yaml_block(path: str) -> dict:
    """Load the YAML block that follows the ``<!-- canonical: path -->`` marker."""
    roadmap = (REPO_ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    lines = roadmap.splitlines()
    start = lines.index(f"<!-- canonical: {path} -->") + 1
    assert lines[start].startswith("```"), lines[start]
    end = start + 1
    while not lines[end].startswith("```"):
        end += 1
    return yaml.safe_load("\n".join(lines[start + 1 : end]))


def test_roadmap_sync_check_passes() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/roadmap_sync.py", "--check"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "canonical files in sync" in result.stdout


def test_roadmap_sync_lists_every_generated_artifact() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/roadmap_sync.py", "--list"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    manifest = json.loads(result.stdout)
    paths = {entry["path"] for entry in manifest["generated"]}

    # ROADMAP is the single source of truth (§3.8): every canonical marker must map
    # to exactly one generated artifact, so a new canonical block never needs this
    # test edited again — the marker itself is the expectation.
    roadmap = (REPO_ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    markers = set(CANONICAL_MARKER_RE.findall(roadmap))
    assert len(paths) == len(markers)
    assert paths == markers, sorted(paths ^ markers)

    assert "packages/contracts/sql/ep_schema.sql" in paths
    assert "config/providers.yaml" in paths
    assert "config/flags.yaml" in paths
    assert "packages/contracts/events.yaml" in paths
    assert "content/prompts/tutor_core.txt" in paths


async def test_ep_schema_has_the_seventeen_tables(engine) -> None:
    async with engine.connect() as connection:
        rows = await connection.execute(
            text("SELECT name FROM ep.sqlite_master WHERE type = 'table' ORDER BY name")
        )
        tables = {row[0] for row in rows}
    expected = {
        "activities",
        "cefr_snapshots",
        "daily_plans",
        "error_nodes",
        "fsrs_parameters",
        "provider_credentials",
        "provider_usage",
        "session_insights",
        "spoken_cards",
        "spoken_review_logs",
        "utterances",
        "voice_sessions",
        "word_distractors",
        "word_game_answers",
        "word_game_sessions",
        "word_review_logs",
        "words",
    }
    assert tables == expected
    assert len(ExtBase.metadata.tables) == 17


async def test_schema_matches_the_canonical_column_list(engine) -> None:
    async with engine.connect() as connection:
        rows = await connection.execute(text("PRAGMA ep.table_info(spoken_cards)"))
        columns = {row[1] for row in rows}
    canonical = {
        "id",
        "user_id",
        "error_node_id",
        "source",
        "source_session_id",
        "prompt_cue",
        "target_sentence",
        "register_casual",
        "register_native",
        "register_formal",
        "target_ipa",
        "reference_audio_url",
        "pb_trap_tip",
        "tags",
        "status",
        "fsrs_state_json",
        "due_at",
        "desired_retention",
        "anki_note_id",
        "created_at",
    }
    assert columns == canonical


def test_event_catalog_matches_contract() -> None:
    catalog = EventBus.memory().catalog
    events = catalog.events
    canonical = canonical_yaml_block("packages/contracts/events.yaml")["events"]
    assert set(events) == set(canonical)
    assert "utterance.recorded" in events
    assert catalog.consumers("utterance.recorded")[0] == "verbatim"
    assert events["cefr.audit"].producers == ("scheduler 1st 04:00 America/Sao_Paulo",)
    assert events["cefr.audit"].consumers == ("cefr_audit",)
    with pytest.raises(UnknownEventError):
        catalog.get("session.started")


async def test_publish_is_idempotent_and_consumable(bus: EventBus) -> None:
    first = await bus.publish(
        "utterance.recorded", "utt-1", {"utterance_id": "utt-1", "session_id": "s1"}
    )
    second = await bus.publish(
        "utterance.recorded", "utt-1", {"utterance_id": "utt-1", "session_id": "s1"}
    )
    assert first.startswith("duplicate:") is False
    assert second.startswith("duplicate:")

    seen = []

    async def handler(envelope) -> None:
        seen.append(envelope)

    handled = await bus.consume(["utterance.recorded"], "verbatim", handler, block_ms=0)
    assert handled == 1
    assert seen[0].payload["utterance_id"] == "utt-1"


async def test_failing_handler_goes_to_dead_letter(bus: EventBus) -> None:
    await bus.publish("card.created", "card-1", {"card_id": "card-1"})

    async def handler(_envelope) -> None:
        raise RuntimeError("provider down")

    for _ in range(bus.max_attempts):
        await bus.consume(["card.created"], "tts", handler, block_ms=0)
    dead = await bus.backend.read("ep:dlq", "test", "reader", count=10, block_ms=0)
    assert len(dead) == 1
    assert "provider down" in dead[0][1]["error"]


def test_generated_configs_load() -> None:
    providers = ext_config.providers()
    assert providers["profiles"]["voice_fast"]["provider"] == "openrouter"
    assert "forbidden_models" in providers
    flags = ext_config.flags()
    assert flags["active_profile"] in {"lite", "elite", "ultra"}
    assert flags["srs"]["desired_retention"] == 0.90
    assert set(ext_config.taxonomy_keys()["taxonomy"]) == {
        "pb_epenthesis",
        "pb_palatalization",
        "vowel_collapse",
        "stress_timing",
        "pro_drop_syntax",
        "passive_overlap",
        "collocation_gap",
        "pragmatic_hedging",
    }
    assert "SELF-REPAIR PROMPT" in ext_config.read_prompt("tutor_core.txt")


async def test_ext_routers_are_mounted() -> None:
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.ext.api import mount_ext

    application = FastAPI()
    mount_ext(application)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        public = await client.get("/api/ext/health")
        assert public.status_code == 200
        assert public.json()["profile"] in {"lite", "elite", "ultra"}
        guarded = await client.get("/internal/health")
        assert guarded.status_code == 401
        authorised = await client.get(
            "/internal/health", headers={"X-Service-Token": "dev-service-token"}
        )
        assert authorised.status_code == 200
