"""Executable entry point.

The frozen-build contract requires ``freeze_support()`` to be the
first statement in the main guard, and the heavy stack (NiceGUI, torch, Demucs) to
stay out of this module's imports. ``--self-test``, ``--smoke-test``,
``--smoke-separation``, and ``--smoke-pipeline`` live in :mod:`warblekit.smoke`;
``--preflight`` runs the startup checks and never opens a window; ``--import`` and
``--install-model`` run one Job headlessly. A normal launch takes the
single-instance lock before the preflight report, then opens the native workspace
window.
"""

from __future__ import annotations

import argparse
import logging
import multiprocessing
import os
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from warblekit.platform import preflight

if TYPE_CHECKING:
    from warblekit.application import WorkspaceService
    from warblekit.platform.paths import AppPaths
    from warblekit.settings import SettingsStore


def _build_parser() -> argparse.ArgumentParser:
    from warblekit.models.spec import MODEL_NAME

    parser = argparse.ArgumentParser(
        prog="warblekit",
        description="Warblekit: local stem separation, pitch shifting, and export.",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="check the bundled runtime and vendor binaries, then exit",
    )
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="boot the local server and check that it responds, then exit",
    )
    parser.add_argument(
        "--smoke-separation",
        action="store_true",
        help="run a one-second separation through the worker, then exit",
    )
    parser.add_argument(
        "--model",
        default=MODEL_NAME,
        metavar="NAME",
        help=f"Separation model for --smoke-separation (default: {MODEL_NAME})",
    )
    parser.add_argument(
        "--smoke-pipeline",
        action="store_true",
        help="decode, pitch-shift, and export a synthetic tone, then exit",
    )
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="print the startup environment checks, then exit",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="suppress the human-readable preflight report",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the preflight report as JSON",
    )
    parser.add_argument(
        "--report",
        metavar="PATH",
        type=Path,
        help="write a JSON report, or the diagnostics report with --diagnostics",
    )
    parser.add_argument(
        "--diagnostics",
        action="store_true",
        help="print the copy-only diagnostics report, then exit",
    )
    parser.add_argument(
        "--import",
        dest="import_path",
        metavar="PATH",
        help="import one local audio file headlessly, then exit",
    )
    parser.add_argument(
        "--install-model",
        nargs="?",
        const="",
        default=None,
        metavar="NAME",
        help=(
            "download and verify a pinned model, then exit (default: the "
            "preferred Separation model)"
        ),
    )
    parser.add_argument(
        "--accept-model-licence",
        action="store_true",
        help="accept the model-weights licence notice for an unattended --install-model",
    )
    parser.add_argument(
        "--worker",
        metavar="NAME",
        help="run an internal worker (separation); dispatched by the frozen binary",
    )
    return parser


def _configure() -> AppPaths:
    from warblekit.platform.environment import configure

    return configure()


def _paths_without_creating() -> AppPaths:
    from warblekit.platform.paths import AppPaths

    return AppPaths.from_environment()


def _headless_mode(args: argparse.Namespace) -> bool:
    """Whether this invocation must keep all CLI output in English."""
    return bool(
        args.import_path is not None
        or args.install_model is not None
        or args.diagnostics
        or args.self_test
        or args.smoke_test
        or args.smoke_separation
        or args.smoke_pipeline
        or (args.report is not None and not args.preflight)
    )


def _initialize_language(
    args: argparse.Namespace | None = None,
    *,
    settings: SettingsStore | None = None,
    saved_preference: str | None = None,
) -> None:
    """Apply the one Interface-language policy before any dialog or window chrome.

    Headless CLI modes stay English. A normal launch follows the persisted
    preference and the OS locale. When environment setup failed, the caller
    supplies the best-effort persisted value so the fatal box still matches the
    user's choice; an unreadable document falls back to System.
    """
    from warblekit import i18n

    if args is not None and _headless_mode(args):
        i18n.set_language(i18n.SOURCE_LOCALE)
        return
    if settings is not None:
        preference = settings.language
    elif saved_preference is not None:
        preference = saved_preference
    else:
        preference = i18n.SYSTEM_PREFERENCE
    i18n.set_language(preference, system_locale=i18n.system_locale())


