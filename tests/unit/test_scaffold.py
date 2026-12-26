"""The scaffold contract: version, taxonomy, entry point, and module boundaries."""

from __future__ import annotations

import ast
import importlib
import os
import re
import sys
import tomllib
from pathlib import Path

import pytest

import warblekit
import warblekit.__main__
from warblekit import errors

CORE_MODULES = [
    "warblekit",
    "warblekit.__main__",
    "warblekit.application",
    "warblekit.artifacts",
    "warblekit.errors",
    "warblekit.i18n",
    "warblekit.logging_setup",
    "warblekit.settings",
    "warblekit.smoke",
    "warblekit.worker_protocol",
    "warblekit.domain.models",
    "warblekit.domain.workspace",
    "warblekit.jobs.job",
    "warblekit.jobs.runner",
    "warblekit.pipeline.export_job",
    "warblekit.pipeline.gain",
    "warblekit.pipeline.import_job",
    "warblekit.pipeline.model_job",
    "warblekit.pipeline.pitch_job",
    "warblekit.pipeline.separation_job",
    "warblekit.engines.media",
    "warblekit.engines.pitch",
    "warblekit.engines.separation",
    "warblekit.engines.youtube",
    "warblekit.workers",
    "warblekit.workers.separation",
    "warblekit.platform.binaries",
    "warblekit.platform.environment",
    "warblekit.platform.instance",
    "warblekit.platform.paths",
    "warblekit.platform.preflight",
    "warblekit.platform.process",
    "warblekit.platform.resources",
]

# An independent copy of the error taxonomy, so a rename here cannot silently
# agree with the implementation.
EXPECTED_CODES = frozenset(
    {
        "import.no_audio_stream",
        "import.unsupported_source",
        "import.download_failed",
        "import.youtube_unavailable",
        "import.youtube_age_restricted",
        "import.file_unavailable",
        "import.too_long",
        "import.youtube_url_invalid",
        "import.youtube_playlist",
        "import.youtube_too_long",
        "import.youtube_live",
        "import.youtube_rate_limited",
        "import.youtube_extractor_outdated",
        "import.network",
        "decode.failed",
        "separation.model_missing",
        "separation.model_download_failed",
        "separation.worker_crashed",
        "separation.engine_error",
        "separation.protocol_mismatch",
        "separation.output_invalid",
        "pitch.engine_missing",
        "pitch.render_failed",
        "pitch.output_invalid",
        "media.probe_failed",
        "media.encode_failed",
        "media.validation_failed",
        "export.write_failed",
        "export.original_unavailable",
        "export.mixdown_silent",
        "export.mixdown_source_changed",
        "logging.open_failed",
        "storage.disk_full",
        "storage.cache_full",
        "storage.permission_denied",
        "internal.unexpected",
        "preflight.platform_unsupported",
        "preflight.window_unavailable",
        "preflight.webview2_missing",
        "preflight.bundle_damaged",
        "preflight.storage_unwritable",
        "preflight.preview_unavailable",
        "playback.unavailable",
        "licensing.files_missing",
        "licensing.open_failed",
        "cancelled",
    }
)

EXPECTED_NAMESPACES = frozenset(
    {
        "decode",
        "export",
        "import",
        "internal",
        "licensing",
        "logging",
        "media",
        "pitch",
        "playback",
        "preflight",
        "separation",
        "storage",
    }
)

HEAVY_MODULES = frozenset({"nicegui", "torch", "demucs"})
# The entry point also gates the native window: a module-scope webview import
# would load the webview runtime before --self-test or --worker can dispatch.
ENTRY_POINT_HEAVY_MODULES = HEAVY_MODULES | {"webview"}
ALLOWED_FOUNDATION_THIRD_PARTY = frozenset({"platformdirs"})


def _source(module: object) -> Path:
    module_file = getattr(module, "__file__", None)
    assert module_file is not None
    return Path(module_file)


def _main_module_source() -> str:
    return (_source(warblekit.__main__).parent / "__main__.py").read_text(encoding="utf-8")


def _import_roots(source: str) -> set[str]:
    """Top-level module names imported by a source file."""
    roots: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".", 1)[0])
    return roots


def _module_scope_import_roots(source: str) -> set[str]:
    """Top-level module names imported at module scope only."""
    roots: set[str] = set()
    for node in ast.parse(source).body:
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".", 1)[0])
    return roots


def _main_guard(source: str) -> ast.If:
    for node in ast.parse(source).body:
        if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
            left = node.test.left
            if isinstance(left, ast.Name) and left.id == "__name__":
                return node
    raise AssertionError("__main__.py has no main guard")


@pytest.mark.unit
def test_version_is_a_release_semver() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", warblekit.__version__)


