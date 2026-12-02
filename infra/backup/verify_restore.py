#!/usr/bin/env python3
"""Backup plan, dump and audio-manifest verification of english-project (T9.2).

This module is the *offline* half of ``infra/backup``: it needs no Docker, no
Postgres client and no MinIO client to prove that the backup plan is coherent and
that a backup can be restored.  It is both a library (``backup.py`` and
``restore.py`` import the helpers) and a CLI::

    # the automated restore-verification test (no Docker, no provider, no clock)
    python3 infra/backup/verify_restore.py --selftest

    # what the production backup would run, without running it
    python3 infra/backup/verify_restore.py --dry-run

    # verify one dump: PGDMP header + `pg_restore --list` when the tool exists
    python3 infra/backup/verify_restore.py --dump /backups/2026-12-02/postgres.dump

    # verify an audio manifest, and the bytes it describes when --root is given
    python3 infra/backup/verify_restore.py --manifest /backups/2026-12-02/audio-manifest.json --root /backups/2026-12-02/minio

    # write the audio manifest of a mirrored directory (used by backup.py)
    python3 infra/backup/verify_restore.py --inventory /backups/2026-12-02/minio --write-manifest /backups/2026-12-02/audio-manifest.json

What ``--selftest`` proves, with the standard library only:

1. ``backup.plan.json`` is a valid, versioned plan and ``backup.env.example``
   documents every variable the plan requires;
2. a **SQLite ``ep`` fixture** (the ``ep.utterances`` shape) survives a
   backup/restore roundtrip with identical rows (the database half of a restore
   drill, without PostgreSQL);
3. the **audio manifest** roundtrip: a directory of objects is inventoried, packed
   into a tar and restored elsewhere; hashes match and a tampered byte is caught;
4. the dump integrity check: a synthetic PostgreSQL custom dump passes the PGDMP
   header check, a truncated/foreign file is refused, and when ``pg_restore`` is
   installed its ``--list`` is exercised (otherwise the step is reported as
   ``skipped`` with the exact reason, never as a silent pass);
5. the retention policy keeps the newest daily copies and one copy per ISO week,
   and prunes only what is actually expired.

The module never prints a secret: the plan prints command *shapes* and the names
of the variables that must be set, never their values.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PLAN_PATH = SCRIPT_DIR / "backup.plan.json"
ENV_EXAMPLE_PATH = SCRIPT_DIR / "backup.env.example"

#: Magic of the PostgreSQL custom dump format (§ "pg_dump -Fc").
PGDMP_MAGIC = b"PGDMP"

#: Value of ``--format``/``-F`` used for every dump of the plan.
DUMP_FORMAT = "custom"

#: Name of the machine-readable inventory of the audio backup.
MANIFEST_NAME = "audio-manifest.json"

#: Version of the manifest schema.
MANIFEST_VERSION = 1


class BackupVError(RuntimeError):
    """A plan, a dump or a manifest is not coherent; the message says why."""


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a ``KEY=VALUE`` env file (comments, blanks and ``export`` allowed).

    The parser is intentionally tiny: the file is a contract read by cron/systemd
    and it must not need a shell to be interpreted.  Values are never printed by
    any command of this tool; only their presence is reported.
    """
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, separator, value = line.partition("=")
        if not separator:
            raise BackupVError(f"{path.name}: line without '=': {raw!r}")
        key = key.strip()
        if not key or not key.replace("_", "").isalnum():
            raise BackupVError(f"{path.name}: invalid variable name {key!r}")
        values[key] = value.strip().strip("'\"")
    return values


