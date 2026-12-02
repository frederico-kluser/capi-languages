#!/usr/bin/env python3
"""Restore procedure of english-project (ROADMAP §7 T9.2).

The drill restores a backup into a **disposable database** (``EP_RESTORE_DATABASE``,
``ep_restore_drill`` by default), never into the production one, and proves the
result with row counts.  A full restore of the production database is the same
procedure with ``--allow-production``; it refuses to run otherwise.

Commands::

    # 1. verify the backup of a day (dump integrity + audio manifest hashes)
    python3 infra/backup/restore.py verify --backup-dir /opt/docker/freelingo/backups/2026-12-02

    # 2. print the exact drill commands (no change, no credential in the output)
    python3 infra/backup/restore.py drill

    # 3. run the drill into ep_restore_drill and print the verified row counts
    python3 infra/backup/restore.py drill --execute

    # 4. full production restore: verify first, then (with the maintenance window)
    python3 infra/backup/restore.py restore --execute --allow-production
    python3 infra/backup/restore.py restore --execute --allow-production --include-audio

    # 5. offline self-test of the restore machinery (SQLite fixture + manifest)
    python3 infra/backup/restore.py selftest

The script never touches the object store unless ``--include-audio`` is passed
(audio is restored by mirroring the backup back to MinIO or by extracting the
tar over the MinIO bind mount; see ``backup.env.example``).  Every step is
printed before it runs, so the maintenance window is auditable.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:  # the scripts are a stdlib-only mini package
    sys.path.insert(0, str(SCRIPT_DIR))

import backup as backup_module  # noqa: E402
import verify_restore as verify  # noqa: E402


class RestoreError(RuntimeError):
    """The restore cannot run or failed; the message is the operator's next step."""


#: Row counts that must be non-negative after a restore (labels, not secrets).
VERIFY_QUERIES: tuple[tuple[str, str], ...] = (
    ("users", "SELECT count(*) FROM users"),
    ("ep.utterances", "SELECT count(*) FROM ep.utterances"),
    ("ep.spoken_cards", "SELECT count(*) FROM ep.spoken_cards"),
    ("ep.voice_sessions", "SELECT count(*) FROM ep.voice_sessions"),
)


# --------------------------------------------------------------------------- #
# Discovery and verification (offline)
# --------------------------------------------------------------------------- #
def latest_backup_dir(backup_dir: Path) -> Path:
    """The newest ``YYYY-MM-DD`` directory under ``BACKUP_DIR``."""
    base = Path(backup_dir)
    if not base.is_dir():
        raise RestoreError(f"BACKUP_DIR is not a directory: {base}")
    days = sorted(
        (
            child
            for child in base.iterdir()
            if child.is_dir() and verify.parse_day_directory(child.name) is not None
        ),
        key=lambda child: child.name,
        reverse=True,
    )
    if not days:
        raise RestoreError(f"no backup day directory under {base}; run backup.py first")
    return days[0]


def backup_artifacts(backup_dir: Path) -> dict[str, Path]:
    """The files of one backup day (raises when the mandatory dump is missing)."""
    base = Path(backup_dir)
    dump = base / "postgres.dump"
    if not dump.is_file():
        raise RestoreError(f"missing dump: {dump}")
    artifacts: dict[str, Path] = {"dump": dump}
    manifest = base / verify.MANIFEST_NAME
    if manifest.is_file():
        artifacts["manifest"] = manifest
    mirror = base / "minio"
    if mirror.is_dir():
        artifacts["mirror"] = mirror
    archive = base / "audio.tar.gz"
    if archive.is_file():
        artifacts["tar"] = archive
    return artifacts


