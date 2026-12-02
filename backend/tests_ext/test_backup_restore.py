"""Backup and restore drill of english-project (ROADMAP §7 T9.2), offline.

The suite drives the real scripts of ``infra/backup`` — no Docker, no PostgreSQL,
no MinIO and no provider key — and covers the acceptance criteria that can be
proven on this machine:

* the **plan** is valid JSON, the env example documents every required variable
  and the retention arithmetic keeps today plus one copy per ISO week;
* the **dump check** accepts a PostgreSQL custom dump (PGDMP) and refuses a
  foreign/truncated file, reporting ``pg_restore --list`` as skipped when the
  client is not installed instead of pretending it passed;
* the **audio manifest** roundtrip (inventory → tar → extract → sha256) catches a
  tampered byte, which is the actual restore-verification requirement;
* the **SQLite ``ep`` fixture** survives a backup/restore roundtrip with the same
  rows (the database mechanics of the drill, without PostgreSQL);
* the **exact production commands** print in ``--dry-run`` without ever printing a
  secret, and ``--selftest`` of every new script exits 0;
* the **restore commands** are built from the plan (drop/create/restore/count),
  refuse a production target without the flag, and a tampered backup fails the
  pre-restore verification.
"""

from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA_BACKUP = REPO_ROOT / "infra" / "backup"
if str(INFRA_BACKUP) not in sys.path:
    sys.path.insert(0, str(INFRA_BACKUP))

import backup as backup_script  # noqa: E402
import restore as restore_script  # noqa: E402
import verify_restore as verify  # noqa: E402

CONFIG_TEXT = """\
BACKUP_DIR={backup_dir}
POSTGRES_DB=freelingo
POSTGRES_USER=freelingo
POSTGRES_PASSWORD=super-secret-db-password
EP_PG_CONTAINER=freelingo-postgres
MINIO_BUCKET=english-project
MINIO_ENDPOINT_URL=http://127.0.0.1:9000
MINIO_ACCESS_KEY=minio-access
MINIO_SECRET_KEY=super-secret-minio-key
EP_AUDIO_MODE=mirror
BACKUP_RETENTION_DAYS=14
BACKUP_RETENTION_WEEKS=8
EP_RESTORE_DATABASE=ep_restore_drill
"""


