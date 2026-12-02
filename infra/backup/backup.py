#!/usr/bin/env python3
"""Daily backup of the english-project deployment (ROADMAP §7 T9.2).

One run produces, under ``$BACKUP_DIR/YYYY-MM-DD``:

* ``postgres.dump`` — the whole PostgreSQL database (upstream tables + the ``ep``
  schema) in ``pg_dump --format=custom`` format, the only format that restores
  selectively with ``pg_restore``;
* ``minio/`` (mirror mode) or ``audio.tar.gz`` (tar mode) — the audio object
  store with the §3.9 layout (cards, words, utterances, takes, dossiers, human
  manifests, episode lines);
* ``audio-manifest.json`` — size + sha256 of every object, so a restore can prove
  the bytes instead of trusting the file names (``verify_restore.py`` checks it);
* ``report.json`` — the run report (sizes, counts, dump verification).

Retention keeps the newest daily copies plus one copy per ISO week; the
arithmetic lives in :func:`verify_restore.select_pruned` and is unit-tested.

This script needs the PostgreSQL client and, for mirror mode, the MinIO client;
it does **not** need the application, the API or any provider key.  It is
idempotent per day (a rerun overwrites the same day directory), which is what the
systemd timer wants after a failed night.

Dry run (no Docker, no credentials, prints the exact production commands)::

    python3 infra/backup/backup.py dry-run

Real run (the exact command of the systemd unit and of ``crontab.example``)::

    python3 infra/backup/backup.py run

Offline self-test (no Docker; the automated restore drill)::

    python3 infra/backup/backup.py selftest

Configuration comes from ``/etc/english-project/backup.env`` (see
``backup.env.example``); every value stays out of git.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:  # the scripts are a stdlib-only mini package
    sys.path.insert(0, str(SCRIPT_DIR))

import verify_restore as verify  # noqa: E402


class BackupError(RuntimeError):
    """The backup cannot run or failed; the message is the operator's next step."""


# --------------------------------------------------------------------------- #
# Command construction (pure functions: easy to test without Docker)
# --------------------------------------------------------------------------- #
def render(template: str, values: Mapping[str, str]) -> str:
    """Substitute ``{NAME}`` placeholders; a missing value is a configuration error."""
    try:
        return template.format(**values)
    except KeyError as error:
        raise BackupError(
            f"the command needs the variable {error.args[0]!r}; set it in backup.env"
        ) from error


def command_from_template(
    template: str,
    values: Mapping[str, str],
    binaries: Mapping[str, str],
) -> list[str]:
    """Render a template and resolve the configured binary (absolute path in cron)."""
    argv = shlex.split(render(template, values))
    if not argv:
        raise BackupError(f"empty command template: {template!r}")
    argv[0] = binaries.get(argv[0], argv[0])
    return argv


def resolve_audio_mode(config: Mapping[str, str]) -> str:
    """``EP_AUDIO_MODE`` = auto | mirror | tar, with the documented fallback."""
    requested = str(config.get("EP_AUDIO_MODE", "auto") or "auto").strip().lower()
    if requested not in {"auto", "mirror", "tar"}:
        raise BackupError(
            f"unknown EP_AUDIO_MODE {requested!r}; expected auto, mirror or tar"
        )
    if requested != "auto":
        return requested
    mc = str(config.get("EP_MC_BIN", "mc") or "mc")
    if shutil.which(mc) is not None and str(config.get("MINIO_BUCKET", "")).strip():
        return "mirror"
    if str(config.get("EP_MINIO_DATA_DIR", "")).strip():
        return "tar"
    raise BackupError(
        "no audio backup mode is usable: install `mc` with MINIO_BUCKET, or set "
        "EP_MINIO_DATA_DIR to the MinIO bind mount"
    )


def audio_values(config: Mapping[str, str]) -> dict[str, str]:
    """Values the audio templates need, including the tar root split."""
    data_dir = Path(str(config.get("EP_MINIO_DATA_DIR", "") or ".")).expanduser()
    values = dict(config)
    values["EP_MINIO_DATA_PARENT"] = data_dir.parent.as_posix()
    values["EP_MINIO_DATA_NAME"] = data_dir.name
    return values