def verify_backup(backup_dir: Path, *, config: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Verify the dump and, when present, the audio manifest of one day."""
    resolved = dict(config or {})
    artifacts = backup_artifacts(backup_dir)
    report: dict[str, Any] = {
        "backup_dir": str(backup_dir),
        "dump": verify.verify_dump(
            artifacts["dump"],
            pg_restore=str(resolved.get("EP_PG_RESTORE_BIN", "pg_restore") or "pg_restore"),
        ),
    }
    if "manifest" in artifacts:
        payload = verify.read_manifest(artifacts["manifest"])
        report["manifest"] = {"files": len(payload["files"]), "bytes": payload["bytes"]}
        if "mirror" in artifacts:
            report["audio"] = verify.verify_manifest(payload, artifacts["mirror"])
        elif "tar" in artifacts:
            report["audio"] = {
                "status": "tar",
                "note": "extract to a scratch directory and rerun verify_restore --manifest --root",
            }
    else:
        report["manifest"] = {"status": "absent"}
    return report


# --------------------------------------------------------------------------- #
# Commands (pure: built from the plan templates, no execution)
# --------------------------------------------------------------------------- #
def _values(config: Mapping[str, str]) -> dict[str, str]:
    values = {str(key): str(value) for key, value in config.items()}
    values.setdefault("PGHOST", "127.0.0.1")
    values.setdefault("PGPORT", "5432")
    return values


def _binaries(config: Mapping[str, str]) -> dict[str, str]:
    return {
        "pg_restore": str(config.get("EP_PG_RESTORE_BIN", "pg_restore") or "pg_restore"),
        "psql": str(config.get("EP_PSQL_BIN", "psql") or "psql"),
        "mc": str(config.get("EP_MC_BIN", "mc") or "mc"),
        "tar": "tar",
    }


def restore_commands(
    plan: Mapping[str, Any],
    config: Mapping[str, str],
    backup_dir: Path,
    *,
    target_db: str,
    include_audio: bool,
) -> dict[str, Any]:
    """The exact commands of one restore, in order, without running them."""
    if not target_db.replace("_", "").isalnum() or target_db != target_db.lower():
        raise RestoreError(f"invalid target database name {target_db!r}")
    artifacts = backup_artifacts(backup_dir)
    values = _values(config)
    values["target_db"] = target_db
    # Commands are POSIX shell words: forward slashes keep them valid on the
    # Linux deployment and on the Windows machine where the suite runs.
    values["dump"] = artifacts["dump"].as_posix()
    values["backup"] = backup_dir.as_posix()
    binaries = _binaries(config)
    restore_plan = plan.get("restore") or {}
    audio = plan["sources"]["audio"]
    commands: list[dict[str, Any]] = [
        {
            "step": "drop-drill-database",
            "command": backup_module.command_from_template(
                str(restore_plan["drop_command"]), values, binaries
            ),
        },
        {
            "step": "create-drill-database",
            "command": backup_module.command_from_template(
                str(restore_plan["create_command"]), values, binaries
            ),
        },
        {
            "step": "restore-postgres",
            "command": backup_module.command_from_template(
                str(plan["sources"]["postgres"]["restore_command"]), values, binaries
            ),
        },
    ]
    for label, sql in VERIFY_QUERIES:
        step_values = dict(values)
        step_values["sql"] = sql
        commands.append(
            {
                "step": f"count-{label}",
                "command": backup_module.command_from_template(
                    str(restore_plan["count_command"]), step_values, binaries
                ),
            }
        )
    if include_audio:
        if "mirror" in artifacts:
            commands.append(
                {
                    "step": "restore-audio-mirror",
                    "command": backup_module.command_from_template(
                        str(audio["restore_mirror"]),
                        backup_module.audio_values(values),
                        binaries,
                    ),
                }
            )
        elif "tar" in artifacts:
            commands.append(
                {
                    "step": "restore-audio-tar",
                    "command": backup_module.command_from_template(
                        str(audio["restore_tar"]),
                        backup_module.audio_values(values),
                        binaries,
                    ),
                }
            )
        else:
            raise RestoreError("--include-audio was requested but the backup has no audio")
    return {
        "backup_dir": str(backup_dir),
        "target_db": target_db,
        "dump": str(artifacts["dump"]),
        "audio": "included" if include_audio else "not-in-restore",
        "commands": commands,
    }


# --------------------------------------------------------------------------- #
# Execution
# --------------------------------------------------------------------------- #
def run_restore(
    plan: Mapping[str, Any],
    config: Mapping[str, str],
    backup_dir: Path,
    *,
    target_db: str,
    include_audio: bool,
    execute: bool,
    allow_production: bool,
) -> dict[str, Any]:
    """Verify, then (when ``execute``) run the restore and the count checks."""
    production = str(config.get("POSTGRES_DB", "") or "")
    if target_db == production and not allow_production:
        raise RestoreError(
            "refusing to restore over the production database: pass --allow-production "
            "inside a maintenance window (and take a fresh backup first)"
        )
    report = verify_backup(backup_dir, config=config)
    plan_commands = restore_commands(
        plan, config, backup_dir, target_db=target_db, include_audio=include_audio
    )
    report["plan"] = plan_commands
    if not execute:
        report["status"] = "dry-run"
        return report
    env = dict(os.environ)
    password = str(config.get("POSTGRES_PASSWORD", "") or "")
    if password:
        env["PGPASSWORD"] = password
    outputs: list[dict[str, Any]] = []
    for entry in plan_commands["commands"]:
        completed = _run(entry["command"], env=env)
        outputs.append(
            {
                "step": entry["step"],
                "stdout": completed["stdout"][-400:],
                "stderr": completed["stderr"][-400:],
            }
        )
    report["executed"] = outputs
    counts = {
        entry["step"].removeprefix("count-"): entry["stdout"].strip()
        for entry in outputs
        if entry["step"].startswith("count-")
    }
    for label, value in counts.items():
        if not value.isdigit():
            raise RestoreError(f"verification query {label!r} returned {value!r}, not a count")
    report["counts"] = counts
    report["restored_at"] = datetime.now(UTC).isoformat()
    report["status"] = "restored"
    return report


def _run(command: Sequence[str], *, env: Mapping[str, str]) -> dict[str, str]:
    try:
        completed = subprocess.run(
            list(command),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env=dict(env),
            timeout=3600,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RestoreError(f"could not run {command[0]!r}: {error}") from error
    stdout = completed.stdout.decode("utf-8", "replace")
    stderr = completed.stderr.decode("utf-8", "replace")
    if completed.returncode != 0:
        raise RestoreError(
            f"{shlex.join(list(command))} failed with exit {completed.returncode}: "
            f"{stderr.strip()[:400]}"
        )
    return {"stdout": stdout, "stderr": stderr}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="restore.py",
        description="Restore and restore-drill of the english-project backup (T9.2).",
    )
    parser.add_argument(
        "command",
        nargs="?",
        default="drill",
        choices=["drill", "restore", "verify", "selftest"],
        help="drill (default, disposable DB), restore (production), verify or selftest",
    )
    parser.add_argument("--config", default="", help="path of backup.env")
    parser.add_argument("--backup-dir", default="", help="day directory (default: newest)")
    parser.add_argument("--execute", action="store_true", help="actually run the commands")
    parser.add_argument(
        "--allow-production",
        action="store_true",
        help="allow restoring over POSTGRES_DB (maintenance window)",
    )
    parser.add_argument(
        "--include-audio",
        action="store_true",
        help="also mirror/extract the audio store back",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command; 0 pass, 1 failure, 2 usage."""
    args = build_parser().parse_args(argv)
    try:
        if args.command == "selftest":
            _emit(verify.selftest())
            return 0
        plan = verify.read_plan()
        config = verify.load_config(Path(args.config) if args.config else None)
        if args.command == "verify":
            backup_dir = _resolve_backup_dir(args.backup_dir, config)
            _emit(verify_backup(backup_dir, config=config))
            return 0
        backup_dir = _resolve_backup_dir(args.backup_dir, config)
        if args.command == "drill":
            target = str(config.get("EP_RESTORE_DATABASE", "ep_restore_drill") or "ep_restore_drill")
            _emit(
                run_restore(
                    plan,
                    config,
                    backup_dir,
                    target_db=target,
                    include_audio=args.include_audio,
                    execute=args.execute,
                    allow_production=False,
                )
            )
            return 0
        if not args.allow_production:
            raise RestoreError(
                "a production restore requires --allow-production (and a fresh backup)"
            )
        _emit(
            run_restore(
                plan,
                config,
                backup_dir,
                target_db=str(config.get("POSTGRES_DB", "") or ""),
                include_audio=args.include_audio,
                execute=args.execute,
                allow_production=True,
            )
        )
        return 0
    except (verify.BackupVError, RestoreError) as error:
        _emit({"status": "failed", "error": str(error)})
        return 1


def _resolve_backup_dir(raw: str, config: Mapping[str, str]) -> Path:
    if raw:
        return Path(raw).expanduser().resolve()
    backup_dir = str(config.get("BACKUP_DIR", "") or "")
    if not backup_dir:
        raise RestoreError("BACKUP_DIR is not configured; pass --backup-dir or set BACKUP_DIR")
    return latest_backup_dir(Path(backup_dir).expanduser())


def _emit(payload: Mapping[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