def _configuration_failure(args: argparse.Namespace, error: OSError) -> int:
    """Turn a failed ``environment.configure()`` into the storage fatal result."""
    from warblekit import i18n
    from warblekit.settings import read_language

    paths = _paths_without_creating()
    _initialize_language(args, saved_preference=read_language(paths))
    target = _storage_error_path(paths, error)
    report = preflight.PreflightReport(
        checks=(
            preflight.CheckResult(
                name=preflight.CHECK_STORAGE,
                status=preflight.STATUS_FAIL,
                message=f"Warblekit can't write to {target}.",
                fatal=True,
            ),
        ),
        system=sys.platform,
        fail_on_degraded=False,
    )
    diagnostics = _diagnostics_text(report, paths)
    if args.report is not None:
        preflight.write_report(args.report, report)
    if args.import_path is not None:
        from warblekit import errors

        print(f"error {errors.PREFLIGHT_STORAGE_UNWRITABLE}: {_one_line(str(error))}")
        return 1
    if args.install_model is not None:
        from warblekit import errors

        print(f"error {errors.PREFLIGHT_STORAGE_UNWRITABLE}: {_one_line(str(error))}")
        return 1
    if args.preflight:
        _show_fatal(report, paths, diagnostics=diagnostics)
        if args.json:
            print(report.to_json())
        elif not args.quiet:
            print(preflight.format_human(report))
            with i18n.use_source_locale():
                headline, action = _fatal_copy(report, _fatal_code(report))
            print()
            print(headline)
            print(action)
    else:
        _show_fatal(report, paths, diagnostics=diagnostics)
    return report.exit_code


def _storage_error_path(paths: AppPaths, error: OSError) -> Path:
    filename = getattr(error, "filename", None)
    if filename:
        return Path(filename)
    override = os.environ.get("WARBLEKIT_HOME")
    if override:
        return Path(override).expanduser()
    return paths.data


def _run_preflight(paths: AppPaths, args: argparse.Namespace) -> int:
    """Run the CLI preflight, print or write the report, and deliver a fatal box."""
    report = preflight.run_preflight(paths, fail_on_degraded=True)
    report_json = report.to_json()
    diagnostics = _diagnostics_text(report, paths)
    if args.report is not None:
        preflight.write_report(args.report, report)
    if report.fatal:
        _show_fatal(report, paths, diagnostics=diagnostics)
    if args.json:
        print(report_json)
    elif not args.quiet:
        print(preflight.format_human(report))
        if report.fatal or report.degraded:
            from warblekit import i18n

            with i18n.use_source_locale():
                headline, action = _fatal_copy(report, _fatal_code(report))
            print()
            print(headline)
            print(action)
    return report.exit_code


def _diagnostics_text(report: preflight.PreflightReport, paths: AppPaths) -> str:
    """The full copy-only diagnostics report."""
    from warblekit.integration import diagnostics

    return diagnostics.collect_diagnostics(paths, report=report)


def _run_diagnostics(paths: AppPaths, args: argparse.Namespace) -> int:
    """Write or print the copy-only diagnostics report and exit cleanly."""
    from warblekit.integration import diagnostics

    report = preflight.run_preflight(paths, fail_on_degraded=False)
    text = diagnostics.collect_diagnostics(paths, report=report)
    if args.report is not None:
        diagnostics.write_report(args.report, text)
    elif not args.quiet:
        print(text, end="")
    return 0