def backup_steps(
    plan: Mapping[str, Any],
    config: Mapping[str, str],
    *,
    day: date,
    dest: Path,
) -> dict[str, Any]:
    """The exact commands and paths of one run, without executing anything."""
    values = {str(key): str(value) for key, value in config.items()}
    # Commands are POSIX shell words: use forward slashes even when the scripts
    # are tested on Windows (production is Linux; Python accepts both forms).
    values["dest"] = dest.as_posix()
    values["day"] = day.isoformat()
    binaries = {
        "pg_dump": str(config.get("EP_PG_DUMP_BIN", "pg_dump") or "pg_dump"),
        "docker": str(config.get("EP_DOCKER_BIN", "docker") or "docker"),
        "mc": str(config.get("EP_MC_BIN", "mc") or "mc"),
        "tar": "tar",
    }
    sources = plan["sources"]
    if str(config.get("EP_PG_CONTAINER", "")).strip():
        postgres_template = str(sources["postgres"]["command_docker"])
    else:
        postgres_template = str(sources["postgres"]["command_direct"])
    values.setdefault("PGHOST", "127.0.0.1")
    values.setdefault("PGPORT", "5432")
    steps: dict[str, Any] = {
        "day": day.isoformat(),
        "dest": str(dest),
        "postgres": {
            "dump": str(dest / "postgres.dump"),
            "command": command_from_template(postgres_template, values, binaries),
        },
        "audio": {"mode": resolve_audio_mode(config)},
        "retention": {
            "daily_keep": int(
                config.get("BACKUP_RETENTION_DAYS")
                or plan["retention"]["daily_keep"]
            ),
            "weekly_keep": int(
                config.get("BACKUP_RETENTION_WEEKS")
                or plan["retention"]["weekly_keep"]
            ),
        },
    }
    if steps["audio"]["mode"] == "mirror":
        mirror_values = audio_values(values)
        steps["audio"].update(
            {
                "mirror_dir": str(dest / "minio"),
                "alias_url": mask_minio_url(config),
                "command": command_from_template(
                    str(sources["audio"]["command_mirror"]), mirror_values, binaries
                ),
            }
        )
    else:
        tar_values = audio_values(values)
        steps["audio"].update(
            {
                "tar": str(dest / "audio.tar.gz"),
                "archive_root": tar_values["EP_MINIO_DATA_NAME"],
                "command": command_from_template(
                    str(sources["audio"]["command_tar"]), tar_values, binaries
                ),
            }
        )
    return steps


def mask_minio_url(config: Mapping[str, str]) -> str:
    """The MC_HOST URL with the credentials replaced (the plan is loggable)."""
    url = str(config.get("MINIO_ENDPOINT_URL", "") or "")
    if not url:
        return "<unset>"
    scheme, _, host = url.partition("://")
    return f"{scheme or 'http'}://<access-key>:<secret-key>@{host}"


