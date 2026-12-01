#!/usr/bin/env python3
"""Validate the JSON Schemas of ``content/schemas`` and their examples (T1.1).

* every ``*.json`` in ``content/schemas`` must be a valid JSON Schema draft
  2020-12 document;
* every example in ``content/schemas/examples/<stem>.json`` (an object or a list
  of objects) must validate against its schema;
* a schema without at least one example fails, so the contract is always
  demonstrated by real data (T1.1 acceptance criteria).

Exit code 0 = all good, 1 = at least one problem (printed as ``FAIL`` lines).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = ROOT / "content" / "schemas"
EXAMPLE_DIR = SCHEMA_DIR / "examples"


def load(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise SystemExit(f"FAIL  {path.relative_to(ROOT)}: invalid JSON ({error})") from error


def iter_examples(path: Path) -> list[dict[str, object]]:
    data = load(path)
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        return [data]
    raise SystemExit(f"FAIL  {path.relative_to(ROOT)}: example must be an object or a list")


def main() -> int:
    problems: list[str] = []
    schemas = sorted(SCHEMA_DIR.glob("*.json"))
    if not schemas:
        print(f"FAIL  no schemas found in {SCHEMA_DIR}", file=sys.stderr)
        return 1

    for schema_path in schemas:
        name = schema_path.name
        schema = load(schema_path)
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as error:
            problems.append(f"{name}: invalid schema — {error.message}")
            continue
        validator = Draft202012Validator(schema)
        example_path = EXAMPLE_DIR / name
        if not example_path.is_file():
            problems.append(f"{name}: missing example at content/schemas/examples/{name}")
            continue
        for index, example in enumerate(iter_examples(example_path)):
            errors = sorted(validator.iter_errors(example), key=lambda error: list(error.path))
            for error in errors:
                location = ".".join(str(part) for part in error.path) or "<root>"
                problems.append(f"{name}[{index}] at {location}: {error.message}")

    if problems:
        for problem in problems:
            print(f"FAIL  {problem}", file=sys.stderr)
        return 1
    print(f"OK    {len(schemas)} schemas valid, every schema has a passing example")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