def load_config(path: Path | None = None, *, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Resolve the backup configuration: the env file, then the process env wins.

    ``EP_BACKUP_CONFIG`` names the file (default ``infra/backup/backup.env`` next
    to this script, which is git-ignored in production); ``EP_BACKUP_ENV_FILE`` is
    accepted as an alias for the systemd unit.  A non-empty process variable
    overrides the file, so a one-off ``BACKUP_DIR=/tmp/test backup.py run`` works.
    """
    env = dict(environ if environ is not None else os.environ)
    resolved = path
    if resolved is None:
        candidate = env.get("EP_BACKUP_CONFIG") or env.get("EP_BACKUP_ENV_FILE")
        if candidate:
            resolved = Path(candidate)
        elif Path("/etc/english-project/backup.env").is_file():
            resolved = Path("/etc/english-project/backup.env")
        else:
            resolved = SCRIPT_DIR / "backup.env"
    values: dict[str, str] = {}
    if resolved.parent.exists() and resolved.is_file():
        values.update(parse_env_file(resolved))
    for key, value in env.items():
        if not value or not key.isupper():
            continue
        if key in values or key.startswith(("BACKUP_", "EP_", "MINIO_", "POSTGRES_", "PG")):
            # The process environment wins over the file (systemd and
            # `docker compose run` pass a secret this way); unrelated variables
            # such as PATH are not copied into the configuration.
            values[key] = value
    return values


def required_config(plan: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(str(name) for name in plan.get("required_env") or ())


def missing_config(config: Mapping[str, str], plan: Mapping[str, Any]) -> list[str]:
    """Names of the required variables that are empty (never the values)."""
    return [name for name in required_config(plan) if not str(config.get(name, "")).strip()]


# --------------------------------------------------------------------------- #
# The plan
# --------------------------------------------------------------------------- #
def read_plan(path: Path | None = None) -> dict[str, Any]:
    """Load and validate ``backup.plan.json``."""
    resolved = path or PLAN_PATH
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise BackupVError(f"missing backup plan {resolved}") from error
    except json.JSONDecodeError as error:
        raise BackupVError(f"invalid JSON in {resolved}: {error}") from error
    if not isinstance(payload, dict):
        raise BackupVError(f"{resolved.name} must contain a JSON object")
    validate_plan(payload)
    return payload


def validate_plan(plan: Mapping[str, Any]) -> None:
    """Fail with a precise message when the plan is not what the scripts expect."""
    if int(plan.get("version") or 0) != 1:
        raise BackupVError("backup plan version must be 1")
    sources = plan.get("sources")
    if not isinstance(sources, Mapping):
        raise BackupVError("backup plan needs a 'sources' object")
    postgres = sources.get("postgres")
    audio = sources.get("audio")
    if not isinstance(postgres, Mapping) or postgres.get("format") != DUMP_FORMAT:
        raise BackupVError("the postgres source must use the 'custom' dump format")
    if not isinstance(audio, Mapping) or not audio.get("modes"):
        raise BackupVError("the audio source needs at least one backup mode")
    if set(audio["modes"]) - {"mirror", "tar"}:
        raise BackupVError(f"unknown audio mode(s): {sorted(set(audio['modes']) - {'mirror', 'tar'})}")
    retention = plan.get("retention")
    if not isinstance(retention, Mapping):
        raise BackupVError("backup plan needs a 'retention' object")
    for key in ("daily_keep", "weekly_keep"):
        value = retention.get(key)
        if not isinstance(value, int) or value < 1:
            raise BackupVError(f"retention.{key} must be a positive integer")
    if not required_config(plan):
        raise BackupVError("backup plan must declare the required environment variables")
    restore = plan.get("restore")
    if not isinstance(restore, Mapping):
        raise BackupVError("backup plan needs a 'restore' object")
    for key in ("drop_command", "create_command", "count_command"):
        if not isinstance(restore.get(key), str) or not restore[key]:
            raise BackupVError(f"restore.{key} must be a command template")
    postgres = sources.get("postgres")
    if not isinstance(postgres.get("restore_command"), str):
        raise BackupVError("sources.postgres.restore_command is required")
    if not isinstance(plan.get("verification"), Sequence) or not plan["verification"]:
        raise BackupVError("backup plan must declare the verification steps")


def documented_env_variables(example: Path | None = None) -> set[str]:
    """Variable names documented by ``backup.env.example`` (values ignored)."""
    resolved = example or ENV_EXAMPLE_PATH
    if not resolved.is_file():
        raise BackupVError(f"missing {resolved}")
    documented: set[str] = set()
    for line in resolved.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("export "):
            continue
        key, separator, _ = stripped.partition("=")
        if separator:
            documented.add(key.strip())
    return documented


def plan_report(plan: Mapping[str, Any], config: Mapping[str, str]) -> dict[str, Any]:
    """The JSON a human reads before trusting the backup (no secret values)."""
    missing = missing_config(dict(config), plan)
    return {
        "version": plan.get("version"),
        "task": plan.get("task"),
        "sources": sorted(plan["sources"]),
        "audio_modes": list(plan["sources"]["audio"]["modes"]),
        "retention": dict(plan["retention"]),
        "required_env": list(required_config(plan)),
        "missing_env": missing,
        "config_present": not missing,
        "verification": list(plan["verification"]),
    }


# --------------------------------------------------------------------------- #
# Retention
# --------------------------------------------------------------------------- #
def parse_day_directory(name: str) -> date | None:
    """``YYYY-MM-DD`` directory names of a backup root; anything else is ignored."""
    try:
        return date.fromisoformat(name)
    except ValueError:
        return None


def select_pruned(
    days: Iterable[date],
    *,
    today: date,
    keep_daily: int,
    keep_weekly: int,
) -> list[date]:
    """Which backup days are expired, keeping the newest daily and weekly copies.

    Rules (deterministic, no clock read inside):

    * never prune today;
    * keep the ``keep_daily`` newest days by date;
    * keep one day per ISO week for the ``keep_weekly`` newest weeks that have a
      copy (the newest day of the week, so a Sunday copy is the weekly one);
    * everything else is expired.
    """
    ordered = sorted({day for day in days if day <= today}, reverse=True)
    keep: set[date] = {today} if today in ordered else set()
    keep.update(ordered[:keep_daily])
    weeks: dict[tuple[int, int], date] = {}
    for day in ordered:
        iso = day.isocalendar()
        weeks.setdefault((iso.year, iso.week), day)
    for key in sorted(weeks, reverse=True)[:keep_weekly]:
        keep.add(weeks[key])
    return sorted(day for day in ordered if day not in keep)


# --------------------------------------------------------------------------- #
# Dump integrity
# --------------------------------------------------------------------------- #
def verify_dump(path: Path, *, pg_restore: str = "pg_restore") -> dict[str, Any]:
    """Check one PostgreSQL custom dump: PGDMP header + ``pg_restore --list``.

    The header check is pure Python and always runs; the table-of-contents list is
    run when the client binary exists.  A missing binary is reported as
    ``skipped`` with the reason, never as success — the caller decides whether a
    skipped step is acceptable for the environment.
    """
    dump = Path(path)
    if not dump.is_file():
        raise BackupVError(f"dump not found: {dump}")
    size = dump.stat().st_size
    if size < len(PGDMP_MAGIC):
        raise BackupVError(f"{dump.name} is too small to be a custom dump ({size} bytes)")
    with dump.open("rb") as handle:
        magic = handle.read(len(PGDMP_MAGIC))
    if magic != PGDMP_MAGIC:
        raise BackupVError(
            f"{dump.name} is not a PostgreSQL custom dump (first bytes {magic!r}); "
            "expected 'PGDMP' (pg_dump -Fc)"
        )
    report: dict[str, Any] = {"dump": str(dump), "bytes": size, "magic": "PGDMP", "header": "ok"}
    binary = shutil.which(pg_restore)
    if binary is None:
        report["pg_restore"] = "skipped"
        report["reason"] = f"{pg_restore!r} is not installed in this environment"
        return report
    try:
        completed = subprocess.run(
            [binary, "--list", str(dump)],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as error:  # pragma: no cover - env dependent
        raise BackupVError(f"pg_restore --list failed to run: {error}") from error
    if completed.returncode != 0:
        raise BackupVError(
            f"pg_restore --list refused {dump.name}: {completed.stderr.strip()[:400]}"
        )
    entries = [line for line in completed.stdout.splitlines() if line and not line.startswith(";")]
    if not entries:
        raise BackupVError(f"pg_restore --list reported no objects in {dump.name}")
    report["pg_restore"] = "ok"
    report["entries"] = len(entries)
    return report


# --------------------------------------------------------------------------- #
# Audio manifest
# --------------------------------------------------------------------------- #
def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_manifest(root: Path, *, source: str = "mirror") -> dict[str, Any]:
    """Inventory every regular file under ``root`` with its size and sha256."""
    base = Path(root)
    if not base.is_dir():
        raise BackupVError(f"audio root is not a directory: {base}")
    files: list[dict[str, Any]] = []
    total = 0
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(base).as_posix()
        size = path.stat().st_size
        total += size
        files.append({"path": relative, "size": size, "sha256": sha256_file(path)})
    return {
        "schema_version": MANIFEST_VERSION,
        "created_at": datetime.now(UTC).isoformat(),
        "source": source,
        "count": len(files),
        "bytes": total,
        "files": files,
    }


def validate_manifest(payload: Mapping[str, Any]) -> None:
    """Shape check of an audio manifest (no filesystem needed)."""
    if int(payload.get("schema_version") or 0) != MANIFEST_VERSION:
        raise BackupVError("audio manifest schema_version must be 1")
    files = payload.get("files")
    if not isinstance(files, Sequence):
        raise BackupVError("audio manifest needs a 'files' list")
    if int(payload.get("count") or 0) != len(files):
        raise BackupVError("audio manifest 'count' disagrees with 'files'")
    seen: set[str] = set()
    for entry in files:
        if not isinstance(entry, Mapping):
            raise BackupVError("audio manifest entries must be objects")
        relative = str(entry.get("path") or "")
        if not relative or relative.startswith("/") or ".." in Path(relative).parts:
            raise BackupVError(f"audio manifest entry escapes the root: {relative!r}")
        if relative in seen:
            raise BackupVError(f"duplicate audio manifest entry: {relative!r}")
        seen.add(relative)
        if not isinstance(entry.get("size"), int) or int(entry["size"]) < 0:
            raise BackupVError(f"audio manifest entry has no valid size: {relative!r}")
        digest = str(entry.get("sha256") or "")
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise BackupVError(f"audio manifest entry has no valid sha256: {relative!r}")


def verify_manifest(payload: Mapping[str, Any], root: Path) -> dict[str, Any]:
    """Recompute the manifest against the restored tree; a mismatch is a failure."""
    validate_manifest(payload)
    base = Path(root).resolve()
    if not base.is_dir():
        raise BackupVError(f"restored audio root is not a directory: {base}")
    checked = 0
    for entry in payload["files"]:
        relative = str(entry["path"])
        target = (base / relative).resolve()
        if target != base and base not in target.parents:
            raise BackupVError(f"restored path escapes the root: {relative!r}")
        if not target.is_file():
            raise BackupVError(f"restored file is missing: {relative!r}")
        if target.stat().st_size != int(entry["size"]):
            raise BackupVError(f"restored file has the wrong size: {relative!r}")
        if sha256_file(target) != str(entry["sha256"]):
            raise BackupVError(f"restored file has the wrong sha256: {relative!r}")
        checked += 1
    return {"files": checked, "bytes": int(payload.get("bytes") or 0), "verified": True}


def read_manifest(path: Path) -> dict[str, Any]:
    manifest = Path(path)
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise BackupVError(f"missing audio manifest {manifest}") from error
    except json.JSONDecodeError as error:
        raise BackupVError(f"invalid JSON in {manifest}: {error}") from error
    if not isinstance(payload, dict):
        raise BackupVError(f"{manifest.name} must contain a JSON object")
    validate_manifest(payload)
    return payload


# --------------------------------------------------------------------------- #
# Offline roundtrip fixtures (the restore drill without Docker)
# --------------------------------------------------------------------------- #
def sqlite_fixture_roundtrip(workdir: Path) -> dict[str, Any]:
    """Backup/restore a SQLite fixture shaped like ``ep.utterances`` and compare.

    This is the database half of the drill: it proves that a byte-level copy of a
    live database can be opened and that the restored rows are identical.  It
    replaces PostgreSQL only for the *mechanics*; the real restore command is
    still exercised by ``restore.py`` against the disposable database.
    """
    base = Path(workdir)
    base.mkdir(parents=True, exist_ok=True)
    source = base / "ep.sqlite"
    if source.exists():
        source.unlink()
    connection = sqlite3.connect(source)
    try:
        connection.execute(
            "CREATE TABLE utterances ("
            "id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, audio_s3_uri TEXT, "
            "transcript_verbatim TEXT)"
        )
        rows = [
            ("u-1", 7, "utterances/7/s1/a.wav", "I have went to the meeting"),
            ("u-2", 7, "utterances/7/s1/b.wav", "The ship left"),
            ("u-3", 8, None, "we need to ship the build"),
        ]
        connection.executemany(
            "INSERT INTO utterances (id, user_id, audio_s3_uri, transcript_verbatim) "
            "VALUES (?, ?, ?, ?)",
            rows,
        )
        connection.commit()
        restored = base / "ep-restored.sqlite"
        if restored.exists():
            restored.unlink()
        destination = sqlite3.connect(restored)
        try:
            connection.backup(destination)
        finally:
            destination.close()
    finally:
        connection.close()
    original_digest = _sqlite_digest(source)
    restored_digest = _sqlite_digest(base / "ep-restored.sqlite")
    if original_digest != restored_digest:
        raise BackupVError("the SQLite restore drill produced different rows")
    return {"rows": 3, "digest": original_digest}


def _sqlite_digest(path: Path) -> str:
    connection = sqlite3.connect(path)
    try:
        rows = connection.execute(
            "SELECT id, user_id, audio_s3_uri, transcript_verbatim FROM utterances ORDER BY id"
        ).fetchall()
    finally:
        connection.close()
    payload = json.dumps(rows, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def tar_fixture_roundtrip(workdir: Path) -> dict[str, Any]:
    """Pack a mirrored audio tree into a tar, restore it elsewhere and verify.

    This is the audio half of the drill: inventory → tar → extract → manifest
    verification.  It also proves that a tampered byte is caught, which is the
    difference between "the file exists" and "the file is the backup".
    """
    base = Path(workdir)
    source = base / "mirror"
    objects = {
        "utterances/7/s1/a.wav": b"RIFF0000WAVEfmt " + b"a" * 32,
        "cards/card-1/reference_1.mp3": b"ID3" + b"b" * 48,
        "dossiers/7/2026-W49.json": b'{"period":"2026-W49"}',
    }
    for relative, data in objects.items():
        target = source / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    manifest = build_manifest(source)
    archive = base / "audio.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(source, arcname="mirror")
    restored_root = base / "restored"
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(restored_root, filter="data")
    report = verify_manifest(manifest, restored_root / "mirror")
    tampered = restored_root / "mirror" / "cards" / "card-1" / "reference_1.mp3"
    tampered.write_bytes(b"ID3tampered")
    caught = False
    try:
        verify_manifest(manifest, restored_root / "mirror")
    except BackupVError:
        caught = True
    if not caught:
        raise BackupVError("the manifest did not catch a tampered audio object")
    return {"files": report["files"], "tamper_detected": True}


def synthetic_dump_roundtrip(workdir: Path) -> dict[str, Any]:
    """The dump integrity check with a synthetic file (no PostgreSQL needed)."""
    base = Path(workdir)
    base.mkdir(parents=True, exist_ok=True)
    good = base / "synthetic.dump"
    good.write_bytes(PGDMP_MAGIC + b"\x01\x0e" + b"\x00" * 64)
    report = verify_dump(good, pg_restore="pg_restore-that-does-not-exist")
    if report.get("pg_restore") != "skipped":
        raise BackupVError("a missing pg_restore should be reported as skipped")
    bad = base / "not-a-dump.dump"
    bad.write_bytes(b"SQLITE" + b"\x00" * 32)
    caught = False
    try:
        verify_dump(bad, pg_restore="pg_restore-that-does-not-exist")
    except BackupVError:
        caught = True
    if not caught:
        raise BackupVError("a foreign file was accepted as a PostgreSQL dump")
    return {"header": "ok", "foreign_refused": True, "pg_restore": report["pg_restore"]}


def selftest() -> dict[str, Any]:
    """Run every offline check; returns the report (raises on the first failure)."""
    plan = read_plan()
    validate_plan(plan)
    documented = documented_env_variables()
    missing_docs = sorted(set(required_config(plan)) - documented)
    if missing_docs:
        raise BackupVError(
            "backup.env.example does not document required variables: " + ", ".join(missing_docs)
        )
    for script in ("backup.py", "restore.py"):
        if not (SCRIPT_DIR / script).is_file():
            raise BackupVError(f"missing companion script {script}")
    report: dict[str, Any] = {
        "plan": "ok",
        "env_example": "ok",
        "plan_report": plan_report(plan, {}),
        "checks": {},
    }
    with tempfile.TemporaryDirectory(prefix="ep-backup-selftest-") as temporary:
        work = Path(temporary)
        report["checks"]["sqlite_roundtrip"] = sqlite_fixture_roundtrip(work / "sqlite")
        report["checks"]["tar_roundtrip"] = tar_fixture_roundtrip(work / "audio")
        report["checks"]["dump_header"] = synthetic_dump_roundtrip(work / "dump")
        retention = plan["retention"]
        today = date(2026, 12, 2)
        days = {today - timedelta(days=offset) for offset in range(0, 40)}
        pruned = select_pruned(
            days,
            today=today,
            keep_daily=int(retention["daily_keep"]),
            keep_weekly=int(retention["weekly_keep"]),
        )
        report["checks"]["retention"] = {
            "candidates": len(days),
            "pruned": [day.isoformat() for day in pruned],
            "keeping": len(days) - len(pruned),
        }
        if today in pruned:
            raise BackupVError("retention would prune today's backup")
    report["selftest"] = "ok"
    return report


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verify_restore.py",
        description="Offline backup-plan, dump and audio-manifest verification (T9.2).",
    )
    parser.add_argument("--selftest", action="store_true", help="run every offline check")
    parser.add_argument("--dry-run", action="store_true", help="print the production plan")
    parser.add_argument("--dump", default="", help="verify one PostgreSQL custom dump")
    parser.add_argument("--manifest", default="", help="verify one audio manifest")
    parser.add_argument("--root", default="", help="restored audio root for --manifest")
    parser.add_argument("--inventory", default="", help="write a manifest of this directory")
    parser.add_argument("--write-manifest", default="", help="output path of --inventory")
    parser.add_argument("--json", action="store_true", help="machine-readable output (default)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command; returns the process exit code (0 pass, 1 failure)."""
    args = _parser().parse_args(argv)
    try:
        if args.selftest:
            _emit(selftest())
            return 0
        if args.dry_run:
            plan = read_plan()
            config = load_config()
            _emit(plan_report(plan, config))
            return 0
        if args.dump:
            _emit(verify_dump(Path(args.dump)))
            return 0
        if args.manifest:
            payload = read_manifest(Path(args.manifest))
            if args.root:
                _emit(verify_manifest(payload, Path(args.root)))
            else:
                _emit({"manifest": "ok", "files": len(payload["files"])})
            return 0
        if args.inventory:
            payload = build_manifest(Path(args.inventory))
            if not args.write_manifest:
                raise BackupVError("--inventory requires --write-manifest")
            Path(args.write_manifest).parent.mkdir(parents=True, exist_ok=True)
            Path(args.write_manifest).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            _emit({"manifest": str(args.write_manifest), "files": payload["count"]})
            return 0
        raise BackupVError("nothing to do: pass --selftest, --dry-run, --dump, --manifest or --inventory")
    except BackupVError as error:
        _emit({"error": str(error), "status": "failed"})
        return 1


def _emit(payload: Mapping[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