# --------------------------------------------------------------------------- #
# Execution
# --------------------------------------------------------------------------- #
def run_backup(
    config: Mapping[str, str],
    *,
    day: date | None = None,
    prune: bool = True,
) -> dict[str, Any]:
    """Run one backup and return the report (raises :class:`BackupError`)."""
    plan = verify.read_plan()
    missing = verify.missing_config(config, plan)
    if missing:
        raise BackupError(
            "backup.env is missing required variables: " + ", ".join(missing)
        )
    target_day = day or datetime.now(UTC).date()
    backup_dir = Path(str(config["BACKUP_DIR"])).expanduser()
    dest = backup_dir / target_day.isoformat()
    dest.mkdir(parents=True, exist_ok=True)
    steps = backup_steps(plan, config, day=target_day, dest=dest)
    report: dict[str, Any] = {
        "day": target_day.isoformat(),
        "dest": str(dest),
        "started_at": datetime.now(UTC).isoformat(),
        "postgres": {},
        "audio": {},
        "retention": {},
    }

    report["postgres"] = _run_postgres(steps, config)
    audio_report = _run_audio(steps, config)
    report["audio"] = audio_report
    manifest = verify.build_manifest(
        Path(str(audio_report["inventory_root"])),
        source=str(steps["audio"]["mode"]),
    )
    manifest["root"] = steps["audio"].get("archive_root", "")
    manifest_path = dest / "audio-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    report["audio"].update(
        {"manifest": str(manifest_path), "files": manifest["count"], "bytes": manifest["bytes"]}
    )
    if prune:
        report["retention"] = prune_backups(
            backup_dir,
            today=target_day,
            keep_daily=int(steps["retention"]["daily_keep"]),
            keep_weekly=int(steps["retention"]["weekly_keep"]),
        )
    report["finished_at"] = datetime.now(UTC).isoformat()
    (dest / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def _run_postgres(steps: Mapping[str, Any], config: Mapping[str, str]) -> dict[str, Any]:
    postgres = steps["postgres"]
    dump = Path(str(postgres["dump"]))
    command = list(postgres["command"])
    env = dict(os.environ)
    password = str(config.get("POSTGRES_PASSWORD", "") or "")
    if password and not str(config.get("EP_PG_CONTAINER", "")).strip():
        env["PGPASSWORD"] = password
    stderr = _run_captured(command, Path(dump), env=env)
    try:
        verification = verify.verify_dump(
            dump, pg_restore=str(config.get("EP_PG_RESTORE_BIN", "pg_restore") or "pg_restore")
        )
    except verify.BackupVError as error:
        raise BackupError(f"the dump did not pass verification: {error}") from error
    return {
        "dump": str(dump),
        "bytes": dump.stat().st_size,
        "command": command,
        "stderr_tail": stderr[-400:],
        "verification": verification,
    }


def _run_audio(
    steps: Mapping[str, Any],
    config: Mapping[str, str],
) -> dict[str, Any]:
    audio = steps["audio"]
    if audio["mode"] == "mirror":
        command = [str(part) for part in audio["command"]]
        env = dict(os.environ)
        env["MC_HOST_epbackup"] = _mc_host(config)
        target = Path(str(audio["mirror_dir"]))
        target.mkdir(parents=True, exist_ok=True)
        stderr = _run(command, env=env, timeout=3600)
        return {
            "mode": "mirror",
            "command": command,
            "inventory_root": str(target),
            "stderr_tail": stderr[-400:],
        }
    archive = Path(str(audio["tar"]))
    data_dir = Path(str(config["EP_MINIO_DATA_DIR"])).expanduser()
    if not data_dir.is_dir():
        raise BackupError(f"EP_MINIO_DATA_DIR is not a directory: {data_dir}")
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(data_dir, arcname=str(audio["archive_root"]))
    return {
        "mode": "tar",
        "archive": str(archive),
        "bytes": archive.stat().st_size,
        "inventory_root": str(data_dir),
        "stderr_tail": "",
    }


def _run_captured(command: Sequence[str], output: Path, *, env: Mapping[str, str]) -> str:
    """Run a command streaming stdout to ``output`` (dumps never fit in RAM nicely)."""
    try:
        with output.open("wb") as handle:
            completed = subprocess.run(
                list(command),
                stdin=subprocess.DEVNULL,
                stdout=handle,
                stderr=subprocess.PIPE,
                env=dict(env),
                timeout=3600,
                check=False,
            )
    except (OSError, subprocess.SubprocessError) as error:
        raise BackupError(f"could not run {command[0]!r}: {error}") from error
    if completed.returncode != 0:
        output.unlink(missing_ok=True)
        raise BackupError(
            f"{command[0]!r} failed with exit {completed.returncode}: "
            f"{completed.stderr.decode('utf-8', 'replace').strip()[:400]}"
        )
    return completed.stderr.decode("utf-8", "replace")


def _run(
    command: Sequence[str],
    *,
    env: Mapping[str, str],
    timeout: int = 600,
) -> str:
    try:
        completed = subprocess.run(
            list(command),
            capture_output=True,
            env=dict(env),
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise BackupError(f"could not run {command[0]!r}: {error}") from error
    if completed.returncode != 0:
        raise BackupError(
            f"{command[0]!r} failed with exit {completed.returncode}: "
            f"{completed.stderr.decode('utf-8', 'replace').strip()[:400]}"
        )
    return completed.stderr.decode("utf-8", "replace")


def _mc_host(config: Mapping[str, str]) -> str:
    """``MC_HOST_<alias>`` URL; the secret lives only in the child process env."""
    from urllib.parse import quote

    endpoint = str(config.get("MINIO_ENDPOINT_URL", "") or "").strip()
    if not endpoint:
        raise BackupError("mirror mode needs MINIO_ENDPOINT_URL (e.g. http://127.0.0.1:9000)")
    scheme, _, host = endpoint.partition("://")
    access = quote(str(config.get("MINIO_ACCESS_KEY", "") or ""), safe="")
    secret = quote(str(config.get("MINIO_SECRET_KEY", "") or ""), safe="")
    if not access or not secret:
        raise BackupError("mirror mode needs MINIO_ACCESS_KEY and MINIO_SECRET_KEY")
    return f"{scheme or 'http'}://{access}:{secret}@{host}"


def prune_backups(
    backup_dir: Path,
    *,
    today: date,
    keep_daily: int,
    keep_weekly: int,
) -> dict[str, Any]:
    """Delete the day directories the retention policy no longer keeps."""
    if not backup_dir.is_dir():
        return {"pruned": [], "kept": 0}
    days = {
        parsed
        for parsed in (verify.parse_day_directory(child.name) for child in backup_dir.iterdir())
        if parsed is not None
    }
    expired = verify.select_pruned(
        days, today=today, keep_daily=keep_daily, keep_weekly=keep_weekly
    )
    pruned: list[str] = []
    for day in expired:
        target = backup_dir / day.isoformat()
        if target.is_dir():
            shutil.rmtree(target)
            pruned.append(day.isoformat())
    return {"pruned": pruned, "kept": len(days) - len(pruned)}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser_ = argparse.ArgumentParser(
        prog="backup.py",
        description="Daily PostgreSQL + audio backup with retention (ROADMAP T9.2).",
    )
    parser_.add_argument(
        "command",
        nargs="?",
        default="run",
        choices=["run", "dry-run", "selftest"],
        help="run (default), dry-run (print the commands) or selftest (offline drill)",
    )
    parser_.add_argument("--config", default="", help="path of backup.env (default: EP_BACKUP_CONFIG)")
    parser_.add_argument("--day", default="", help="UTC day to backup (default: today)")
    parser_.add_argument("--no-prune", action="store_true", help="do not apply retention now")
    return parser_


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command; 0 pass, 1 failure, 2 usage."""
    args = build_parser().parse_args(argv)
    try:
        if args.command == "selftest":
            _emit(verify.selftest())
            return 0
        plan = verify.read_plan()
        config = verify.load_config(Path(args.config) if args.config else None)
        if args.command == "dry-run":
            missing = verify.missing_config(config, plan)
            payload = verify.plan_report(plan, config)
            if not missing:
                day = date.fromisoformat(args.day) if args.day else datetime.now(UTC).date()
                backup_dir = Path(str(config["BACKUP_DIR"])).expanduser()
                payload["steps"] = backup_steps(
                    plan, config, day=day, dest=backup_dir / day.isoformat()
                )
            _emit(payload)
            return 0 if not missing else 1
        day = date.fromisoformat(args.day) if args.day else None
        report = run_backup(config, day=day, prune=not args.no_prune)
        _emit(report)
        return 0
    except (verify.BackupVError, BackupError) as error:
        _emit({"status": "failed", "error": str(error)})
        return 1


def _emit(payload: Mapping[str, Any]) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