@pytest.mark.unit
def test_pyproject_reads_the_version_from_the_package() -> None:
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    payload = tomllib.loads(pyproject.read_text(encoding="utf-8"))

    assert "version" not in payload["project"]
    assert payload["project"]["dynamic"] == ["version"]
    assert payload["tool"]["hatch"]["version"]["path"] == "src/warblekit/__init__.py"


@pytest.mark.unit
def test_error_taxonomy_matches_the_decision_record() -> None:
    assert errors.ALL_CODES == EXPECTED_CODES


@pytest.mark.unit
def test_error_codes_are_namespaced() -> None:
    for code in errors.ALL_CODES - {"cancelled"}:
        namespace, _, member = code.partition(".")
        assert namespace in EXPECTED_NAMESPACES, code
        assert member, code


@pytest.mark.unit
def test_error_carries_code_message_and_metadata() -> None:
    error = errors.WarblekitError(
        errors.IMPORT_NO_AUDIO_STREAM,
        "no audio stream",
        retryable=True,
        detail="reason=video_only",
        context={"path": "clip.mp4"},
    )

    assert error.code == "import.no_audio_stream"
    assert error.message == "no audio stream"
    assert error.retryable is True
    assert error.detail == "reason=video_only"
    assert error.context["path"] == "clip.mp4"
    assert str(error) == "no audio stream"


@pytest.mark.unit
def test_error_defaults_are_empty_and_not_retryable() -> None:
    error = errors.WarblekitError(errors.INTERNAL_UNEXPECTED, "boom")

    assert error.retryable is False
    assert error.detail is None
    assert dict(error.context) == {}


@pytest.mark.unit
def test_error_context_is_read_only() -> None:
    error = errors.WarblekitError(errors.INTERNAL_UNEXPECTED, "boom")

    with pytest.raises(TypeError):
        error.context["injected"] = "value"  # type: ignore[index]


@pytest.mark.unit
def test_job_cancelled_is_a_coded_warblekit_error() -> None:
    cancelled = errors.JobCancelled()

    assert isinstance(cancelled, errors.WarblekitError)
    assert cancelled.code == errors.CANCELLED == "cancelled"
    assert cancelled.retryable is False


@pytest.mark.unit
def test_job_cancelled_keeps_a_custom_message() -> None:
    assert errors.JobCancelled("stopped by the user").message == "stopped by the user"


@pytest.mark.unit
def test_self_test_mode_exits_zero_with_a_message(capsys: pytest.CaptureFixture[str]) -> None:
    assert warblekit.__main__.main(["--self-test"]) == 0
    assert "self-test" in capsys.readouterr().out


@pytest.mark.unit
def test_entry_point_only_imports_the_heavy_stack_lazily() -> None:
    # The UI lands in _run_ui; what matters is that importing __main__ (and
    # therefore --self-test/--worker dispatch) does not import NiceGUI, torch,
    # or the native webview runtime.
    assert not (_module_scope_import_roots(_main_module_source()) & ENTRY_POINT_HEAVY_MODULES)


@pytest.mark.unit
def test_package_init_does_not_import_the_heavy_stack() -> None:
    source = (_source(warblekit).parent / "__init__.py").read_text(encoding="utf-8")
    assert not _import_roots(source) & HEAVY_MODULES


@pytest.mark.unit
def test_foundation_modules_do_not_import_other_warblekit_packages() -> None:
    root = _source(warblekit).parent
    foundation = [
        root / "errors.py",
        root / "worker_protocol.py",
        *sorted((root / "i18n").glob("*.py")),
        *sorted((root / "platform").glob("*.py")),
        *sorted((root / "domain").glob("*.py")),
    ]

    for path in foundation:
        source = path.read_text(encoding="utf-8")
        roots = _module_scope_import_roots(source)
        assert "warblekit" not in roots, f"{path.name} imports another warblekit module"
        unexpected = roots - sys.stdlib_module_names - ALLOWED_FOUNDATION_THIRD_PARTY
        assert not unexpected, f"{path.name} imports {sorted(unexpected)}"


# Packaging smoke: every name is a shipped module or an entry point the frozen
# bundle imports, so a broken import that no behaviour test happens to reach
# still fails here.
@pytest.mark.unit
@pytest.mark.parametrize("module_name", CORE_MODULES)
def test_core_modules_are_importable(module_name: str) -> None:
    assert importlib.import_module(module_name) is not None


@pytest.mark.unit
def test_session_home_is_a_temporary_directory() -> None:
    """Environment guard: no test may write into the real user profile."""
    home = Path(os.environ["WARBLEKIT_HOME"])
    assert home.is_dir()
    assert home.name.startswith("warblekit-tests-")
