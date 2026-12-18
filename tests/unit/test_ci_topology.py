"""The CI topology contract and the nightly policy.

These tests pin the PR job graph, its runners, its ceilings, the lightweight
sync, the two coverage gates, and the title gate against the workflows
themselves, not against their own previous text. The ceilings and thresholds
are the budgets this project commits to: changing one is a deliberate budget
change, so the constant and the workflow move in the same commit.

``release.yml`` is pinned by digest so a CI topology change cannot quietly
rewrite the release gate; if a release change is intentional, update the pin in
the same commit.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"
CI = WORKFLOW_DIR / "ci.yml"
NIGHTLY = WORKFLOW_DIR / "nightly.yml"
RELEASE = WORKFLOW_DIR / "release.yml"
LINUX_BUNDLE = WORKFLOW_DIR / "linux-bundle.yml"
WINDOWS_BUNDLE = WORKFLOW_DIR / "windows-bundle.yml"
PR_TITLE = WORKFLOW_DIR / "pr-title.yml"

PINS = WORKFLOW_DIR / "pins.yml"
REHEARSAL = WORKFLOW_DIR / "release-rehearsal.yml"

# The lightweight sync: "uv sync --frozen --no-install-package torch
# --no-install-package torchaudio --no-install-package demucs".
LIGHTWEIGHT_SYNC = (
    "uv sync --frozen --no-install-package torch "
    "--no-install-package torchaudio --no-install-package demucs"
)

# The job -> (runner, ceiling in minutes) table the PR workflow must match.
CI_JOBS: dict[str, tuple[str, int]] = {
    "lint": ("ubuntu-24.04", 5),
    "unit-linux": ("ubuntu-24.04", 5),
    "unit-windows": ("windows-2022", 5),
    "integration-linux": ("ubuntu-22.04", 12),
    "integration-windows": ("windows-2022", 25),
    "ui-linux": ("ubuntu-24.04", 5),
    "licensing": ("ubuntu-24.04", 5),
    "coverage": ("ubuntu-24.04", 3),
    "frozen-linux": ("ubuntu-22.04", 15),
}

# Unit and UI run without the heavy stack, and so does the
# Windows integration job.
LIGHTWEIGHT_JOBS = ("unit-linux", "unit-windows", "ui-linux", "integration-windows")
# The full lock is installed by integration-linux, licensing, and frozen-linux.
FULL_SYNC_JOBS = ("integration-linux", "licensing", "frozen-linux")

# The coverage job's two commands.
CORE_COVERAGE_INCLUDE = (
    "src/stemforge/domain/*,src/stemforge/jobs/*,src/stemforge/artifacts.py,"
    "src/stemforge/pipeline/*,src/stemforge/engines/*,src/stemforge/settings.py,"
    "src/stemforge/application/*,src/stemforge/worker_protocol.py,"
    "src/stemforge/errors.py"
)
COVERAGE_PRODUCERS = {
    "unit-linux": ".coverage.unit-linux",
    "integration-linux": ".coverage.integration-linux",
    "ui-linux": ".coverage.ui-linux",
}

# Recorded topology for the release workflow.
RELEASE_WORKFLOW_SHA256 = "9cd159b1dd2990561569c755c5d5ed971e0c936ad709d84515d2819b5a537b5c"


def _load(path: Path) -> dict[str, Any]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict), path
    return payload


def _triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    # PyYAML parses the bare ``on`` key as boolean True under YAML 1.1.
    triggers = workflow.get("on", workflow.get(True))
    assert isinstance(triggers, dict)
    return triggers


def _steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    steps = job.get("steps")
    assert isinstance(steps, list), job
    return steps


def _commands(job: dict[str, Any]) -> list[str]:
    return [step["run"] for step in _steps(job) if isinstance(step.get("run"), str)]


def _flat(job: dict[str, Any]) -> str:
    """One normalized string per job, for substring assertions."""
    return " ".join(
        yaml.safe_dump(job, sort_keys=False).replace("\\", " ").split(),
    )


def _uploads(job: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        step
        for step in _steps(job)
        if str(step.get("uses", "")).startswith("actions/upload-artifact")
    ]


def _chain_minutes(jobs: dict[str, Any], name: str) -> int:
    job = jobs[name]
    needs = job.get("needs", [])
    if isinstance(needs, str):
        needs = [needs]
    return int(job["timeout-minutes"]) + max(
        (_chain_minutes(jobs, need) for need in needs), default=0
    )


@pytest.fixture(scope="module")
def ci() -> dict[str, Any]:
    return _load(CI)


@pytest.fixture(scope="module")
def nightly() -> dict[str, Any]:
    return _load(NIGHTLY)


@pytest.fixture(scope="module")
def linux_bundle() -> dict[str, Any]:
    return _load(LINUX_BUNDLE)


@pytest.fixture(scope="module")
def windows_bundle() -> dict[str, Any]:
    return _load(WINDOWS_BUNDLE)


@pytest.fixture(scope="module")
def pr_title() -> dict[str, Any]:
    return _load(PR_TITLE)


# ---------------------------------------------------------------------------
# Every workflow parses and only release.yml talks to the release API
# ---------------------------------------------------------------------------


def test_every_workflow_file_parses() -> None:
    paths = sorted(WORKFLOW_DIR.glob("*.yml"))
    assert {path.name for path in paths} >= {"ci.yml", "nightly.yml", "release.yml"}
    for path in paths:
        workflow = _load(path)
        assert isinstance(workflow.get("jobs"), dict), path


def test_every_setup_uv_pin_matches_the_supported_python_minor() -> None:
    from scripts.generate_notices import python_minor

    minor = python_minor(REPO_ROOT)
    pins = 0
    for path in sorted(WORKFLOW_DIR.glob("*.yml")):
        workflow = _load(path)
        for job in workflow.get("jobs", {}).values():
            for step in job.get("steps", []):
                if not str(step.get("uses", "")).startswith("astral-sh/setup-uv"):
                    continue
                pins += 1
                version = step.get("with", {}).get("python-version")
                assert version == minor, f"{path}: setup-uv pins {version!r}, expected {minor!r}"
    assert pins > 0


@pytest.mark.parametrize(
    "path",
    [CI, NIGHTLY, LINUX_BUNDLE, WINDOWS_BUNDLE, PINS, REHEARSAL],
    ids=["ci", "nightly", "linux-bundle", "windows-bundle", "pins", "rehearsal"],
)
def test_only_the_release_workflow_publishes(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for forbidden in ("gh release", "--draft=false", "release upload"):
        assert forbidden not in text, (path.name, forbidden)


# ---------------------------------------------------------------------------
# pr-title.yml: the required title check
# ---------------------------------------------------------------------------


def test_pr_title_runs_only_on_pull_request_events(pr_title: dict[str, Any]) -> None:
    # GitHub reports the blocked event at dispatch, with no job and no log, so
    # only a local pin can surface the mistake before a pull request waits on
    # a check that never reports.
    triggers = _triggers(pr_title)
    assert set(triggers) == {"pull_request"}
    assert triggers["pull_request"]["types"] == [
        "opened",
        "reopened",
        "edited",
        "synchronize",
    ]


def test_pr_title_keeps_the_required_check_name(pr_title: dict[str, Any]) -> None:
    # The main ruleset requires this exact context, so a renamed job would
    # leave every pull request waiting on a check that never reports.
    assert pr_title["jobs"]["main"]["name"] == "Validate PR title"


# ---------------------------------------------------------------------------
# ci.yml: the nine jobs, runners, and ceilings
# ---------------------------------------------------------------------------


def test_ci_has_exactly_the_nine_jobs(ci: dict[str, Any]) -> None:
    assert set(ci["jobs"]) == set(CI_JOBS)


def test_ci_runners_and_ceilings_are_pinned(ci: dict[str, Any]) -> None:
    for name, (runner, ceiling) in CI_JOBS.items():
        job = ci["jobs"][name]
        assert job["runs-on"] == runner, name
        assert job["timeout-minutes"] == ceiling, name


def test_ci_jobs_run_in_parallel_except_the_coverage_join(ci: dict[str, Any]) -> None:
    jobs = ci["jobs"]
    for name, job in jobs.items():
        if name == "coverage":
            assert set(job["needs"]) == set(COVERAGE_PRODUCERS)
        else:
            assert "needs" not in job, name


def test_the_pr_wall_stays_under_thirty_minutes_by_construction(ci: dict[str, Any]) -> None:
    jobs = ci["jobs"]
    longest = max(_chain_minutes(jobs, name) for name in jobs)
    assert longest < 30, longest


def test_ci_keeps_its_push_and_pull_request_triggers(ci: dict[str, Any]) -> None:
    triggers = _triggers(ci)
    assert triggers["push"]["branches"] == ["main"]
    assert "pull_request" in triggers


# ---------------------------------------------------------------------------
# ci.yml: the lightweight sync and the marker strings
# ---------------------------------------------------------------------------


def test_lightweight_jobs_skip_torch_torchaudio_and_demucs(ci: dict[str, Any]) -> None:
    for name in LIGHTWEIGHT_JOBS:
        commands = _commands(ci["jobs"][name])
        assert LIGHTWEIGHT_SYNC in commands, name
        assert not any("--group build" in command for command in commands), name


def test_full_sync_jobs_install_the_whole_lock(ci: dict[str, Any]) -> None:
    for name in FULL_SYNC_JOBS:
        commands = _commands(ci["jobs"][name])
        assert not any("--no-install-package" in command for command in commands), name
        assert any(command.startswith("uv sync --frozen") for command in commands), name


def test_each_test_job_selects_its_own_marker(ci: dict[str, Any]) -> None:
    expected = {
        "unit-linux": "unit",
        "unit-windows": "unit",
        "ui-linux": "ui",
        "integration-linux": "integration",
        "integration-windows": "integration and not slow",
    }
    for name, marker in expected.items():
        commands = _commands(ci["jobs"][name])
        matches = [
            command for command in commands if "-m pytest" in command or "pytest -m" in command
        ]
        assert matches, name
        assert any(
            command.replace('"', "").rstrip().endswith(f"-m {marker}") for command in matches
        ), (name, matches)
    # Windows integration must never collect the torch/demucs ``slow`` layer.
    integration_windows = _flat(ci["jobs"]["integration-windows"])
    assert '-m "integration and not slow"' in integration_windows


def test_lint_keeps_every_coverage_gate(ci: dict[str, Any]) -> None:
    text = _flat(ci["jobs"]["lint"])
    for gate in (
        "uv run ruff format --check .",
        "uv run ruff check .",
        "uv run mypy src/stemforge",
        "uv run lint-imports",
        "uv lock --check",
        "shellcheck -x",
    ):
        assert gate in text, gate


def test_licensing_runs_the_notice_gates(ci: dict[str, Any]) -> None:
    text = _flat(ci["jobs"]["licensing"])
    assert "generate_notices.py --check-release" in text
    assert "generate_notices.py --check" in text
    # The notice tests need the full installed metadata, so they live here
    # rather than in the torch-free unit jobs.
    assert "pytest -m licensing" in text


def test_windows_unit_parses_every_powershell_source(ci: dict[str, Any]) -> None:
    job = ci["jobs"]["unit-windows"]
    steps = [
        step for step in _steps(job) if "scripts/check_powershell.py" in str(step.get("run", ""))
    ]
    assert len(steps) == 1
    assert steps[0]["name"] == "Parse every PowerShell script and inline workflow step"
    assert steps[0]["shell"] == "pwsh"
    # The parser owns the shape of every source, so the workflow carries no
    # second copy of the ParseFile loop to drift from it.
    assert "ParseFile" not in _flat(job)


def test_windows_integration_analyses_powershell_and_preflights(ci: dict[str, Any]) -> None:
    text = _flat(ci["jobs"]["integration-windows"])
    assert "Invoke-ScriptAnalyzer" in text
    assert "-Severity Error" in text
    assert "packaging/windows/*.ps1" in text
    assert "--preflight" in text
    assert "--json" in text


def test_windows_integration_fails_closed_when_the_vendor_build_fails(
    ci: dict[str, Any],
) -> None:
    job = ci["jobs"]["integration-windows"]
    text = _flat(job)
    assert "packaging/vendor.lock.json" in text  # the existing vendor cache key
    # The vendor set is fetched once and then verified, exactly like the bundles,
    # and a failed build exits instead of falling through to the tests.
    fetch_steps = [step for step in _steps(job) if "vendor-fetch.ps1" in str(step.get("run", ""))]
    assert len(fetch_steps) == 2
    for step in fetch_steps:
        assert "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }" in str(step["run"])
    assert "-VerifyOnly" in text


def test_frozen_linux_is_the_linux_smoke_only(ci: dict[str, Any]) -> None:
    job = ci["jobs"]["frozen-linux"]
    text = _flat(job)
    # The PR gate builds the onedir only; the compressed release archives are
    # too expensive for every PR and belong to linux-bundle.yml.
    assert "packaging/linux/build.sh --bundle-only" in text
    assert "packaging/linux/smoke-test.sh" in text
    assert "package.sh" not in text
    assert "AppImage" not in text


# ---------------------------------------------------------------------------
# ci.yml: the combined coverage gate
# ---------------------------------------------------------------------------


def test_coverage_producers_write_a_per_job_data_file(ci: dict[str, Any]) -> None:
    for name, data_file in COVERAGE_PRODUCERS.items():
        job = ci["jobs"][name]
        assert job["env"]["COVERAGE_FILE"] == data_file, name
        uploads = _uploads(job)
        assert len(uploads) == 1, name
        upload = uploads[0]
        assert upload["with"]["name"] == f"coverage-{name}"
        assert upload["with"]["path"] == data_file
        assert upload["with"]["retention-days"] == 7
        # upload-artifact v4 skips dotfiles unless this is explicit.
        assert upload["with"]["include-hidden-files"] is True
        assert "coverage run -m pytest" in _flat(job), name


def test_coverage_downloads_combines_and_enforces_both_thresholds(
    ci: dict[str, Any],
) -> None:
    job = ci["jobs"]["coverage"]
    steps = _steps(job)
    downloads = [
        step for step in steps if str(step.get("uses", "")).startswith("actions/download-artifact")
    ]
    assert len(downloads) == 1
    assert downloads[0]["with"]["pattern"] == "coverage-*"
    assert downloads[0]["with"]["merge-multiple"] is True

    commands = " ".join(" ".join(command.split()) for command in _commands(job))
    commands = commands.replace("\\", " ")
    assert "coverage combine" in commands
    assert "--fail-under=85" in commands
    assert f'--include="{CORE_COVERAGE_INCLUDE}"' in commands
    assert "--fail-under=70" in commands
    overall = [command for command in _commands(job) if "--fail-under=70" in command]
    assert overall
    assert all("--include=" not in command for command in overall)


# ---------------------------------------------------------------------------
# nightly.yml: 03:00 UTC, two frozen separation jobs, evidence only
# ---------------------------------------------------------------------------


def test_nightly_runs_at_three_utc_and_never_on_prs_or_pushes(
    nightly: dict[str, Any],
) -> None:
    triggers = _triggers(nightly)
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert [entry["cron"] for entry in triggers["schedule"]] == ["0 3 * * *"]


def test_nightly_has_exactly_the_two_frozen_separation_jobs(
    nightly: dict[str, Any],
) -> None:
    assert set(nightly["jobs"]) == {
        "linux-frozen-separation",
        "windows-frozen-separation",
    }


def test_nightly_reuses_the_bundle_workflows_with_the_release_ceilings(
    nightly: dict[str, Any],
) -> None:
    linux = nightly["jobs"]["linux-frozen-separation"]
    windows = nightly["jobs"]["windows-frozen-separation"]

    assert linux["uses"] == "./.github/workflows/linux-bundle.yml"
    assert windows["uses"] == "./.github/workflows/windows-bundle.yml"
    assert linux["with"] == {"separation": True, "timeout-minutes": 35}
    # Evidence only: never the portable ZIP or the Inno setup.
    assert windows["with"]["with_separation"] is True
    assert windows["with"]["upload_binaries"] is False
    assert windows["with"]["timeout-minutes"] == 50


def test_the_reusable_bundle_jobs_accept_the_ceiling(
    linux_bundle: dict[str, Any], windows_bundle: dict[str, Any]
) -> None:
    linux_inputs = _triggers(linux_bundle)["workflow_call"]["inputs"]
    windows_inputs = _triggers(windows_bundle)["workflow_call"]["inputs"]
    for inputs, ceiling in ((linux_inputs, 45), (windows_inputs, 35)):
        assert inputs["timeout-minutes"]["type"] == "number"
        assert inputs["timeout-minutes"]["default"] == ceiling

    linux_job = linux_bundle["jobs"]["bundle"]
    windows_job = windows_bundle["jobs"]["windows-bundle"]
    assert linux_job["runs-on"] == "ubuntu-22.04"
    assert windows_job["runs-on"] == "windows-2022"
    assert linux_job["timeout-minutes"] == "${{ inputs.timeout-minutes || 45 }}"
    assert windows_job["timeout-minutes"] == "${{ inputs.timeout-minutes || 35 }}"


def test_nightly_builds_and_runs_the_real_separation(
    nightly: dict[str, Any], linux_bundle: dict[str, Any], windows_bundle: dict[str, Any]
) -> None:
    assert nightly["permissions"] == {"contents": "read"}

    linux_text = _flat(linux_bundle["jobs"]["bundle"])
    assert "scripts/vendor-fetch.sh" in linux_text
    assert "packaging/linux/build.sh" in linux_text
    # The nightly keeps the full archive and AppImage path.
    assert "--bundle-only" not in linux_text
    assert "--install-model" in linux_text
    assert "--accept-model-licence" in linux_text
    assert "--smoke-separation" in linux_text or "--with-separation" in linux_text
    assert "--preflight --json" in linux_text
    assert "--appimage-extract-and-run" in linux_text

    windows_text = _flat(windows_bundle["jobs"]["windows-bundle"])
    assert "packaging/windows/build.ps1" in windows_text
    assert "smoke-test.ps1" in windows_text
    assert "-WithSeparation" in windows_text


def test_the_smoke_test_passes_the_separation_switch_as_a_bare_argument(
    windows_bundle: dict[str, Any],
) -> None:
    (step,) = [
        step
        for step in _steps(windows_bundle["jobs"]["windows-bundle"])
        if step.get("name") == "Smoke-test the frozen bundle"
    ]
    text = step["run"]

    # GitHub renders the boolean input as the word ``true``; a colon-bound
    # [switch] accepts only $true/$false/1/0 and fails to bind before the
    # script body runs, so the switch must travel as a bare argument.
    assert "-WithSeparation:" not in text
    assert "'${{ inputs.with_separation }}' -eq 'true'" in text
    assert "$arguments += '-WithSeparation'" in text
    assert "& powershell.exe @arguments" in text


def test_nightly_uploads_evidence_with_seven_day_retention(
    linux_bundle: dict[str, Any], windows_bundle: dict[str, Any]
) -> None:
    for job in (linux_bundle["jobs"]["bundle"], windows_bundle["jobs"]["windows-bundle"]):
        uploads = _uploads(job)
        assert uploads
        assert all(upload["with"]["retention-days"] == 7 for upload in uploads), job["name"]
    # The Windows bundle can upload the built binaries on a manual dispatch; the
    # nightly must pass ``upload_binaries: false`` so the release assets stay in
    # release.yml (asserted in the ceiling test above).


# ---------------------------------------------------------------------------
# release.yml is pinned by digest
# ---------------------------------------------------------------------------


def test_release_workflow_is_untouched() -> None:
    # Git checks out CRLF on the Windows runner; pin the LF bytes so the same
    # workflow has one digest on every OS.
    payload = RELEASE.read_bytes().replace(b"\r\n", b"\n")
    digest = hashlib.sha256(payload).hexdigest()
    assert digest == RELEASE_WORKFLOW_SHA256, (
        "release.yml changed: the release gate is pinned. If the change is intentional, "
        "update the pin here in the same commit and re-run the release-pipeline tests."
    )
