"""The durable-pin and release-rehearsal contracts.

Pinned external archives must survive upstream retention changes, every lock's
URLs must be cold-verifiable with size and SHA-256, and the scheduled checks
must run without publishing a GitHub Release.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from scripts import check_pins

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"
PINS_WORKFLOW = WORKFLOW_DIR / "pins.yml"
REHEARSAL_WORKFLOW = WORKFLOW_DIR / "release-rehearsal.yml"

MIRROR_PREFIX = (
    "https://github.com/alexmarincu/warblekit/releases/download/archive-pins-2026-12-18/"
)

EXPECTED_LABELS = {
    "vendor:ffmpeg:linux-x86_64",
    "vendor:ffmpeg:windows-x64",
    "vendor:ffprobe:linux-x86_64",
    "vendor:ffprobe:windows-x64",
    "vendor:deno:linux-x86_64",
    "vendor:deno:windows-x64",
    "vendor:rubberband:linux-x86_64",
    "vendor:libsndfile:windows-x64",
    "source_offer:ffmpeg",
    "source_offer:deno",
    "source_offer:rubberband",
    "source_offer:libsndfile",
    "appimage:tool",
    "appimage:runtime",
    "webview2:bootstrapper",
    "model:htdemucs",
    "model:htdemucs_ft",
    "model:htdemucs_6s",
}


class _PinHandler(http.server.BaseHTTPRequestHandler):
    payload = b"pinned payload"

    def do_GET(self) -> None:
        if self.path == "/missing":
            self.send_error(404)
            return
        body = self.payload
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def pin_server() -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PinHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _artifact(
    url: str,
    *,
    label: str = "test:artifact",
    size: int | None = None,
    sha256: str | None = None,
) -> Any:
    payload = _PinHandler.payload
    return check_pins.Artifact(
        label=label,
        url=url,
        filename="payload.bin",
        size=len(payload) if size is None else size,
        sha256=hashlib.sha256(payload).hexdigest() if sha256 is None else sha256,
    )


def _load(path: Path) -> dict[str, Any]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    triggers = workflow.get("on", workflow.get(True))
    assert isinstance(triggers, dict)
    return triggers


# ---------------------------------------------------------------------------
# check_pins.py
# ---------------------------------------------------------------------------


def test_collect_artifacts_covers_every_external_lock_and_deduplicates() -> None:
    artifacts = check_pins.collect_artifacts(REPO_ROOT)
    labels = {label for artifact in artifacts for label in artifact.label.split(" + ")}

    assert labels >= EXPECTED_LABELS
    assert len(artifacts) == 15
    assert len({artifact.url for artifact in artifacts}) == len(artifacts)
    for artifact in artifacts:
        assert artifact.url.startswith("https://")
        assert artifact.size > 0
        assert len(artifact.sha256) == 64
        assert artifact.filename


def test_ffmpeg_and_webview2_artifacts_point_at_the_project_mirror() -> None:
    artifacts = check_pins.collect_artifacts(REPO_ROOT)
    mirrored = [
        artifact
        for artifact in artifacts
        if artifact.label.startswith(("vendor:ffmpeg:", "vendor:ffprobe:", "webview2:"))
    ]

    assert len(mirrored) == 3
    for artifact in mirrored:
        assert artifact.url.startswith(MIRROR_PREFIX), artifact.label


def test_verify_artifact_cold_downloads_and_verifies(pin_server: str) -> None:
    url = f"{pin_server}/payload"
    result = check_pins.verify_artifact(_artifact(url), timeout=5)

    assert result.ok is True
    assert result.observed_size == len(_PinHandler.payload)
    assert result.observed_sha256 == hashlib.sha256(_PinHandler.payload).hexdigest()
    assert result.resolved_url == url
    assert result.detail == f"verified {len(_PinHandler.payload)} bytes"


def test_verify_artifact_reports_a_missing_download(pin_server: str) -> None:
    result = check_pins.verify_artifact(_artifact(f"{pin_server}/missing"), timeout=5)

    assert result.ok is False
    assert "download failed" in result.detail
    assert "404" in result.detail


def test_verify_artifact_fails_closed_on_hash_or_size_mismatch(pin_server: str) -> None:
    url = f"{pin_server}/payload"
    bad_hash = check_pins.verify_artifact(_artifact(url, sha256="0" * 64), timeout=5)
    bad_size = check_pins.verify_artifact(
        _artifact(url, size=len(_PinHandler.payload) + 1), timeout=5
    )

    assert bad_hash.ok is False
    assert "SHA-256 mismatch" in bad_hash.detail
    assert bad_hash.observed_sha256 == hashlib.sha256(_PinHandler.payload).hexdigest()
    assert bad_size.ok is False
    assert "size mismatch" in bad_size.detail


def test_verify_all_preserves_input_order(pin_server: str) -> None:
    artifacts = [
        _artifact(f"{pin_server}/first", label="test:first"),
        _artifact(f"{pin_server}/second", label="test:second"),
    ]
    ordered = check_pins.verify_all(artifacts, timeout=5, workers=1)

    assert [result.artifact.label for result in ordered] == ["test:first", "test:second"]
    assert all(result.ok for result in ordered)


def test_render_report_lists_failures_and_refresh_guidance() -> None:
    passed = check_pins.CheckResult(
        artifact=check_pins.Artifact(
            label="vendor:ok",
            url="https://example.invalid/ok.bin",
            filename="ok.bin",
            size=4,
            sha256="a" * 64,
        ),
        ok=True,
        detail="verified 4 bytes",
        observed_size=4,
        observed_sha256="a" * 64,
        elapsed_seconds=0.1,
    )
    failed = check_pins.CheckResult(
        artifact=check_pins.Artifact(
            label="vendor:missing",
            url="https://example.invalid/missing.bin",
            filename="missing.bin",
            size=4,
            sha256="b" * 64,
        ),
        ok=False,
        detail="download failed: HTTPError: 404",
        observed_size=0,
        observed_sha256=hashlib.sha256(b"").hexdigest(),
        elapsed_seconds=0.1,
    )

    report = check_pins.render_report([passed, failed], root=REPO_ROOT)

    assert "# Pin health report" in report
    assert "| FAIL | `vendor:missing` |" in report
    assert "Artifacts: 2" in report
    assert "Verified: 1" in report
    assert "Failed: 1" in report
    assert "Refresh the pin" in report


def test_collect_artifacts_rejects_a_non_https_pin(tmp_path: Path) -> None:
    (tmp_path / "packaging").mkdir(parents=True)
    lock = _load(REPO_ROOT / "packaging" / "vendor.lock.json")
    lock["components"]["ffmpeg"]["targets"]["linux-x86_64"]["url"] = (
        "http://example.invalid/ffmpeg.tar.xz"
    )
    (tmp_path / "packaging" / "vendor.lock.json").write_text(
        json.dumps(lock, indent=2), encoding="utf-8"
    )

    with pytest.raises(check_pins.PinConfigError, match="HTTPS URL"):
        check_pins.collect_artifacts(tmp_path)


# ---------------------------------------------------------------------------
# Workflows
# ---------------------------------------------------------------------------


def test_pins_workflow_is_scheduled_on_pin_changes_and_never_caches() -> None:
    workflow = _load(PINS_WORKFLOW)
    triggers = _triggers(workflow)
    paths = set(triggers["pull_request"]["paths"])

    assert [entry["cron"] for entry in triggers["schedule"]] == ["23 4 * * 1"]
    assert "workflow_dispatch" in triggers
    assert {
        "packaging/vendor.lock.json",
        "packaging/linux/appimage.lock.json",
        "packaging/windows/webview2.lock.json",
        "src/warblekit/models/models.lock.json",
        "scripts/check_pins.py",
    } <= paths
    text = PINS_WORKFLOW.read_text(encoding="utf-8")
    assert "actions/cache" not in text
    assert "scripts/check_pins.py" in text
    assert "gh issue create" in text
    assert "gh issue comment" in text
    assert "gh issue close" in text
    assert workflow["permissions"] == {"contents": "read", "issues": "write"}
    job = workflow["jobs"]["check"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert job["timeout-minutes"] == 20
    setup = next(
        step for step in job["steps"] if str(step.get("uses", "")).startswith("astral-sh/setup-uv")
    )
    assert setup["with"]["python-version"] == "3.14"


def test_release_rehearsal_runs_the_release_only_tooling_without_publishing() -> None:
    workflow = _load(REHEARSAL_WORKFLOW)
    triggers = _triggers(workflow)
    paths = set(triggers["pull_request"]["paths"])
    text = REHEARSAL_WORKFLOW.read_text(encoding="utf-8")

    assert [entry["cron"] for entry in triggers["schedule"]] == ["41 4 * * 1"]
    assert "workflow_dispatch" in triggers
    assert {
        "packaging/release.toml",
        "packaging/vendor.lock.json",
        "packaging/vendor/SOURCES.md",
        "scripts/fetch_sources.py",
        "scripts/generate_notices.py",
        "scripts/release_notes.py",
        "scripts/verify-release.sh",
        "src/warblekit/__init__.py",
        ".github/workflows/release.yml",
    } <= paths
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["rehearsal"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert job["timeout-minutes"] == 25
    setup = next(
        step for step in job["steps"] if str(step.get("uses", "")).startswith("astral-sh/setup-uv")
    )
    assert setup["with"]["python-version"] == "3.14"
    for command in (
        "uv sync --frozen",
        "scripts/generate_notices.py --check-release",
        "scripts/generate_notices.py --check",
        "scripts/release_notes.py",
        "uv run --no-project --python 3.14 python scripts/fetch_sources.py",
        "--verify",
        "pytest -q tests/unit/test_release_pipeline.py",
        "pytest -q -m licensing tests/unit/test_notices.py",
    ):
        assert command in text, command
