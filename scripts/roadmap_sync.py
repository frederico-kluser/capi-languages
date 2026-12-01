#!/usr/bin/env python3
"""Single-source-of-truth generator for english-project (ROADMAP §3.8, ADR-008).

The ROADMAP.md file is the only documentation of this project.  Every artifact that
must be authored as prose (SQL schema, provider config, feature flags, rubrics,
taxonomies, runtime prompts) lives inside a *canonical block* of the ROADMAP:

    <!-- canonical: config/providers.yaml -->
    ```yaml
    ...
    ```

A marker counts only when it is a whole line, starting at column 0, and the fenced
block starts on the next line.  Inline mentions of the syntax (like the ones in
ROADMAP §3.8) are ignored because they are not whole lines followed by a fence.

Commands
--------
    python scripts/roadmap_sync.py --write   # regenerate every canonical file
    python scripts/roadmap_sync.py --check   # fail if anything diverges (CI)
    python scripts/roadmap_sync.py --list    # print the manifest as JSON

``--check`` fails when:
  1. a generated file is missing or differs from its canonical block;
  2. a ``BEGIN/END`` marker pair is unbalanced (or a section is nested twice);
  3. a versioned ``.md`` exists outside ROADMAP.md and the upstream allowlist
     (``.github/md-allowlist.txt``, registered in ROADMAP §R2).

The script only uses the standard library so it can run before the venv exists.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROADMAP = ROOT / "ROADMAP.md"
ALLOWLIST = ROOT / ".github" / "md-allowlist.txt"

CANONICAL_RE = re.compile(r"^<!-- canonical: (?P<path>\S+) -->$")
BEGIN_RE = re.compile(r"^<!-- BEGIN:(?P<id>[A-Za-z0-9_.\-]+) -->$")
END_RE = re.compile(r"^<!-- END:(?P<id>[A-Za-z0-9_.\-]+) -->$")
FENCE_RE = re.compile(r"^```(?P<lang>[A-Za-z0-9_+.-]*)")

# Comment syntax for generated artifacts that accept comments.  Prompts (.txt) must
# stay byte-identical, so they never receive a header.
COMMENT_PREFIX = {
    ".yaml": "# ",
    ".yml": "# ",
    ".sql": "-- ",
    ".json": None,  # JSON has no comments; schemas are hand-authored, not generated
}

GENERATED_HEADER = (
    "GERADO DE ROADMAP.md — não edite; edite o ROADMAP e rode "
    "scripts/roadmap_sync.py --write"
)


class SyncError(RuntimeError):
    """Raised when the ROADMAP violates the single-source-of-truth contract."""


@dataclass(frozen=True)
class CanonicalBlock:
    path: str
    lang: str
    body: str
    line: int


def read_roadmap(path: Path = ROADMAP) -> list[str]:
    if not path.is_file():
        raise SyncError(f"ROADMAP.md not found at {path}")
    # newline="" keeps CRLF detection honest; we normalise to LF below.
    return path.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n")


def parse_canonical_blocks(lines: list[str]) -> list[CanonicalBlock]:
    """Extract every ``<!-- canonical: path -->`` block, in file order."""
    blocks: list[CanonicalBlock] = []
    seen: dict[str, int] = {}
    i = 0
    while i < len(lines):
        match = CANONICAL_RE.match(lines[i])
        if not match:
            i += 1
            continue
        path = match.group("path")
        marker_line = i + 1
        if path in seen:
            raise SyncError(
                f"duplicate canonical marker for {path!r} at ROADMAP.md:{marker_line} "
                f"(first was line {seen[path]})"
            )
        seen[path] = marker_line
        if i + 1 >= len(lines):
            raise SyncError(f"canonical marker at line {marker_line} has no fenced block")
        fence = FENCE_RE.match(lines[i + 1])
        if not fence:
            raise SyncError(
                f"canonical marker at line {marker_line} ({path}) must be followed by a "
                f"fenced code block, found: {lines[i + 1]!r}"
            )
        lang = fence.group("lang")
        body: list[str] = []
        j = i + 2
        while j < len(lines):
            if lines[j] == "```":
                break
            body.append(lines[j])
            j += 1
        if j >= len(lines):
            raise SyncError(f"unterminated code fence for {path} (line {marker_line})")
        blocks.append(
            CanonicalBlock(path=path, lang=lang, body="\n".join(body) + "\n", line=marker_line)
        )
        i = j + 1
    if not blocks:
        raise SyncError("no canonical blocks found; ROADMAP.md is empty or malformed")
    return blocks


def parse_sections(lines: list[str]) -> dict[str, tuple[int, int]]:
    """Validate and return ``id -> (begin_line, end_line)`` for living sections."""
    stack: list[tuple[str, int]] = []
    sections: dict[str, tuple[int, int]] = {}
    for index, line in enumerate(lines, start=1):
        begin = BEGIN_RE.match(line)
        if begin:
            section_id = begin.group("id")
            if stack:
                raise SyncError(
                    f"ROADMAP.md:{index}: BEGIN:{section_id} nested inside BEGIN:{stack[-1][0]}"
                )
            if section_id in sections:
                raise SyncError(f"ROADMAP.md:{index}: duplicate section BEGIN:{section_id}")
            stack.append((section_id, index))
            continue
        end = END_RE.match(line)
        if end:
            section_id = end.group("id")
            if not stack:
                raise SyncError(f"ROADMAP.md:{index}: END:{section_id} without matching BEGIN")
            open_id, begin_line = stack.pop()
            if open_id != section_id:
                raise SyncError(
                    f"ROADMAP.md:{index}: END:{section_id} closes BEGIN:{open_id} "
                    f"(opened at line {begin_line})"
                )
            sections[section_id] = (begin_line, index)
    if stack:
        open_id, begin_line = stack[-1]
        raise SyncError(f"ROADMAP.md:{begin_line}: BEGIN:{open_id} is never closed")
    return sections


def render(block: CanonicalBlock) -> str:
    """Return the exact bytes that belong in the generated file."""
    suffix = Path(block.path).suffix.lower()
    body = block.body
    prefix = COMMENT_PREFIX.get(suffix)
    if prefix is None:
        return body
    if GENERATED_HEADER in body.split("\n", 1)[0]:
        return body
    return f"{prefix}{GENERATED_HEADER}\n{body}"


def allowlist() -> set[str]:
    if not ALLOWLIST.is_file():
        return set()
    entries = set()
    for raw in ALLOWLIST.read_text(encoding="utf-8").split("\n"):
        entry = raw.strip()
        if not entry or entry.startswith("#"):
            continue
        entries.add(entry.replace("\\", "/"))
    return entries


def versioned_markdown() -> set[str]:
    """Versioned ``.md`` files, relative to the repo root (POSIX separators)."""
    try:
        output = subprocess.run(
            ["git", "ls-files", "*.md"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        # Without git we cannot enforce the allowlist; generated-file checks still run.
        return set()
    return {line.strip().replace("\\", "/") for line in output.split("\n") if line.strip()}


def check_markdown_allowlist() -> list[str]:
    allowed = allowlist()
    allowed.add("ROADMAP.md")
    stray = sorted(versioned_markdown() - allowed)
    return [
        f"stray markdown not in .github/md-allowlist.txt: {path}" for path in stray
    ]


def write(blocks: list[CanonicalBlock]) -> list[str]:
    changed = []
    for block in blocks:
        target = ROOT / block.path
        content = render(block)
        current = None
        if target.is_file():
            current = target.read_text(encoding="utf-8").replace("\r\n", "\n")
        if current == content:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        changed.append(block.path)
    return changed


def check(blocks: list[CanonicalBlock]) -> list[str]:
    problems: list[str] = []
    for block in blocks:
        target = ROOT / block.path
        expected = render(block)
        if not target.is_file():
            problems.append(f"missing generated file: {block.path}")
            continue
        actual = target.read_text(encoding="utf-8").replace("\r\n", "\n")
        if actual == expected:
            continue
        diff = list(
            difflib.unified_diff(
                expected.split("\n"),
                actual.split("\n"),
                fromfile=f"ROADMAP.md:{block.line} ({block.path})",
                tofile=block.path,
                lineterm="",
                n=2,
            )
        )
        head = "\n".join(diff[:24])
        problems.append(f"out of sync: {block.path}\n{head}")
    problems.extend(check_markdown_allowlist())
    return problems


def manifest(blocks: list[CanonicalBlock]) -> dict[str, object]:
    return {
        "roadmap": str(ROADMAP.relative_to(ROOT)),
        "generated": [
            {
                "path": block.path,
                "lang": block.lang,
                "roadmap_line": block.line,
                "bytes": len(render(block).encode("utf-8")),
            }
            for block in blocks
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true", help="regenerate every canonical file")
    group.add_argument("--check", action="store_true", help="fail when anything diverges")
    group.add_argument("--list", action="store_true", help="print the manifest as JSON")
    args = parser.parse_args(argv)

    try:
        lines = read_roadmap()
        blocks = parse_canonical_blocks(lines)
        parse_sections(lines)
    except SyncError as error:
        print(f"FAIL  {error}", file=sys.stderr)
        return 1

    if args.list:
        print(json.dumps(manifest(blocks), indent=2, ensure_ascii=False))
        return 0

    if args.write:
        changed = write(blocks)
        for path in changed:
            print(f"WROTE {path}")
        if not changed:
            print(f"OK    {len(blocks)} canonical files already in sync")
        return 0

    problems = check(blocks)
    if problems:
        for problem in problems:
            print(f"FAIL  {problem}", file=sys.stderr)
        return 1
    print(f"OK    {len(blocks)} canonical files in sync; markdown allowlist clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