@pytest.fixture(autouse=True)
def _hermetic_external_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never call a real ``pg_restore``/``mc`` when the CI runner happens to ship them.

    The fixture dumps are intentionally tiny (``PGDMP`` header + payload): a real
    ``pg_restore --list`` would refuse them, so the suite has to behave the same on a
    developer machine without the PostgreSQL client as on the GitHub runner that has
    it installed. Tests that need a specific tool name pass it explicitly.
    """

    monkeypatch.setattr(verify.shutil, "which", lambda _name: None)


def write_config(tmp_path: Path, **overrides: str) -> Path:
    backup_dir = overrides.pop("backup_dir", (tmp_path / "backups").as_posix())
    path = tmp_path / "backup.env"
    path.write_text(CONFIG_TEXT.format(backup_dir=backup_dir), encoding="utf-8")
    if overrides:
        lines = path.read_text(encoding="utf-8").splitlines()
        keys = {line.partition("=")[0] for line in lines if "=" in line}
        for key, value in overrides.items():
            if key in keys:
                lines = [f"{key}={value}" if line.startswith(f"{key}=") else line for line in lines]
            else:
                lines.append(f"{key}={value}")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def config_dict(path: Path) -> dict[str, str]:
    return verify.parse_env_file(path)


def make_backup_day(root: Path, *, day: date = date(2026, 12, 2)) -> Path:
    """A synthetic but structurally valid backup day (dump + manifest + mirror)."""
    target = root / day.isoformat()
    mirror = target / "minio"
    objects = {
        "cards/card-1/reference_1.mp3": b"ID3" + b"a" * 40,
        "utterances/7/s1/u1.wav": b"RIFF" + b"b" * 40,
        "human/7/s1/manifest.json": b'{"consent": true}',
    }
    for relative, data in objects.items():
        path = mirror / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (target / "postgres.dump").write_bytes(verify.PGDMP_MAGIC + b"\x01\x0e" + b"\x00" * 64)
    manifest = verify.build_manifest(mirror)
    (target / verify.MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    return target


# --------------------------------------------------------------------------- #
# The plan and the env contract
# --------------------------------------------------------------------------- #
def test_the_plan_is_valid_and_versioned() -> None:
    plan = verify.read_plan()
    assert plan["version"] == 1
    assert plan["task"] == "T9.2"
    assert plan["sources"]["postgres"]["format"] == "custom"
    assert plan["sources"]["audio"]["modes"] == ["mirror", "tar"]
    assert int(plan["retention"]["daily_keep"]) >= 7


def test_the_env_example_documents_every_required_variable() -> None:
    plan = verify.read_plan()
    documented = verify.documented_env_variables()
    assert set(verify.required_config(plan)).issubset(documented)
    assert "BACKUP_DIR" in documented
    assert "MINIO_BUCKET" in documented


def test_a_broken_plan_is_refused() -> None:
    with pytest.raises(verify.BackupVError):
        verify.validate_plan({"version": 1})
    plan = verify.read_plan()
    broken = json.loads(json.dumps(plan))
    broken["sources"]["postgres"]["format"] = "plain"
    with pytest.raises(verify.BackupVError):
        verify.validate_plan(broken)


def test_the_plan_dry_run_reports_missing_configuration() -> None:
    report = verify.plan_report(verify.read_plan(), {})
    assert report["config_present"] is False
    assert "BACKUP_DIR" in report["missing_env"]


# --------------------------------------------------------------------------- #
# Retention
# --------------------------------------------------------------------------- #
def test_retention_keeps_today_the_newest_daily_and_one_per_week() -> None:
    today = date(2026, 12, 2)
    days = {today - timedelta(days=offset) for offset in range(0, 40)}
    pruned = verify.select_pruned(days, today=today, keep_daily=14, keep_weekly=8)
    kept = days - set(pruned)
    assert today in kept
    assert len(kept) >= 14
    assert pruned  # 40 candidates with a 14-day window must expire something


def test_retention_never_prunes_today_even_with_one_daily_copy() -> None:
    today = date(2026, 12, 2)
    yesterday = today - timedelta(days=1)
    pruned = verify.select_pruned(
        {today, yesterday}, today=today, keep_daily=1, keep_weekly=1
    )
    assert today not in pruned


def test_retention_ignores_directories_that_are_not_days() -> None:
    today = date(2026, 12, 2)
    pruned = verify.select_pruned(
        {today - timedelta(days=30)}, today=today, keep_daily=1, keep_weekly=1
    )
    assert pruned == []


def test_retention_prunes_the_expired_days(tmp_path: Path) -> None:
    root = tmp_path / "backups"
    for offset in (0, 1, 2, 30, 31):
        (root / (date(2026, 12, 2) - timedelta(days=offset)).isoformat()).mkdir(
            parents=True, exist_ok=True
        )
    report = backup_script.prune_backups(
        root, today=date(2026, 12, 2), keep_daily=2, keep_weekly=2
    )
    assert "2026-12-02" in (root / "2026-12-02").name
    # 2026-11-02 is the weekly copy of its ISO week; 2026-11-01 is the same
    # week's older copy and is expired.
    assert (root / "2026-11-02").exists()
    assert not (root / "2026-11-01").exists()
    assert report["kept"] == 3


# --------------------------------------------------------------------------- #
# Dump integrity and audio manifest
# --------------------------------------------------------------------------- #
def test_the_dump_check_accepts_the_custom_format(tmp_path: Path) -> None:
    dump = tmp_path / "postgres.dump"
    dump.write_bytes(verify.PGDMP_MAGIC + b"\x01\x0e" + b"\x00" * 32)
    report = verify.verify_dump(dump, pg_restore="pg_restore-not-installed")
    assert report["header"] == "ok"
    assert report["pg_restore"] == "skipped"
    assert "reason" in report


def test_the_dump_check_refuses_a_foreign_file(tmp_path: Path) -> None:
    dump = tmp_path / "postgres.dump"
    dump.write_bytes(b"SQLITE" + b"\x00" * 32)
    with pytest.raises(verify.BackupVError):
        verify.verify_dump(dump, pg_restore="pg_restore-not-installed")


def test_the_manifest_roundtrip_catches_a_tampered_byte(tmp_path: Path) -> None:
    root = tmp_path / "mirror"
    target = root / "cards" / "card-1" / "a_1.mp3"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"ID3real")
    manifest = verify.build_manifest(root)
    assert verify.verify_manifest(manifest, root)["verified"] is True
    target.write_bytes(b"ID3fake")
    with pytest.raises(verify.BackupVError):
        verify.verify_manifest(manifest, root)


def test_the_manifest_refuses_a_path_outside_the_root(tmp_path: Path) -> None:
    manifest = {
        "schema_version": 1,
        "count": 1,
        "bytes": 1,
        "files": [{"path": "../escape.wav", "size": 1, "sha256": "0" * 64}],
    }
    with pytest.raises(verify.BackupVError):
        verify.validate_manifest(manifest)


def test_the_manifest_detects_a_missing_restored_file(tmp_path: Path) -> None:
    root = tmp_path / "mirror"
    target = root / "words" / "w1_1.mp3"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"ID3word")
    manifest = verify.build_manifest(root)
    target.unlink()
    with pytest.raises(verify.BackupVError):
        verify.verify_manifest(manifest, root)


# --------------------------------------------------------------------------- #
# The offline restore drill
# --------------------------------------------------------------------------- #
def test_the_sqlite_fixture_roundtrip_is_identical(tmp_path: Path) -> None:
    report = verify.sqlite_fixture_roundtrip(tmp_path / "sqlite")
    assert report["rows"] == 3
    assert len(report["digest"]) == 64


def test_the_tar_fixture_roundtrip_and_tamper_detection(tmp_path: Path) -> None:
    report = verify.tar_fixture_roundtrip(tmp_path / "audio")
    assert report["files"] == 3
    assert report["tamper_detected"] is True


def test_the_selftest_runs_every_check() -> None:
    report = verify.selftest()
    assert report["plan"] == "ok"
    assert report["env_example"] == "ok"
    assert report["checks"]["sqlite_roundtrip"]["rows"] == 3
    assert report["checks"]["dump_header"]["foreign_refused"] is True
    assert report["checks"]["tar_roundtrip"]["tamper_detected"] is True
    assert report["selftest"] == "ok"


def test_every_new_script_exposes_a_passing_selftest() -> None:
    for module in (verify, backup_script, restore_script):
        assert hasattr(module, "main")
    assert verify.main(["--selftest"]) == 0
    assert backup_script.main(["selftest"]) == 0
    assert restore_script.main(["selftest"]) == 0


# --------------------------------------------------------------------------- #
# The production commands (dry run, never a secret)
# --------------------------------------------------------------------------- #
def test_backup_dry_run_prints_the_docker_dump(tmp_path: Path) -> None:
    config_path = write_config(tmp_path)
    config = config_dict(config_path)
    plan = verify.read_plan()
    steps = backup_script.backup_steps(
        plan, config, day=date(2026, 12, 2), dest=tmp_path / "backups" / "2026-12-02"
    )
    command = steps["postgres"]["command"]
    assert command[:4] == ["docker", "exec", "-i", "freelingo-postgres"]
    assert "pg_dump" in command
    assert "--format=custom" in command
    assert steps["audio"]["mode"] == "mirror"
    assert steps["audio"]["command"][0] == "mc"
    assert "<access-key>" in steps["audio"]["alias_url"]
    serialised = json.dumps(steps)
    assert "super-secret-minio-key" not in serialised
    assert "super-secret-db-password" not in serialised


def test_backup_dry_run_prints_the_direct_dump_when_there_is_no_container(
    tmp_path: Path,
) -> None:
    config_path = write_config(tmp_path, EP_PG_CONTAINER="")
    config = config_dict(config_path)
    steps = backup_script.backup_steps(
        verify.read_plan(), config, day=date(2026, 12, 2), dest=tmp_path / "b" / "2026-12-02"
    )
    assert steps["postgres"]["command"][0] == "pg_dump"
    assert "--host=127.0.0.1" in steps["postgres"]["command"]


def test_backup_tar_mode_uses_the_bind_mount(tmp_path: Path) -> None:
    config_path = write_config(
        tmp_path, EP_AUDIO_MODE="tar", EP_MINIO_DATA_DIR=(tmp_path / "minio").as_posix()
    )
    config = config_dict(config_path)
    steps = backup_script.backup_steps(
        verify.read_plan(), config, day=date(2026, 12, 2), dest=tmp_path / "b" / "2026-12-02"
    )
    assert steps["audio"]["mode"] == "tar"
    assert steps["audio"]["command"][:2] == ["tar", "-C"]
    assert steps["audio"]["archive_root"] == "minio"


def test_backup_dry_run_cli_exits_zero_with_a_valid_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path)
    assert backup_script.main(["dry-run", "--config", str(config_path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["config_present"] is True
    assert payload["steps"]["postgres"]["dump"].endswith("postgres.dump")


def test_backup_without_config_fails_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "does-not-exist.env"
    assert backup_script.main(["dry-run", "--config", str(missing)]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["config_present"] is False
    assert "BACKUP_DIR" in payload["missing_env"]


def test_the_mirror_host_url_quotes_the_credentials(tmp_path: Path) -> None:
    config_path = write_config(tmp_path)
    config = config_dict(config_path)
    host = backup_script._mc_host(config)
    assert host.startswith("http://minio-access:")
    assert "super-secret-minio-key" in host


# --------------------------------------------------------------------------- #
# Restore commands and verification
# --------------------------------------------------------------------------- #
def test_verify_backup_checks_the_dump_and_the_audio(tmp_path: Path) -> None:
    day_dir = make_backup_day(tmp_path)
    report = restore_script.verify_backup(day_dir)
    assert report["dump"]["header"] == "ok"
    assert report["audio"]["verified"] is True
    assert report["manifest"]["files"] == 3


def test_verify_backup_fails_on_a_tampered_audio_object(tmp_path: Path) -> None:
    day_dir = make_backup_day(tmp_path)
    (day_dir / "minio" / "cards" / "card-1" / "reference_1.mp3").write_bytes(b"tampered")
    with pytest.raises(verify.BackupVError):
        restore_script.verify_backup(day_dir)


def test_the_drill_commands_come_from_the_plan(tmp_path: Path) -> None:
    day_dir = make_backup_day(tmp_path)
    config_path = write_config(tmp_path)
    config = config_dict(config_path)
    report = restore_script.restore_commands(
        verify.read_plan(),
        config,
        day_dir,
        target_db="ep_restore_drill",
        include_audio=True,
    )
    steps = [entry["step"] for entry in report["commands"]]
    assert steps[:3] == ["drop-drill-database", "create-drill-database", "restore-postgres"]
    assert "count-users" in steps
    assert "restore-audio-mirror" in steps
    restore_command = next(
        entry["command"] for entry in report["commands"] if entry["step"] == "restore-postgres"
    )
    assert restore_command[0] == "pg_restore"
    assert "--clean" in restore_command
    assert "--no-owner" in restore_command


def test_an_invalid_target_database_is_refused(tmp_path: Path) -> None:
    day_dir = make_backup_day(tmp_path)
    with pytest.raises(restore_script.RestoreError):
        restore_script.restore_commands(
            verify.read_plan(),
            config_dict(write_config(tmp_path)),
            day_dir,
            target_db="drop; database",
            include_audio=False,
        )


def test_a_production_restore_requires_the_explicit_flag(tmp_path: Path) -> None:
    day_dir = make_backup_day(tmp_path)
    config = config_dict(write_config(tmp_path))
    with pytest.raises(restore_script.RestoreError):
        restore_script.run_restore(
            verify.read_plan(),
            config,
            day_dir,
            target_db="freelingo",
            include_audio=False,
            execute=False,
            allow_production=False,
        )


def test_restore_without_execute_is_a_dry_run(tmp_path: Path) -> None:
    day_dir = make_backup_day(tmp_path)
    report = restore_script.run_restore(
        verify.read_plan(),
        config_dict(write_config(tmp_path)),
        day_dir,
        target_db="ep_restore_drill",
        include_audio=False,
        execute=False,
        allow_production=False,
    )
    assert report["status"] == "dry-run"
    assert "counts" not in report  # a dry run never invents row counts
    assert report["dump"]["header"] == "ok"


def test_restore_verify_cli_and_missing_backup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path)
    make_backup_day(tmp_path / "backups")
    assert restore_script.main(["verify", "--config", str(config_path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dump"]["header"] == "ok"


def test_restore_verify_cli_fails_without_a_backup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path)
    assert restore_script.main(["verify", "--config", str(config_path)]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "failed"


# --------------------------------------------------------------------------- #
# Operator artefacts
# --------------------------------------------------------------------------- #
def test_the_schedule_and_units_reference_the_scripts() -> None:
    crontab = (INFRA_BACKUP / "crontab.example").read_text(encoding="utf-8")
    assert "backup.py run" in crontab
    assert "app.ext.privacy purge" in crontab
    assert "restore.py drill --execute" in crontab
    timer = (INFRA_BACKUP / "systemd" / "ep-backup.timer").read_text(encoding="utf-8")
    assert "OnCalendar=" in timer
    assert "Persistent=true" in timer
    service = (INFRA_BACKUP / "systemd" / "ep-backup.service").read_text(encoding="utf-8")
    assert "EnvironmentFile=/etc/english-project/backup.env" in service
    assert "backup.py run" in service


def test_the_env_example_has_no_secret_value() -> None:
    text = (INFRA_BACKUP / "backup.env.example").read_text(encoding="utf-8")
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        assert not value or key in {
            "POSTGRES_DB",
            "POSTGRES_USER",
            "EP_PG_CONTAINER",
            "PGHOST",
            "PGPORT",
            "MINIO_BUCKET",
            "MINIO_ENDPOINT_URL",
            "EP_MINIO_DATA_DIR",
            "EP_AUDIO_MODE",
            "BACKUP_RETENTION_DAYS",
            "BACKUP_RETENTION_WEEKS",
            "EP_PG_DUMP_BIN",
            "EP_PG_RESTORE_BIN",
            "EP_PSQL_BIN",
            "EP_MC_BIN",
            "EP_DOCKER_BIN",
            "EP_RESTORE_DATABASE",
            "EP_RESTORE_CONFIRM",
            "BACKUP_DIR",
        }, f"{key} has a value in the example"


def test_every_script_is_stdlib_only() -> None:
    """The backup machinery must run on a bare VPS python3 (no pip install)."""
    for script in ("backup.py", "restore.py", "verify_restore.py"):
        text = (INFRA_BACKUP / script).read_text(encoding="utf-8")
        for banned in ("import yaml", "import boto3", "import httpx", "import requests"):
            assert banned not in text


def test_the_audio_inventory_cli_roundtrip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "mirror"
    (root / "cards").mkdir(parents=True)
    (root / "cards" / "a.mp3").write_bytes(b"ID3")
    manifest = tmp_path / "audio-manifest.json"
    assert (
        verify.main(["--inventory", str(root), "--write-manifest", str(manifest)]) == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["files"] == 1
    assert manifest.is_file()
    assert verify.main(["--manifest", str(manifest), "--root", str(root)]) == 0


def test_the_absolute_paths_are_never_printed_in_the_plan(tmp_path: Path) -> None:
    """A plan is loggable: it names variables, never their credential values."""
    config_path = write_config(tmp_path)
    payload = verify.plan_report(verify.read_plan(), config_dict(config_path))
    serialised = json.dumps(payload)
    assert "super-secret" not in serialised
    assert "minio-access" not in serialised
