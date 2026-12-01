#!/usr/bin/env python3
"""Lint the pedagogical content of ``content/`` (ROADMAP §7 T0.4, §4.2–§4.4).

The lint is the acceptance gate of T0.4. In order, it checks:

1. every content YAML validates against its JSON Schema (``content/schemas/content_*.json``);
2. ``content/taxonomy/pb_en.yaml`` covers *exactly* the eight keys of the canonical
   ``content/taxonomy/keys.yaml`` and repeats their ``detect`` and ``activities``;
3. the activity -> strand map used by every file matches ``keys.yaml`` and all nine
   canonical activities are reachable from the base content;
4. every entry carries a non-empty ``source`` citing a Part III section (K1/K2);
5. the editorial minimums and the protocol invariants of ROADMAP §7 T0.4
   (>= 5 examples per key, >= 40 minimal pairs, >= 20 scenarios, >= 6 personas,
   4/3/2 and 3/2/1 timings, 60–90 s passages, 5–8 repetitions, 60 min in 25/25/25/25).

Exit code 0 = all good, 1 = at least one problem (printed as ``FAIL`` lines).

Run with ``.venv\\Scripts\\python.exe scripts\\lint_content.py``.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = ROOT / "content" / "schemas"

PB_EN = "content/taxonomy/pb_en.yaml"
FOUR_THREE_TWO = "content/protocols/four_three_two.yaml"
SHADOWING = "content/protocols/shadowing.yaml"
DAILY_PLAN = "content/protocols/daily_plan.yaml"
MINIMAL_PAIRS = "content/drills/minimal_pairs_pb.yaml"
PRAGMATICS = "content/scenarios/pragmatics.yaml"
PERSONAS = "content/personas.yaml"
KEYS = "content/taxonomy/keys.yaml"

# (YAML file, JSON Schema file, short label used in the OK lines)
DOCUMENTS: tuple[tuple[str, str, str], ...] = (
    (PB_EN, "content_pb_en.json", "taxonomy content"),
    (FOUR_THREE_TWO, "content_protocol.json", "4/3/2 protocol"),
    (SHADOWING, "content_protocol.json", "shadowing protocol"),
    (DAILY_PLAN, "content_protocol.json", "daily plan"),
    (MINIMAL_PAIRS, "content_minimal_pairs.json", "minimal pairs"),
    (PRAGMATICS, "content_pragmatics.json", "pragmatics scenarios"),
    (PERSONAS, "content_personas.json", "friction personas"),
)

SPEECH_ACTS = (
    "refuse_deadline",
    "disagree_politely",
    "negotiate_scope",
    "give_negative_feedback",
    "calibrated_hedging",
    "take_hold_turn",
)

REQUIRED_PERSONAS = (
    "sceptical_director",
    "busy_client",
    "technical_interviewer",
    "impatient_colleague",
    "confused_stakeholder",
    "toastmasters_evaluator",
)

PAIR_FAMILIES = ("i_ih", "e_ae", "u_uh", "coda_epenthesis", "palatalization")
VOWEL_FAMILIES = ("i_ih", "e_ae", "u_uh")

CITATION = re.compile(r"^K[12] §[0-9]+(?:\.[0-9]+)?(?: .+)?$")
CITATION_SEPARATOR = re.compile(r"\s+·\s+")

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

Examples = list[str]


def _fail(problems: Examples, message: str) -> None:
    problems.append(message)


def _load_yaml(relative: str, problems: Examples) -> dict[str, Any] | None:
    path = ROOT / relative
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        _fail(problems, f"{relative}: cannot read YAML ({error})")
        return None
    if not isinstance(raw, dict):
        _fail(problems, f"{relative}: top level must be a YAML mapping")
        return None
    return raw


def _validate_schema(
    relative: str, schema_name: str, data: dict[str, Any], problems: Examples
) -> None:
    schema_path = SCHEMA_DIR / schema_name
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        _fail(problems, f"{schema_path.name}: cannot read schema ({error})")
        return
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as error:
        _fail(problems, f"{schema_path.name}: invalid schema ({error.message})")
        return
    validator = Draft202012Validator(schema)
    for error in sorted(validator.iter_errors(data), key=lambda item: list(item.path)):
        location = ".".join(str(part) for part in error.path) or "<root>"
        _fail(problems, f"{relative} at {location}: {error.message}")


def _dicts(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _as_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _is_citation(value: str) -> bool:
    parts = [part for part in CITATION_SEPARATOR.split(value.strip()) if part]
    return bool(parts) and all(CITATION.match(part.strip()) for part in parts)


def _check_sources(node: Any, location: str, problems: Examples) -> None:
    """Walk the document and require every ``source``/``sources`` to cite K1/K2."""
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{location}.{key}"
            if key in {"source", "sources"}:
                _check_citation_value(value, child, problems)
            else:
                _check_sources(value, child, problems)
    elif isinstance(node, list):
        for index, item in enumerate(node):
            _check_sources(item, f"{location}[{index}]", problems)


def _check_citation_value(value: Any, location: str, problems: Examples) -> None:
    if isinstance(value, str):
        if not value.strip():
            _fail(problems, f"{location}: empty source")
        elif not _is_citation(value):
            _fail(problems, f"{location}: source must cite K1/K2 with a section, got {value!r}")
        return
    if isinstance(value, list):
        if not value:
            _fail(problems, f"{location}: empty sources list")
        for index, item in enumerate(value):
            _check_citation_value(item, f"{location}[{index}]", problems)
        return
    _fail(problems, f"{location}: source must be a string or a list of strings")


def _check_entry_source(entry: dict[str, Any], location: str, problems: Examples) -> None:
    source = entry.get("source")
    if not isinstance(source, str) or not source.strip():
        _fail(problems, f"{location}: entry has no non-empty 'source'")


def _check_pb_en(data: dict[str, Any], canonical: dict[str, Any], problems: Examples) -> int:
    taxonomy = data.get("taxonomy") or {}
    canonical_keys = canonical.get("taxonomy") or {}
    if not isinstance(taxonomy, dict) or not isinstance(canonical_keys, dict):
        _fail(problems, f"{PB_EN}: taxonomy must be a mapping")
        return 0

    missing = sorted(set(canonical_keys) - set(taxonomy))
    extra = sorted(set(taxonomy) - set(canonical_keys))
    if missing or extra:
        _fail(
            problems,
            f"{PB_EN}: taxonomy keys must match content/taxonomy/keys.yaml exactly "
            f"(missing={missing}, extra={extra})",
        )

    examples_total = 0
    seen_pattern_keys: dict[str, str] = {}
    for key in sorted(set(taxonomy) & set(canonical_keys)):
        entry = taxonomy[key]
        if not isinstance(entry, dict):
            _fail(problems, f"{PB_EN}: taxonomy.{key} must be a mapping")
            continue
        reference = canonical_keys[key]
        where = f"{PB_EN}: taxonomy.{key}"
        if entry.get("detect") != reference.get("detect"):
            _fail(
                problems,
                f"{where}: detect={entry.get('detect')!r} but keys.yaml says {reference.get('detect')!r}",
            )
        if list(entry.get("activities") or []) != list(reference.get("activities") or []):
            _fail(
                problems,
                f"{where}: activities={entry.get('activities')!r} but keys.yaml says "
                f"{reference.get('activities')!r}",
            )
        examples = _dicts(entry.get("examples"))
        examples_total += len(examples)
        if len(examples) < 5:
            _fail(problems, f"{where}: needs at least 5 wrong -> right examples, has {len(examples)}")
        for index, example in enumerate(examples):
            if example.get("wrong") == example.get("right"):
                _fail(problems, f"{where}: examples[{index}] has identical wrong/right sentences")
        for pattern_key in entry.get("pattern_keys") or []:
            if pattern_key in seen_pattern_keys:
                _fail(
                    problems,
                    f"{where}: pattern_key {pattern_key!r} is already used by "
                    f"{seen_pattern_keys[pattern_key]}",
                )
            else:
                seen_pattern_keys[pattern_key] = where
        if not str(entry.get("tip_pt") or "").strip():
            _fail(problems, f"{where}: empty tip_pt")
        _check_entry_source(entry, where, problems)
        _check_sources(entry, where, problems)
    return examples_total


def _check_four_three_two(data: dict[str, Any], canonical: dict[str, Any], problems: Examples) -> None:
    where = FOUR_THREE_TWO
    if data.get("activity") != "four_three_two" or data.get("strand") != "fluency":
        _fail(problems, f"{where}: activity/strand must be four_three_two/fluency")
    modes = data.get("modes") or {}
    if not isinstance(modes, dict):
        _fail(problems, f"{where}: modes must be a mapping")
        modes = {}
    for mode_id, expected_minutes in (("full", [4, 3, 2]), ("short", [3, 2, 1])):
        mode = modes.get(mode_id)
        if not isinstance(mode, dict):
            _fail(problems, f"{where}: missing mode {mode_id!r}")
            continue
        rounds = _dicts(mode.get("rounds"))
        actual = [_as_int(round_.get("minutes")) for round_ in rounds]
        if actual != expected_minutes:
            _fail(problems, f"{where}: mode {mode_id!r} must run {expected_minutes}, got {actual}")
        for round_ in rounds:
            minutes = _as_int(round_.get("minutes")) or 0
            if _as_int(round_.get("seconds")) != minutes * 60:
                _fail(
                    problems,
                    f"{where}: mode {mode_id!r} round {round_.get('round')!r} seconds must be "
                    f"{minutes * 60}",
                )
        _check_entry_source(mode, f"{where}: modes.{mode_id}", problems)

    chunks = data.get("pre_chunks") or {}
    low, high = _as_int(chunks.get("min")), _as_int(chunks.get("max"))
    if low is None or high is None or not (3 <= low <= high <= 5):
        _fail(problems, f"{where}: pre_chunks must be 3..5, got min={low} max={high}")
    if len(_dicts(chunks.get("examples"))) < 3 and len(chunks.get("examples") or []) < 3:
        _fail(problems, f"{where}: pre_chunks needs at least 3 example chunks")
    _check_entry_source(chunks, f"{where}: pre_chunks", problems)

    corrections = data.get("corrections") or {}
    maximum = _as_int(corrections.get("max"))
    if maximum is None or not 2 <= maximum <= 3:
        _fail(problems, f"{where}: corrections.max must be 2..3 (ROADMAP §7 T0.4), got {maximum}")
    if corrections.get("kind") != "prompt":
        _fail(problems, f"{where}: corrections.kind must be 'prompt' (K1 §1 feedback)")
    if corrections.get("between_rounds") != [1, 2]:
        _fail(problems, f"{where}: corrections must sit between rounds 1 and 2")
    _check_entry_source(corrections, f"{where}: corrections", problems)

    interleaving = data.get("interleaving") or {}
    if interleaving.get("enabled") is not True:
        _fail(problems, f"{where}: interleaving.enabled must be true")
    _check_entry_source(interleaving, f"{where}: interleaving", problems)

    assessment = data.get("self_assessment") or {}
    criteria = _dicts(assessment.get("criteria"))
    if len(criteria) < 3:
        _fail(problems, f"{where}: self_assessment needs at least 3 criteria, has {len(criteria)}")
    for index, criterion in enumerate(criteria):
        if not str(criterion.get("anchor_low_pt") or "").strip():
            _fail(problems, f"{where}: self_assessment.criteria[{index}] has no low anchor")
        _check_entry_source(criterion, f"{where}: self_assessment.criteria[{index}]", problems)
    _check_entry_source(assessment, f"{where}: self_assessment", problems)

    for index, step in enumerate(_dicts(data.get("steps"))):
        _check_entry_source(step, f"{where}: steps[{index}]", problems)
    for index, constraint in enumerate(_dicts(data.get("constraints"))):
        _check_entry_source(constraint, f"{where}: constraints[{index}]", problems)
    for index, rule in enumerate(_dicts(data.get("stop_rules"))):
        _check_entry_source(rule, f"{where}: stop_rules[{index}]", problems)
    _check_sources(data, where, problems)


def _check_shadowing(data: dict[str, Any], problems: Examples) -> None:
    where = SHADOWING
    if data.get("activity") != "shadowing" or data.get("strand") != "study":
        _fail(problems, f"{where}: activity/strand must be shadowing/study")
    passage = data.get("passage") or {}
    low, high = _as_int(passage.get("seconds_min")), _as_int(passage.get("seconds_max"))
    if low is None or high is None or not (60 <= low <= high <= 90):
        _fail(problems, f"{where}: passage must be 60–90 s, got {low}–{high}")
    if passage.get("comprehension_first") is not True:
        _fail(problems, f"{where}: passage.comprehension_first must be true")

    repetitions = data.get("repetitions") or {}
    low, high = _as_int(repetitions.get("min")), _as_int(repetitions.get("max"))
    if low is None or high is None or not (5 <= low <= high <= 8):
        _fail(problems, f"{where}: repetitions must be 5..8, got {low}..{high}")

    session = data.get("session") or {}
    minutes_low = _as_int(session.get("minutes_min"))
    minutes_high = _as_int(session.get("minutes_max"))
    if minutes_low is None or minutes_high is None or not (10 <= minutes_low <= minutes_high <= 15):
        _fail(problems, f"{where}: session must be 10–15 min, got {minutes_low}–{minutes_high}")

    recording = data.get("recording") or {}
    if recording.get("record_last_take") is not True:
        _fail(problems, f"{where}: recording.record_last_take must be true")

    steps = _dicts(data.get("steps"))
    total = sum(_as_int(step.get("minutes")) or 0 for step in steps)
    if minutes_low is not None and minutes_high is not None and not minutes_low <= total <= minutes_high:
        _fail(problems, f"{where}: steps add up to {total} min, outside the {minutes_low}–{minutes_high} min session")

    for section in ("passage", "repetitions", "session", "recording", "feedback", "fade_out"):
        _check_entry_source(_dicts(data.get(section))[0] if _dicts(data.get(section)) else {},
                            f"{where}: {section}", problems)
    for index, step in enumerate(steps):
        _check_entry_source(step, f"{where}: steps[{index}]", problems)
    _check_sources(data, where, problems)


def _parse_window(value: Any) -> tuple[int, int] | None:
    """Parse a ``MM:SS–MM:SS`` block window into (start_minute, end_minute)."""
    if not isinstance(value, str) or "–" not in value:
        return None
    start_text, end_text = value.split("–", maxsplit=1)
    digits = [start_text[:2], start_text[3:], end_text[:2], end_text[3:]]
    if not all(part.isdigit() for part in digits) or digits[1] != "00" or digits[3] != "00":
        return None
    return int(digits[0]), int(digits[2])


def _check_daily_plan(data: dict[str, Any], canonical: dict[str, Any], problems: Examples) -> None:
    where = DAILY_PLAN
    total = _as_int(data.get("total_minutes"))
    if total != 60:
        _fail(problems, f"{where}: total_minutes must be 60, got {total}")
    blocks = _dicts(data.get("blocks"))
    if len(blocks) != 4:
        _fail(problems, f"{where}: the Four Strands need 4 blocks, got {len(blocks)}")
    canonical_activities = canonical.get("activities") or {}
    running = 0
    expected_start = 0
    strands: list[str] = []
    for index, block in enumerate(blocks):
        label = f"{where}: blocks[{index}] ({block.get('id')})"
        minutes = _as_int(block.get("minutes"))
        if minutes != 15:
            _fail(problems, f"{label}: each block must be 15 min (25% of 60), got {minutes}")
        else:
            running += minutes
        if block.get("share") != 0.25:
            _fail(problems, f"{label}: share must be 0.25, got {block.get('share')!r}")
        strand = block.get("strand")
        if isinstance(strand, str):
            strands.append(strand)
        window = _parse_window(block.get("window"))
        if window is None:
            _fail(problems, f"{label}: window must look like '00:00–15:00'")
        else:
            if window[0] != expected_start:
                _fail(problems, f"{label}: window does not start where the previous block ended")
            expected_start = window[1]
        slots = _dicts(block.get("slots"))
        if not slots:
            _fail(problems, f"{label}: no activity slot")
        slot_total = 0
        for slot_index, slot in enumerate(slots):
            slot_minutes = _as_int(slot.get("minutes")) or 0
            slot_total += slot_minutes
            _check_activity(slot.get("activity"), strand, canonical_activities,
                            f"{label}.slots[{slot_index}]", problems)
            _check_entry_source(slot, f"{label}.slots[{slot_index}]", problems)
        if slot_total != minutes:
            _fail(problems, f"{label}: slots add up to {slot_total} min, block has {minutes}")
        for alternate_index, alternate in enumerate(_dicts(block.get("alternates"))):
            _check_activity(alternate.get("activity"), strand, canonical_activities,
                            f"{label}.alternates[{alternate_index}]", problems)
            _check_entry_source(alternate, f"{label}.alternates[{alternate_index}]", problems)
        _check_entry_source(block, label, problems)
    if running != total:
        _fail(problems, f"{where}: blocks add up to {running} min, total_minutes is {total}")
    if expected_start != total:
        _fail(problems, f"{where}: the last block ends at minute {expected_start}, not {total}")
    if sorted(strands) != sorted(["input", "study", "fluency", "output"]):
        _fail(problems, f"{where}: strands must be exactly the Four Strands, got {strands}")

    covered: list[str] = []
    for entry in _dicts(data.get("weekly_pattern")):
        days = entry.get("days") or []
        if not isinstance(days, list):
            _fail(problems, f"{where}: weekly_pattern.days must be a list")
            days = []
        covered.extend(day for day in days if isinstance(day, str))
        _check_entry_source(entry, f"{where}: weekly_pattern", problems)
    if sorted(covered) != sorted(WEEKDAYS):
        _fail(problems, f"{where}: weekly_pattern must cover each weekday once, got {sorted(covered)}")
    for section in ("human_friction", "short_day"):
        entries = _dicts(data.get(section))
        _check_entry_source(entries[0] if entries else {}, f"{where}: {section}", problems)
    _check_sources(data, where, problems)


def _check_activity(
    activity: Any,
    strand: Any,
    canonical_activities: dict[str, Any],
    location: str,
    problems: Examples,
) -> None:
    if not isinstance(activity, str) or activity not in canonical_activities:
        _fail(problems, f"{location}: activity {activity!r} is not in content/taxonomy/keys.yaml")
        return
    expected = (canonical_activities[activity] or {}).get("strand")
    if strand != expected:
        _fail(problems, f"{location}: activity {activity!r} belongs to strand {expected!r}, not {strand!r}")


def _check_activity_map(
    documents: dict[str, dict[str, Any]], canonical: dict[str, Any], problems: Examples
) -> int:
    canonical_activities = canonical.get("activities") or {}
    if not isinstance(canonical_activities, dict) or not canonical_activities:
        _fail(problems, f"{KEYS}: no activities block")
        return 0
    used: dict[str, str] = {}
    # The taxonomy maps keys to activities, but "used" means reachable from an
    # operational file (protocol or plan), so a dropped slot/alternate is caught.
    for key, entry in ((documents.get(PB_EN) or {}).get("taxonomy") or {}).items():
        if not isinstance(entry, dict):
            continue
        for activity in entry.get("activities") or []:
            if activity not in canonical_activities:
                _fail(
                    problems,
                    f"{PB_EN}: taxonomy.{key} lists activity {activity!r}, which is not canonical",
                )
    for relative in (FOUR_THREE_TWO, SHADOWING):
        document = documents.get(relative) or {}
        activity = document.get("activity")
        strand = document.get("strand")
        _check_activity(activity, strand, canonical_activities, f"{relative}: activity/strand", problems)
        if isinstance(activity, str):
            used.setdefault(activity, f"{relative}: activity")
    for index, block in enumerate(_dicts((documents.get(DAILY_PLAN) or {}).get("blocks"))):
        for slot in _dicts(block.get("slots")):
            activity = slot.get("activity")
            if isinstance(activity, str):
                used.setdefault(activity, f"{DAILY_PLAN}: blocks[{index}].slots")
        for alternate in _dicts(block.get("alternates")):
            activity = alternate.get("activity")
            if isinstance(activity, str):
                used.setdefault(activity, f"{DAILY_PLAN}: blocks[{index}].alternates")
    for activity, location in sorted(used.items()):
        if activity not in canonical_activities:
            _fail(problems, f"{location}: activity {activity!r} is not canonical")
    unused = sorted(set(canonical_activities) - set(used))
    if unused:
        _fail(problems, f"activity map: canonical activities never used by the base content: {unused}")
    return len(canonical_activities)


def _check_cross_file(
    documents: dict[str, dict[str, Any]], problems: Examples
) -> None:
    four = documents.get(FOUR_THREE_TWO) or {}
    shadow = documents.get(SHADOWING) or {}
    daily = documents.get(DAILY_PLAN) or {}
    for block in _dicts(daily.get("blocks")):
        for slot in _dicts(block.get("slots")):
            activity = slot.get("activity")
            minutes = _as_int(slot.get("minutes")) or 0
            if activity == "four_three_two":
                steps_total = sum(_as_int(step.get("minutes")) or 0 for step in _dicts(four.get("steps")))
                if steps_total != minutes:
                    _fail(
                        problems,
                        f"{DAILY_PLAN}: the 4/3/2 slot is {minutes} min but {FOUR_THREE_TWO} "
                        f"steps add up to {steps_total} min",
                    )
            if activity == "shadowing":
                session = shadow.get("session") or {}
                low = _as_int(session.get("minutes_min"))
                high = _as_int(session.get("minutes_max"))
                if low is not None and high is not None and not low <= minutes <= high:
                    _fail(
                        problems,
                        f"{DAILY_PLAN}: the shadowing slot is {minutes} min, outside the "
                        f"{low}–{high} min session of {SHADOWING}",
                    )


def _check_minimal_pairs(
    data: dict[str, Any], pb_en: dict[str, Any], problems: Examples
) -> tuple[int, int]:
    where = MINIMAL_PAIRS
    taxonomy = (pb_en.get("taxonomy") or {}) if isinstance(pb_en, dict) else {}
    categories = _dicts(data.get("categories"))
    families = [category.get("id") for category in categories]
    if sorted(families) != sorted(PAIR_FAMILIES):
        _fail(problems, f"{where}: families must be exactly {list(PAIR_FAMILIES)}, got {families}")
    pair_total = 0
    seen_ids: set[str] = set()
    for index, category in enumerate(categories):
        family = category.get("id")
        label = f"{where}: categories[{index}] ({family})"
        if category.get("taxonomy") not in taxonomy:
            _fail(problems, f"{label}: taxonomy {category.get('taxonomy')!r} is not in {PB_EN}")
        pairs = _dicts(category.get("pairs"))
        if not pairs:
            _fail(problems, f"{label}: no pairs")
        pair_total += len(pairs)
        expected_kind = "vowel_contrast" if family in VOWEL_FAMILIES else "trap_form"
        for pair_index, pair in enumerate(pairs):
            pair_label = f"{label}.pairs[{pair_index}] ({pair.get('id')})"
            pair_id = pair.get("id")
            if pair_id in seen_ids:
                _fail(problems, f"{pair_label}: duplicate pair id")
            seen_ids.add(pair_id)
            if pair.get("kind") != expected_kind:
                _fail(problems, f"{pair_label}: kind must be {expected_kind!r} for family {family!r}")
            first = pair.get("a") or {}
            second = pair.get("b") or {}
            if not str(first.get("ipa") or "").startswith("/"):
                _fail(problems, f"{pair_label}: a.ipa must be a phonemic transcription in /slashes/")
            mark = "[" if expected_kind == "trap_form" else "/"
            if not str(second.get("ipa") or "").startswith(mark):
                _fail(problems, f"{pair_label}: b.ipa must start with {mark!r}")
            words = [str(first.get("word") or "").lower(), str(second.get("word") or "").lower()]
            sentence = str(pair.get("sentence") or "").lower()
            if not any(word and word in sentence for word in words):
                _fail(problems, f"{pair_label}: the example sentence does not contain either word")
            _check_entry_source(pair, pair_label, problems)
        _check_entry_source(category, label, problems)
    if pair_total < 40:
        _fail(problems, f"{where}: needs at least 40 minimal pairs, has {pair_total}")
    drill = _dicts(data.get("drill_design"))
    _check_entry_source(drill[0] if drill else {}, f"{where}: drill_design", problems)
    _check_sources(data, where, problems)
    return pair_total, len(categories)


def _check_pragmatics(
    data: dict[str, Any], personas_document: dict[str, Any], problems: Examples
) -> tuple[int, int]:
    where = PRAGMATICS
    declared = [act.get("id") for act in _dicts(data.get("speech_acts"))]
    missing = sorted(set(SPEECH_ACTS) - set(declared))
    extra = sorted(set(declared) - set(SPEECH_ACTS))
    if missing or extra:
        _fail(problems, f"{where}: speech acts must be exactly the six canonical ones "
                        f"(missing={missing}, extra={extra})")
    persona_ids = {
        persona.get("id") for persona in _dicts(personas_document.get("personas"))
    }
    scenarios = _dicts(data.get("scenarios"))
    if len(scenarios) < 20:
        _fail(problems, f"{where}: needs at least 20 scenarios, has {len(scenarios)}")
    per_act: dict[str, int] = dict.fromkeys(SPEECH_ACTS, 0)
    used_personas: set[str] = set()
    seen_ids: set[str] = set()
    for index, scenario in enumerate(scenarios):
        label = f"{where}: scenarios[{index}] ({scenario.get('id')})"
        scenario_id = scenario.get("id")
        if scenario_id in seen_ids:
            _fail(problems, f"{label}: duplicate scenario id")
        seen_ids.add(scenario_id)
        act = scenario.get("speech_act")
        if act not in per_act:
            _fail(problems, f"{label}: unknown speech act {act!r}")
        else:
            per_act[act] += 1
        persona = scenario.get("persona")
        if persona not in persona_ids:
            _fail(problems, f"{label}: persona {persona!r} does not exist in {PERSONAS}")
        else:
            used_personas.add(persona)
        if len(_dicts(scenario.get("chunks"))) < 3:
            _fail(problems, f"{label}: needs at least 3 useful chunks")
        if len(_dicts(scenario.get("success_criteria"))) < 2:
            _fail(problems, f"{label}: needs at least 2 observable success criteria")
        _check_entry_source(scenario, label, problems)
    for act in SPEECH_ACTS:
        if per_act[act] < 3:
            _fail(problems, f"{where}: speech act {act!r} has only {per_act[act]} scenarios (need >= 3)")
    unused = sorted(str(persona) for persona in persona_ids - used_personas)
    if unused:
        _fail(problems, f"{where}: personas never used by a scenario: {unused}")
    for index, act in enumerate(_dicts(data.get("speech_acts"))):
        _check_entry_source(act, f"{where}: speech_acts[{index}]", problems)
    grading = _dicts(data.get("grading_rule"))
    _check_entry_source(grading[0] if grading else {}, f"{where}: grading_rule", problems)
    _check_sources(data, where, problems)
    return len(scenarios), len(per_act)


def _check_personas(data: dict[str, Any], problems: Examples) -> tuple[int, int]:
    where = PERSONAS
    personas = _dicts(data.get("personas"))
    if len(personas) < 6:
        _fail(problems, f"{where}: needs at least 6 friction personas, has {len(personas)}")
    ids = [persona.get("id") for persona in personas]
    if len(set(ids)) != len(ids):
        _fail(problems, f"{where}: duplicate persona ids")
    missing = sorted(set(REQUIRED_PERSONAS) - set(ids))
    if missing:
        _fail(problems, f"{where}: missing required friction personas: {missing}")
    for index, persona in enumerate(personas):
        label = f"{where}: personas[{index}] ({persona.get('id')})"
        if len(persona.get("behavior_rules") or []) < 3:
            _fail(problems, f"{label}: needs at least 3 behavior rules")
        if not persona.get("never"):
            _fail(problems, f"{label}: needs at least one forbidden behavior")
        acts = persona.get("target_acts") or []
        unknown = sorted(set(acts) - set(SPEECH_ACTS))
        if unknown:
            _fail(problems, f"{label}: unknown speech acts in target_acts: {unknown}")
        sentences = _as_int(persona.get("max_reply_sentences"))
        if sentences is None or not 1 <= sentences <= 3:
            _fail(problems, f"{label}: max_reply_sentences must be 1..3 (anti-sycophancy rule)")
        _check_entry_source(persona, label, problems)
    rules = _dicts(data.get("global_rules"))
    rule_ids = [rule.get("id") for rule in rules]
    if "no_praise" not in rule_ids:
        _fail(problems, f"{where}: global_rules must include the 'no_praise' anti-sycophancy rule")
    for index, rule in enumerate(rules):
        _check_entry_source(rule, f"{where}: global_rules[{index}]", problems)
    _check_sources(data, where, problems)
    return len(personas), len(rules)


def _report(problems: Examples) -> int:
    for problem in problems:
        print(f"FAIL  {problem}", file=sys.stderr)
    return 1


def main() -> int:
    problems: Examples = []
    documents: dict[str, dict[str, Any]] = {}
    for relative, schema_name, _label in DOCUMENTS:
        data = _load_yaml(relative, problems)
        if data is None:
            continue
        documents[relative] = data
        _validate_schema(relative, schema_name, data, problems)
    if problems:
        print("FAIL  structural checks skipped: fix the schema errors above first", file=sys.stderr)
        return _report(problems)

    print(f"OK    schemas: {len(documents)} YAML files validate against content/schemas/*.json")

    canonical = _load_yaml(KEYS, problems)
    if canonical is None or problems:
        return _report(problems)

    before = len(problems)
    examples_total = _check_pb_en(documents[PB_EN], canonical, problems)
    keys_total = len(documents[PB_EN].get("taxonomy") or {})
    if len(problems) == before:
        print(
            f"OK    {PB_EN}: {keys_total} keys match content/taxonomy/keys.yaml, "
            f"{examples_total} wrong -> right examples"
        )

    before = len(problems)
    _check_four_three_two(documents[FOUR_THREE_TWO], canonical, problems)
    _check_shadowing(documents[SHADOWING], problems)
    _check_daily_plan(documents[DAILY_PLAN], canonical, problems)
    _check_cross_file(documents, problems)
    if len(problems) == before:
        print(
            "OK    protocols: 4/3/2 (4-3-2 and 3-2-1), shadowing (60–90 s, 5–8 reps, "
            "10–15 min, last take recorded), daily plan 4 x 15 min = 60 min"
        )

    before = len(problems)
    pair_total, category_total = _check_minimal_pairs(
        documents[MINIMAL_PAIRS], documents[PB_EN], problems
    )
    if len(problems) == before:
        print(f"OK    {MINIMAL_PAIRS}: {pair_total} pairs in {category_total} families")

    before = len(problems)
    scenario_total, act_total = _check_pragmatics(documents[PRAGMATICS], documents[PERSONAS], problems)
    if len(problems) == before:
        print(f"OK    {PRAGMATICS}: {scenario_total} scenarios in {act_total} speech acts")

    before = len(problems)
    persona_total, rule_total = _check_personas(documents[PERSONAS], problems)
    if len(problems) == before:
        print(f"OK    {PERSONAS}: {persona_total} friction personas, {rule_total} global rules")

    before = len(problems)
    activity_total = _check_activity_map(documents, canonical, problems)
    if len(problems) == before:
        print(f"OK    activity -> strand map: all {activity_total} canonical activities match keys.yaml")

    before = len(problems)
    for relative, document in documents.items():
        _check_sources(document, relative, problems)
    if len(problems) == before:
        print("OK    sources: every entry cites a K1/K2 section")

    if problems:
        return _report(problems)
    print("OK    content lint: all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
