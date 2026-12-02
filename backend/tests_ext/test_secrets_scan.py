"""Secret-scan gate of the repository (ROADMAP §7 T9.2).

The `secrets` job of ``.github/workflows/ci.yml`` is the CI enforcement of the
"zero secrets in git" rule.  This suite reads the workflow and the gitleaks
configuration as data and checks the properties that are easy to lose in a later
edit:

* the scan runs **twice**: through gitleaks-action (event range, PR comment) and
  through the pinned gitleaks binary with ``--log-opts=--all`` (whole history);
* the binary is pinned by version **and** SHA-256, and the digest matches the
  version (bumping one without the other fails here, before CI);
* the action is pinned by a full commit SHA and the job has the minimum
  permissions and a timeout (the ruleset requires it);
* the gitleaks config extends the default rules and allowlists only documented
  placeholders — never a whole path, because a real key pasted into a test must
  still fail the gate.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
CONFIG = REPO_ROOT / ".gitleaks.toml"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ACTION_SHA_RE = re.compile(r"@[0-9a-f]{40}\b")
SHA256_PINNED_RELEASES = {
    "8.24.3": "9991e0b2903da4c8f6122b5c3186448b927a5da4deef1fe45271c3793f4ee29c",
}


def workflow() -> dict[str, Any]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def secrets_job() -> dict[str, Any]:
    return workflow()["jobs"]["secrets"]


def steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    return list(job.get("steps") or [])


def find_step(job: dict[str, Any], needle: str) -> dict[str, Any]:
    for step in steps(job):
        haystack = " ".join(
            str(step.get(key) or "") for key in ("name", "uses", "run", "env")
        )
        if needle in haystack:
            return step
    raise AssertionError(f"step with {needle!r} not found")


def test_the_secrets_job_runs_two_scans() -> None:
    job = secrets_job()
    uses = [str(step.get("uses") or "") for step in steps(job)]
    assert any("gitleaks/gitleaks-action@" in use for use in uses)
    full_history = find_step(job, "Secret scan (whole history)")
    script = str(full_history["run"])
    assert "--log-opts=\"--all\"" in script
    assert "sha256sum -c -" in script
    assert "gitleaks git" in script


def test_the_secrets_job_reads_the_whole_history() -> None:
    checkout = next(
        step for step in steps(secrets_job()) if "actions/checkout@" in str(step.get("uses"))
    )
    assert int(checkout["with"]["fetch-depth"]) == 0


def test_the_gitleaks_binary_is_pinned_by_version_and_digest() -> None:
    step = find_step(secrets_job(), "Secret scan (whole history)")
    env = step["env"]
    version = str(env["GITLEAKS_VERSION"])
    digest = str(env["GITLEAKS_SHA256"]).lower()
    assert SHA256_RE.match(digest)
    assert version in SHA256_PINNED_RELEASES, "record the release digest in this test"
    assert digest == SHA256_PINNED_RELEASES[version]
    assert "gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz" in str(step["run"])


def test_the_action_is_pinned_by_commit_and_the_job_is_bounded() -> None:
    job = secrets_job()
    action = find_step(job, "gitleaks/gitleaks-action@")
    assert ACTION_SHA_RE.search(str(action["uses"]))
    assert int(job["timeout-minutes"]) >= 10
    for step in steps(job):
        if "uses" in step:
            assert ACTION_SHA_RE.search(str(step["uses"])), step


def test_the_secrets_job_has_minimum_permissions() -> None:
    permissions = secrets_job()["permissions"]
    assert permissions == {"contents": "read", "pull-requests": "read"}


def test_the_merge_gate_depends_on_the_secret_scan() -> None:
    build = workflow()["jobs"]["build"]
    assert "secrets" in list(build["needs"])


def test_the_config_extends_the_default_rules() -> None:
    payload = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
    assert payload["extend"]["useDefault"] is True
    assert payload["title"]


def test_the_config_allowlists_only_documented_placeholders() -> None:
    payload = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
    # Gitleaks 8 reads the global allowlist from the singular ``[allowlist]`` table;
    # an array of ``[[allowlists]]`` is silently ignored (that bug let the synthetic
    # fixtures through the scan once).  Accept the legacy array only for older
    # configs, and always require an explicit allowlist to exist.
    allowlists = list(payload.get("allowlists") or [])
    global_allowlist = payload.get("allowlist")
    if isinstance(global_allowlist, dict):
        allowlists.append(global_allowlist)
    assert allowlists, "at least one explicit allowlist is expected"
    for entry in allowlists:
        assert str(entry.get("description") or "").strip()
        # A whole path is not a placeholder: real keys in tests must still fail.
        assert "paths" not in entry
        for pattern in entry.get("regexes") or []:
            re.compile(pattern)  # a broken regex is a broken gate
        for commit in entry.get("commits") or []:
            assert re.fullmatch(r"[0-9a-f]{40}", str(commit)), (
                "allowlist a historical commit only by its full SHA, never by path"
            )


def test_the_workflow_scans_with_the_repository_config() -> None:
    action = find_step(secrets_job(), "gitleaks/gitleaks-action@")
    assert action["env"]["GITLEAKS_CONFIG"].endswith("/.gitleaks.toml")
    assert action["env"]["GITLEAKS_VERSION"] == "8.24.3"


def test_the_config_file_is_versioned_and_not_ignored() -> None:
    assert CONFIG.is_file()
    root_ignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".gitleaks.toml" not in root_ignore.splitlines()
