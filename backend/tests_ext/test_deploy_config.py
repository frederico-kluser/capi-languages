"""Daily-use deployment configuration (ROADMAP §7 T9.2), statically validated.

Docker is not available on this machine, so the deployment is validated as data:
both compose files parse, the override builds the fork images instead of pulling
the upstream ones, every extension service sees ``config/``/``content/`` and the
same database, the worker command matches the registered groups exactly, Caddy
routes the API and the frontend, and no credential is written literally in the
repository.

What this cannot prove is that the containers boot; that stays in the T9.2 note
as the pending human drill (there is no Docker daemon on this machine).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
BASE_COMPOSE = REPO_ROOT / "docker-compose.yml"
OVERRIDE_COMPOSE = REPO_ROOT / "docker-compose.override.yml"
CADDYFILE = REPO_ROOT / "infra" / "caddy" / "Caddyfile"
BACKEND_DOCKERFILE = REPO_ROOT / "infra" / "docker" / "backend.Dockerfile"
ENV_EXAMPLE = REPO_ROOT / ".env.example"

SECRET_SUFFIXES = ("PASSWORD", "SECRET", "KEY", "TOKEN", "AUTHORIZATION")


def looks_secret(name: str) -> bool:
    """True for an environment name whose value must never be a literal secret."""
    upper = name.upper()
    if upper.endswith(("_MINUTES", "_SECONDS", "_DAYS", "_HOURS")):
        return False
    return upper.endswith(SECRET_SUFFIXES) or "API_KEY" in upper or "ACCESS_KEY" in upper


def load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def services(path: Path) -> dict[str, Any]:
    payload = load(path).get("services") or {}
    assert isinstance(payload, dict)
    return payload


def merged(name: str) -> dict[str, Any]:
    """The override view of one service (override wins, base fills the rest)."""
    combined = dict(services(BASE_COMPOSE).get(name) or {})
    combined.update(services(OVERRIDE_COMPOSE).get(name) or {})
    return combined


# --------------------------------------------------------------------------- #
# Both compose files
# --------------------------------------------------------------------------- #
def test_both_compose_files_are_valid_yaml() -> None:
    for path in (BASE_COMPOSE, OVERRIDE_COMPOSE):
        payload = load(path)
        assert isinstance(payload.get("services"), dict)
        assert payload["services"], f"{path.name} declares services"


def test_the_override_keeps_the_upstream_services_working() -> None:
    base = set(services(BASE_COMPOSE))
    assert base == {"postgres", "redis", "backend", "frontend", "kokoro", "whisper"}
    override = services(OVERRIDE_COMPOSE)
    assert set(override) == {
        "postgres",
        "minio",
        "backend",
        "workers",
        "scheduler",
        "voice-engine",
        "capt-local",
        "caddy",
        "frontend",
    }


def test_the_override_profiles_are_documented_and_opt_in() -> None:
    override = services(OVERRIDE_COMPOSE)
    assert override["minio"]["profiles"] == ["ext"]
    assert override["workers"]["profiles"] == ["ext"]
    assert override["scheduler"]["profiles"] == ["ext"]
    assert override["caddy"]["profiles"] == ["ext"]
    assert override["voice-engine"]["profiles"] == ["voice"]
    assert override["capt-local"]["profiles"] == ["capt"]
    header = OVERRIDE_COMPOSE.read_text(encoding="utf-8")
    for profile in ("--profile ext", "--profile voice", "--profile capt"):
        assert profile in header


# --------------------------------------------------------------------------- #
# The fork images
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("service", ["backend", "workers", "frontend"])
def test_the_deploy_builds_the_fork_images(service: str) -> None:
    definition = merged(service)
    assert definition["build"], f"{service} must be built from this checkout"
    assert definition["pull_policy"] == "build"
    dockerfile = Path(str(definition["build"]["dockerfile"]))
    assert (REPO_ROOT / dockerfile).is_file(), dockerfile


def test_the_backend_image_has_the_extension_dependencies() -> None:
    text = BACKEND_DOCKERFILE.read_text(encoding="utf-8")
    assert "backend/requirements-ext.txt" in text
    assert "packages/llm_router" in text
    assert "EP_REPO_ROOT=/" in text
    assert "postgresql-client" in text


def test_the_extension_services_read_the_generated_trees() -> None:
    for service in ("backend", "workers"):
        definition = merged(service)
        mounts = [str(mount) for mount in definition.get("volumes") or []]
        assert any(mount.endswith(":/config:ro") for mount in mounts)
        assert any(mount.endswith(":/content:ro") for mount in mounts)
        assert definition["environment"]["EP_REPO_ROOT"] == "/"
        assert definition["env_file"] == [".env"]


def test_the_extension_services_share_the_upstream_database_and_redis() -> None:
    backend_env = merged("backend")["environment"]
    workers_env = merged("workers")["environment"]
    assert "DATABASE_URL" not in backend_env  # inherited from the upstream service
    assert workers_env["DATABASE_URL"].startswith("postgresql+asyncpg://")
    assert workers_env["REDIS_URL"].startswith("redis://:")
    assert backend_env["MINIO_ENDPOINT"] == workers_env["MINIO_ENDPOINT"] == "minio:9000"


def test_the_worker_command_lists_every_registered_group() -> None:
    from app.ext.workers.__main__ import GROUPS

    command = str(merged("workers")["command"])
    listed_text = command.replace("\n", " ")
    for group in GROUPS:
        assert group in listed_text, f"worker group {group!r} is not started by compose"
    assert "--groups" in command
    assert "audio_retention" in listed_text


def test_the_scheduler_service_publishes_the_canonical_ticks() -> None:
    # Issue #18: the scheduler is the producer of daily.tick/weekly.tick/cefr.audit.
    # The assertions keep the deployment (build, command, profile, event contract)
    # from silently regressing.
    definition = merged("scheduler")
    assert definition["build"]["dockerfile"] == "infra/docker/backend.Dockerfile"
    assert definition["build"]["context"] == "."
    assert definition["pull_policy"] == "build"
    assert str(definition["command"]).strip() == "python -m app.ext.scheduler run"
    assert definition["restart"] == "unless-stopped"
    assert definition["env_file"] == [".env"]
    environment = definition["environment"]
    assert environment["EP_REPO_ROOT"] == "/"
    assert environment["EP_EVENT_TRANSPORT"] == "redis_streams"
    assert environment["REDIS_URL"].startswith("redis://:")
    assert environment["DATABASE_URL"].startswith("postgresql+asyncpg://")
    assert environment["EP_SCHEDULER_ENABLED"] == "${EP_SCHEDULER_ENABLED:-true}"
    assert environment["EP_SCHEDULER_POLL_S"] == "${EP_SCHEDULER_POLL_S:-30}"
    assert definition["depends_on"]["redis"]["condition"] == "service_healthy"
    mounts = [str(mount) for mount in definition.get("volumes") or []]
    assert any(mount.endswith(":/packages:ro") for mount in mounts)


def test_the_event_contract_is_mounted_in_every_event_service() -> None:
    # The bus resolves packages/contracts/events.yaml under EP_REPO_ROOT=/; the
    # image only carries backend/, so every service that publishes or consumes
    # an event needs the generated contract mounted.
    for service in ("backend", "workers", "scheduler"):
        mounts = [str(mount) for mount in merged(service).get("volumes") or []]
        assert any(mount.endswith(":/packages:ro") for mount in mounts), service


def test_the_scheduler_cli_module_exists() -> None:
    module = REPO_ROOT / "backend" / "app" / "ext" / "scheduler" / "__main__.py"
    assert module.is_file()
    text = module.read_text(encoding="utf-8")
    assert "def main(" in text
    assert "app.ext.scheduler" in text


# --------------------------------------------------------------------------- #
# No plaintext secrets
# --------------------------------------------------------------------------- #
def test_no_credential_default_is_written_literally() -> None:
    text = OVERRIDE_COMPOSE.read_text(encoding="utf-8")
    assert "minioadmin" not in text
    assert "CHANGE_ME" not in text
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, _, value = stripped.partition(":")
        if not looks_secret(key):
            continue
        assert value.strip().startswith("${"), f"{stripped!r} is a literal credential"


def test_the_minio_credentials_are_required_not_defaulted() -> None:
    environment = services(OVERRIDE_COMPOSE)["minio"]["environment"]
    assert "${MINIO_ACCESS_KEY:?" in environment["MINIO_ROOT_USER"]
    assert "${MINIO_SECRET_KEY:?" in environment["MINIO_ROOT_PASSWORD"]


def test_the_service_token_is_required_by_the_extension_services() -> None:
    for service in ("backend", "workers"):
        value = merged(service)["environment"]["EP_SERVICE_TOKEN"]
        assert "${EP_SERVICE_TOKEN:?" in value


# --------------------------------------------------------------------------- #
# Caddy and the optional services
# --------------------------------------------------------------------------- #
def test_caddy_routes_the_api_and_the_frontend() -> None:
    assert CADDYFILE.read_text(encoding="utf-8").startswith("#")
    text = CADDYFILE.read_text(encoding="utf-8")
    assert "reverse_proxy backend:8000" in text
    assert "reverse_proxy frontend:3000" in text
    assert "{$EP_SITE_ADDRESS}" in text
    assert "Strict-Transport-Security" in text
    definition = services(OVERRIDE_COMPOSE)["caddy"]
    assert definition["environment"]["EP_SITE_ADDRESS"] == "${EP_SITE_ADDRESS:-localhost}"
    assert "./infra/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" in definition["volumes"]


def test_caddy_publishes_the_configured_ports() -> None:
    definition = services(OVERRIDE_COMPOSE)["caddy"]
    ports = [str(port) for port in definition["ports"]]
    assert any("EP_HTTP_PORT" in port and ":80" in port for port in ports)
    assert any("EP_HTTPS_PORT" in port and ":443" in port for port in ports)


def test_the_voice_engine_builds_the_livekit_worker_image() -> None:
    definition = services(OVERRIDE_COMPOSE)["voice-engine"]
    dockerfile = REPO_ROOT / str(definition["build"]["dockerfile"])
    assert dockerfile.name == "Dockerfile"
    assert dockerfile.parent.name == "livekit"
    assert definition["environment"]["EP_BACKEND_INTERNAL_URL"] == "http://backend:8000"


def test_the_optional_capt_service_has_a_container_and_a_dockerfile() -> None:
    definition = services(OVERRIDE_COMPOSE)["capt-local"]
    assert definition["build"]["context"] == "./services/capt-local"
    dockerfile = REPO_ROOT / "services" / "capt-local" / "Dockerfile"
    text = dockerfile.read_text(encoding="utf-8")
    assert "espeak-ng" in text
    assert "capt-local" in text
    assert definition["environment"]["EP_CAPT_LOCAL_HOST"] == "0.0.0.0"


# --------------------------------------------------------------------------- #
# The env contract
# --------------------------------------------------------------------------- #
def test_the_env_example_documents_the_deployment_variables() -> None:
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    for name in (
        "EP_SITE_ADDRESS",
        "EP_ACME_EMAIL",
        "EP_HTTP_PORT",
        "EP_HTTPS_PORT",
        "MINIO_ACCESS_KEY",
        "MINIO_SECRET_KEY",
        "EP_SERVICE_TOKEN",
        "EP_CAPT_LOCAL_PORT",
        "EP_SCHEDULER_ENABLED",
        "EP_SCHEDULER_POLL_S",
    ):
        assert f"{name}=" in text, name


def test_the_env_example_has_no_secret_value() -> None:
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    placeholders = {
        "CHANGE_ME_DB_PASSWORD",
        "CHANGE_ME_REDIS_PASSWORD",
        "CHANGE_ME_SECRET_KEY",
        "CHANGE_ME_SERVICE_TOKEN",
    }
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        if not looks_secret(key):
            continue
        assert value in ("",) or value in placeholders, f"{key} carries a value"


def test_the_build_context_never_contains_a_secret() -> None:
    text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    lines = {line.strip() for line in text.splitlines()}
    assert ".env" in lines
    assert "infra/backup/backup.env" in lines
    assert ".git" in lines
    assert "!.env.example" in lines