def _browser_mode() -> bool:
    """Whether ``WARBLEKIT_BROWSER`` asks for the web UI instead of a window."""
    return os.environ.get("WARBLEKIT_BROWSER", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _browser_preflight(report: preflight.PreflightReport) -> preflight.PreflightReport:
    """A missing native window is expected in browser mode, not fatal.

    The rest of the report is unchanged: a damaged Bundle or unwritable storage
    still stops the launch, so a broken installation cannot hide behind the
    browser fallback.
    """
    if not _browser_mode():
        return report
    checks = tuple(
        replace(
            result,
            status=preflight.STATUS_WARN,
            fatal=False,
            message=f"Browser mode requested (WARBLEKIT_BROWSER): {result.message}",
        )
        if result.name == preflight.CHECK_WINDOW and result.status == preflight.STATUS_FAIL
        else result
        for result in report.checks
    )
    return preflight.PreflightReport(
        checks=checks,
        system=report.system,
        fail_on_degraded=report.fail_on_degraded,
    )


def _run_ui(
    paths: AppPaths,
    report: preflight.PreflightReport,
    settings: SettingsStore | None = None,
) -> int:
    """Open the native workspace window and run the app until it closes."""
    from nicegui import app, ui

    from warblekit import i18n
    from warblekit.application import ServiceEngines, WorkspaceService
    from warblekit.engines.media import FfmpegTool
    from warblekit.engines.pitch import RubberBandEngine
    from warblekit.engines.separation import WorkerSeparationEngine
    from warblekit.integration import diagnostics
    from warblekit.integration.dialogs import NativeOpenDialog, NativeSaveDialog
    from warblekit.integration.linux_speech import close_speech
    from warblekit.integration.media import register_media_route
    from warblekit.integration.shell import SystemPathOpener
    from warblekit.integration.window import DEFAULT_WINDOW_SIZE, configure_window
    from warblekit.logging_setup import configure_logging
    from warblekit.platform import resources
    from warblekit.settings import SettingsStore
    from warblekit.ui import page
    from warblekit.ui.components.diagnostics import BrowserClipboard

    if settings is None:
        settings = SettingsStore(paths)
    _initialize_language(settings=settings)
    framework_language = i18n.framework_language(i18n.language())
    app.config.language = framework_language
    configure_logging(paths)
    media = FfmpegTool()
    service = WorkspaceService(
        settings,
        paths=paths,
        engines=ServiceEngines(
            media=media,
            pitch=RubberBandEngine(media=media),
            separation=WorkerSeparationEngine(),
        ),
    )
    # The sweep runs once behind the single-instance lock, before
    # the Workspace is built; its residue alone triggers the recovery banner.
    sweep = service.sweep_stale()
    # Startup enforces the cap after the sweep. Nothing is live
    # yet, so this normally succeeds; a failure must not keep the window shut.
    try:
        service.enforce_cache_cap()
    except Exception:
        logging.getLogger("warblekit").warning(
            "could not enforce the cache cap at startup", exc_info=True
        )

    def diagnostics_text(job_id: str | None) -> str:
        return diagnostics.collect_diagnostics(
            paths,
            report=report,
            settings=settings,
            artifacts=service.artifacts,
            models=service.model_catalog,
            jobs=service.runner.jobs(),
            job_id=job_id,
        )

    page.configure(
        page.UiContext(
            service=service,
            dialogs=NativeOpenDialog(),
            save_dialog=NativeSaveDialog(),
            open_path=SystemPathOpener(),
            show_recovery=sweep.deleted_anything,
            preflight=report,
            diagnostics=diagnostics_text,
            clipboard=BrowserClipboard(),
        )
    )
    configure_window(paths, native_window=not _browser_mode())
    # One cache-rooted route, registered before the window starts.
    register_media_route(app, paths.cache)

    runner = service.runner

    def shutdown() -> None:
        runner.stop()
        try:
            settings.save()
        except OSError:
            logging.getLogger("warblekit").warning("could not save settings on shutdown")

    app.on_startup(runner.start)
    app.on_shutdown(shutdown)
    favicon = resources.app_icon()
    storage_secret = paths.storage_secret()
    if _browser_mode():
        print(
            "Warblekit: browser mode is on; opening http://127.0.0.1:8080",
            file=sys.stderr,
        )
        try:
            ui.run(
                native=False,
                reload=False,
                show=True,
                host="127.0.0.1",
                title=i18n.t("app.name"),
                language=framework_language,
                favicon=favicon if favicon.is_file() else None,
                fastapi_docs=False,
                endpoint_documentation="none",
                show_welcome_message=False,
                uvicorn_logging_level="warning",
                storage_secret=storage_secret,
            )
        finally:
            close_speech()
            runner.stop()
        return 0
    try:
        ui.run(
            native=True,
            reload=False,
            show=False,
            window_size=DEFAULT_WINDOW_SIZE,
            title=i18n.t("app.name"),
            language=framework_language,
            favicon=favicon if favicon.is_file() else None,
            fastapi_docs=False,
            endpoint_documentation="none",
            show_welcome_message=False,
            uvicorn_logging_level="warning",
            storage_secret=storage_secret,
        )
    finally:
        close_speech()
        runner.stop()
    return 0


def _one_line(text: str | None, *, limit: int = 240) -> str:
    """Collapse a coded error's detail to one printable line."""
    if not text:
        return "see the job log"
    collapsed = " ".join(text.split())
    return collapsed if len(collapsed) <= limit else f"{collapsed[: limit - 3]}..."


def _run_import(path: str, paths: AppPaths) -> int:
    """Run one local import Job synchronously and print a one-line result."""
    from warblekit import errors
    from warblekit.application import ServiceEngines, WorkspaceService
    from warblekit.engines.media import FfmpegTool
    from warblekit.errors import WarblekitError
    from warblekit.jobs import JobState
    from warblekit.logging_setup import configure_logging
    from warblekit.settings import SettingsStore

    settings = SettingsStore(paths)
    configure_logging(paths)
    service = WorkspaceService(
        settings,
        paths=paths,
        engines=ServiceEngines(media=FfmpegTool()),
    )
    runner = service.runner
    runner.start()
    try:
        job_id = service.import_local(path)
        runner.wait_idle()
        snapshot = runner.snapshot(job_id)
    except WarblekitError as error:
        print(f"error {error.code}: {_one_line(error.detail)}")
        return 1
    except Exception as error:
        print(f"error {errors.INTERNAL_UNEXPECTED}: {_one_line(str(error))}")
        return 1
    finally:
        runner.stop()

    if snapshot.state is JobState.SUCCEEDED:
        source_id = snapshot.result_keys.get("source_id", "")
        track_id = snapshot.result_keys.get("track_id", "")
        track = next(
            (item for item in service.snapshot().tracks if item.track_id == track_id),
            None,
        )
        title = track.title if track is not None else Path(path).stem
        print(f'imported "{title}" source={source_id} track={track_id}')
        return 0
    if snapshot.state is JobState.CANCELLED:
        print(f"cancelled {snapshot.kind.value} job {snapshot.job_id}")
        return 2

    code = snapshot.error_code or errors.INTERNAL_UNEXPECTED
    print(f"error {code}: {_one_line(snapshot.error_detail)}")
    return 1


def _print_model_notice(service: WorkspaceService, name: str | None = None) -> None:
    from warblekit.ui import formatting

    copy = formatting.model_licence_copy(service.model_spec(name))
    print(copy.title)
    print(copy.summary)
    print(copy.identity)
    print(copy.files)
    print(copy.notice)


def _run_install_model(args: argparse.Namespace, paths: AppPaths) -> int:
    """Download and verify a named pinned model, honouring the consent gate."""
    from warblekit import errors
    from warblekit.application import WorkspaceService
    from warblekit.errors import WarblekitError
    from warblekit.jobs import JobState
    from warblekit.logging_setup import configure_logging
    from warblekit.models import load_spec
    from warblekit.settings import SettingsStore

    settings = SettingsStore(paths)
    configure_logging(paths)
    service = WorkspaceService(settings, paths=paths)
    name = args.install_model or service.preferred_separation_model()
    try:
        spec = load_spec(name)
    except WarblekitError as error:
        print(f"error {error.code}: {_one_line(error.detail)}")
        return 1

    accepted = bool(args.accept_model_licence)
    status = service.verify_model(name)
    if not status.verified and not service.model_consent_is_current(name) and not accepted:
        _print_model_notice(service, name)
        if not sys.stdin.isatty():
            print(
                f"error {errors.SEPARATION_MODEL_MISSING}: consent required; "
                "rerun with --accept-model-licence"
            )
            return 1
        try:
            answer = input("Type 'yes' to accept and download: ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in {"yes", "y"}:
            print(f"error {errors.SEPARATION_MODEL_MISSING}: consent declined")
            return 1
        accepted = True

    runner = service.runner
    runner.start()
    try:
        job_id = service.install_model(name, accept_licence=accepted)
        runner.wait_idle()
        snapshot = runner.snapshot(job_id)
    except WarblekitError as error:
        print(f"error {error.code}: {_one_line(error.detail)}")
        return 1
    except Exception as error:
        print(f"error {errors.INTERNAL_UNEXPECTED}: {_one_line(str(error))}")
        return 1
    finally:
        runner.stop()

    if snapshot.state is JobState.SUCCEEDED:
        verb = "installed" if not status.verified else "verified"
        if len(spec.files) == 1:
            file = spec.primary_file
            print(
                f"{verb} {spec.name} revision={spec.revision[:8]} "
                f"sha256={file.sha256} bytes={file.size_bytes}"
            )
        else:
            print(
                f"{verb} {spec.name} revision={spec.revision[:8]} "
                f"files={len(spec.files)} bytes={spec.total_size_bytes}"
            )
            for file in spec.files:
                print(f"file {file.filename} sha256={file.sha256} bytes={file.size_bytes}")
        return 0
    if snapshot.state is JobState.CANCELLED:
        print(f"cancelled {snapshot.kind.value} job {snapshot.job_id}")
        return 2

    code = snapshot.error_code or errors.INTERNAL_UNEXPECTED
    print(f"error {code}: {_one_line(snapshot.error_detail)}")
    return 1


def _fatal_code(report: preflight.PreflightReport) -> str:
    from warblekit import errors

    check = report.first_fatal
    if check is None:
        if report.degraded:
            return errors.PREFLIGHT_PREVIEW_UNAVAILABLE
        return errors.INTERNAL_UNEXPECTED
    if check.name == preflight.CHECK_PLATFORM:
        return errors.PREFLIGHT_PLATFORM_UNSUPPORTED
    if check.name == preflight.CHECK_WINDOW:
        if report.system.startswith("win"):
            return errors.PREFLIGHT_WEBVIEW2_MISSING
        return errors.PREFLIGHT_WINDOW_UNAVAILABLE
    if check.name == preflight.CHECK_BUNDLE:
        return errors.PREFLIGHT_BUNDLE_DAMAGED
    if check.name == preflight.CHECK_STORAGE:
        return errors.PREFLIGHT_STORAGE_UNWRITABLE
    return errors.INTERNAL_UNEXPECTED


def _fatal_copy(report: preflight.PreflightReport, code: str) -> tuple[str, str]:
    from warblekit import errors
    from warblekit.ui import formatting

    check = report.first_fatal
    path = None
    if check is not None and code == errors.PREFLIGHT_STORAGE_UNWRITABLE:
        path = _storage_path_from_message(check.message)
    copy = formatting.fatal_copy(code, path=path)
    return copy.headline, copy.action


def _storage_path_from_message(message: str) -> str | None:
    prefix = "Warblekit can't write to "
    if message.startswith(prefix) and message.endswith("."):
        return message[len(prefix) : -1]
    return None


def _native_chrome() -> preflight.NativeChrome:
    """Resolve the pre-window dialog chrome through the active catalogue."""
    from warblekit import i18n

    return preflight.NativeChrome(
        fatal_title=i18n.t("preflight.fatal_title"),
        details_label=i18n.t("preflight.details_label"),
        logs_unavailable=i18n.t("preflight.logs_unavailable"),
        copy_details_label=i18n.t("preflight.copy_details"),
        ok_label=i18n.t("preflight.ok"),
        already_running_title=i18n.t("preflight.already_running_title"),
        already_running_body=i18n.t("preflight.already_running_body"),
    )


def _show_fatal(
    report: preflight.PreflightReport,
    paths: AppPaths,
    *,
    diagnostics: str,
) -> None:
    code = _fatal_code(report)
    sentence, fix_line = _fatal_copy(report, code)
    log_path = paths.logs / "warblekit.log"
    message = preflight.build_fatal_message(
        code=code,
        sentence=sentence,
        fix_line=fix_line,
        log_path=log_path if log_path.is_file() else None,
        copy_text=diagnostics,
        chrome=_native_chrome(),
    )
    preflight.show_fatal_message(message)


def _dispatch_worker(argv: Sequence[str]) -> int:
    """Route ``--worker <name>`` to the worker module without app setup."""
    from warblekit import worker_protocol
    from warblekit.workers import dispatch

    index = argv.index("--worker")
    if index + 1 >= len(argv):
        print("warblekit: --worker needs a worker name", file=sys.stderr)
        return worker_protocol.EXIT_INVALID_INPUT
    name = argv[index + 1]
    rest = [*argv[:index], *argv[index + 2 :]]
    return dispatch(name, rest)


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the entry-point flags and return a process exit code."""
    raw = list(sys.argv[1:] if argv is None else argv)

    # Worker dispatch happens before environment setup and
    # the instance lock, so a second process can still run the bundled worker.
    # The worker's own flags are not the app's, so this scan precedes argparse.
    if "--worker" in raw:
        return _dispatch_worker(raw)

    args = _build_parser().parse_args(raw)
    _initialize_language(args)
    try:
        paths = _configure()
    except OSError as error:
        return _configuration_failure(args, error)

    settings = None
    if not _headless_mode(args):
        from warblekit.settings import SettingsStore

        settings = SettingsStore(paths)
        _initialize_language(args, settings=settings)

    if args.import_path is not None:
        return _run_import(args.import_path, paths)
    if args.install_model is not None:
        return _run_install_model(args, paths)
    if args.diagnostics or (
        args.report is not None
        and not (
            args.self_test
            or args.smoke_test
            or args.smoke_separation
            or args.smoke_pipeline
            or args.preflight
        )
    ):
        return _run_diagnostics(paths, args)

    if args.smoke_separation:
        from warblekit import smoke

        return smoke.smoke_separation(report=args.report, model=args.model)

    if args.self_test or args.smoke_test or args.smoke_pipeline:
        from warblekit import smoke

        commands = (
            (args.self_test, smoke.self_test),
            (args.smoke_test, smoke.smoke_test),
            (args.smoke_pipeline, smoke.smoke_pipeline),
        )
        for enabled, command in commands:
            if enabled:
                return command(report=args.report)
        raise AssertionError("a smoke flag was set but not dispatched")

    if args.preflight:
        return _run_preflight(paths, args)

    from warblekit.platform.instance import InstanceLock

    lock = InstanceLock(paths.config / "instance.lock")
    if not lock.acquire():
        preflight.show_already_running(chrome=_native_chrome())
        return 0
    try:
        report = _browser_preflight(preflight.run_preflight(paths, fail_on_degraded=False))
        if args.report is not None:
            preflight.write_report(args.report, report)
        if report.fatal:
            _show_fatal(
                report,
                paths,
                diagnostics=_diagnostics_text(report, paths),
            )
            return report.exit_code
        return _run_ui(paths, report, settings=settings)
    finally:
        lock.release()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
