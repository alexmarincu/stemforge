#!/usr/bin/env python3
"""Cold-download every pinned external artifact and verify its size and SHA-256.

The release build depends on archives named by ``packaging/vendor.lock.json``,
``packaging/linux/appimage.lock.json``, ``packaging/windows/webview2.lock.json``,
and ``src/warblekit/models/models.lock.json``. CI restores most of them from
caches, so a pruned upstream release or a rotated bootstrapper would otherwise
surface only on tag day. This script reads those pins, downloads each unique URL
without a cache, and fails closed on a missing file, size mismatch, or hash
mismatch.

Run it locally or from the scheduled pin-health workflow; it never writes to the
repository except the optional ``--report`` Markdown file.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
VENDOR_LOCK: Final = Path("packaging/vendor.lock.json")
APPIMAGE_LOCK: Final = Path("packaging/linux/appimage.lock.json")
WEBVIEW2_LOCK: Final = Path("packaging/windows/webview2.lock.json")
MODELS_LOCK: Final = Path("src/warblekit/models/models.lock.json")
CHUNK_SIZE: Final = 1024 * 1024
DEFAULT_TIMEOUT: Final = 120.0
DEFAULT_WORKERS: Final = 4


class PinConfigError(ValueError):
    """A lock file is missing a required external artifact pin."""


@dataclass(frozen=True, slots=True)
class Artifact:
    """One unique external file to verify, with every lock label that pins it."""

    label: str
    url: str
    filename: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class CheckResult:
    """The outcome of cold-downloading one artifact."""

    artifact: Artifact
    ok: bool
    detail: str
    observed_size: int
    observed_sha256: str
    elapsed_seconds: float
    resolved_url: str = ""


def _read_json(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise PinConfigError(f"cannot read {path}: {error}") from error
    if not isinstance(payload, dict):
        raise PinConfigError(f"{path} must contain a JSON object")
    return payload


def _mapping(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise PinConfigError(f"{label} must be a JSON object")
    return value


def _sequence(value: object, label: str) -> list[object]:
    if not isinstance(value, list):
        raise PinConfigError(f"{label} must be a list")
    return value


def _https_url(value: object, label: str) -> str:
    url = str(value or "")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise PinConfigError(f"{label} must be an HTTPS URL, got {url!r}")
    return url


def _sha256(value: object, label: str) -> str:
    sha = str(value or "").lower()
    if len(sha) != 64 or any(char not in "0123456789abcdef" for char in sha):
        raise PinConfigError(f"{label} has no valid SHA-256")
    return sha


def _size(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise PinConfigError(f"{label} has no positive integer size")
    return value


def _basename(url: str) -> str:
    name = Path(urllib.parse.unquote(urllib.parse.urlparse(url).path)).name
    if not name:
        raise PinConfigError(f"URL has no filename: {url!r}")
    return name


def _artifact(
    *,
    label: str,
    url: object,
    filename: object,
    size: object,
    sha256: object,
) -> Artifact:
    checked_url = _https_url(url, label)
    checked_filename = str(filename or _basename(checked_url))
    return Artifact(
        label=label,
        url=checked_url,
        filename=checked_filename,
        size=_size(size, label),
        sha256=_sha256(sha256, label),
    )


def _merge(artifacts: Iterable[Artifact]) -> list[Artifact]:
    merged: dict[tuple[str, str, int], Artifact] = {}
    for artifact in artifacts:
        key = (artifact.url, artifact.sha256, artifact.size)
        existing = merged.get(key)
        if existing is None:
            merged[key] = artifact
            continue
        labels = [*existing.label.split(" + "), artifact.label]
        merged[key] = Artifact(
            label=" + ".join(dict.fromkeys(labels)),
            url=existing.url,
            filename=existing.filename,
            size=existing.size,
            sha256=existing.sha256,
        )
    return list(merged.values())


def _vendor_artifacts(root: Path) -> list[Artifact]:
    path = root / VENDOR_LOCK
    payload = _read_json(path)
    components = _mapping(payload.get("components"), f"{path}: components")
    artifacts: list[Artifact] = []
    recorded: dict[str, tuple[str, int]] = {}
    for name, raw_record in components.items():
        record = _mapping(raw_record, f"{path}: components.{name}")
        targets = _mapping(record.get("targets"), f"{path}: components.{name}.targets")
        for target, raw_entry in targets.items():
            entry = _mapping(raw_entry, f"{path}: components.{name}.targets.{target}")
            source = _mapping(entry.get("source", entry), f"{path}: {name}/{target} source")
            label = f"vendor:{name}:{target}"
            artifact = _artifact(
                label=label,
                url=source.get("url"),
                filename=source.get("filename"),
                size=source.get("size"),
                sha256=source.get("sha256"),
            )
            artifacts.append(artifact)
            recorded[artifact.sha256] = (artifact.filename, artifact.size)

    offer = _mapping(payload.get("source_offer"), f"{path}: source_offer")
    for index, raw_source in enumerate(
        _sequence(offer.get("sources"), f"{path}: source_offer.sources")
    ):
        source = _mapping(raw_source, f"{path}: source_offer.sources[{index}]")
        url = _https_url(source.get("url"), f"{path}: source_offer.sources[{index}]")
        sha = _sha256(source.get("sha256"), f"{path}: source_offer.sources[{index}]")
        filename, size = recorded.get(sha, ("", 0))
        artifact = _artifact(
            label=f"source_offer:{source.get('component', index)}",
            url=url,
            filename=source.get("filename") or filename,
            size=source.get("size") or size,
            sha256=sha,
        )
        artifacts.append(artifact)
    return artifacts


def _appimage_artifacts(root: Path) -> list[Artifact]:
    path = root / APPIMAGE_LOCK
    payload = _read_json(path)
    artifacts: list[Artifact] = []
    for label, raw_entry in (
        ("appimage:tool", payload),
        ("appimage:runtime", payload.get("runtime")),
    ):
        if raw_entry is None:
            continue
        entry = _mapping(raw_entry, f"{path}: {label}")
        artifacts.append(
            _artifact(
                label=label,
                url=entry.get("url"),
                filename=entry.get("asset"),
                size=entry.get("size"),
                sha256=entry.get("sha256"),
            )
        )
    return artifacts


def _webview2_artifacts(root: Path) -> list[Artifact]:
    path = root / WEBVIEW2_LOCK
    payload = _read_json(path)
    return [
        _artifact(
            label="webview2:bootstrapper",
            url=payload.get("url"),
            filename=payload.get("filename"),
            size=payload.get("size"),
            sha256=payload.get("sha256"),
        )
    ]


def _model_artifacts(root: Path) -> list[Artifact]:
    path = root / MODELS_LOCK
    payload = _read_json(path)
    models = _mapping(payload.get("models"), f"{path}: models")
    artifacts: list[Artifact] = []
    for model, raw_record in models.items():
        record = _mapping(raw_record, f"{path}: models.{model}")
        for index, raw_file in enumerate(
            _sequence(record.get("files"), f"{path}: models.{model}.files")
        ):
            file = _mapping(raw_file, f"{path}: models.{model}.files[{index}]")
            artifacts.append(
                _artifact(
                    label=f"model:{model}",
                    url=file.get("download_url"),
                    filename=file.get("filename"),
                    size=file.get("size"),
                    sha256=file.get("sha256"),
                )
            )
    return artifacts


def collect_artifacts(root: Path = REPO_ROOT) -> list[Artifact]:
    """Read every external artifact pin and return one entry per unique file."""
    artifacts: list[Artifact] = []
    artifacts.extend(_vendor_artifacts(root))
    artifacts.extend(_appimage_artifacts(root))
    artifacts.extend(_webview2_artifacts(root))
    artifacts.extend(_model_artifacts(root))
    merged = _merge(artifacts)
    if not merged:
        raise PinConfigError(f"{root} has no pinned external artifacts")
    return merged


def _describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


def verify_artifact(artifact: Artifact, *, timeout: float = DEFAULT_TIMEOUT) -> CheckResult:
    """Stream one artifact cold and compare its byte count and SHA-256."""
    started = time.monotonic()
    digest = hashlib.sha256()
    observed_size = 0
    resolved_url = ""
    request = urllib.request.Request(
        artifact.url,
        headers={"User-Agent": "Warblekit-pin-health/1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            resolved_url = str(response.geturl())
            read_limit = artifact.size + 1
            while observed_size < read_limit:
                chunk = response.read(min(CHUNK_SIZE, read_limit - observed_size))
                if not chunk:
                    break
                observed_size += len(chunk)
                digest.update(chunk)
    except (OSError, urllib.error.URLError) as error:
        elapsed = time.monotonic() - started
        return CheckResult(
            artifact=artifact,
            ok=False,
            detail=f"download failed: {_describe(error)}",
            observed_size=observed_size,
            observed_sha256=digest.hexdigest(),
            elapsed_seconds=elapsed,
            resolved_url=resolved_url,
        )

    observed_sha256 = digest.hexdigest()
    elapsed = time.monotonic() - started
    if observed_size != artifact.size:
        detail = f"size mismatch: expected {artifact.size} bytes, got {observed_size}"
        ok = False
    elif observed_sha256 != artifact.sha256:
        detail = f"SHA-256 mismatch: expected {artifact.sha256}, got {observed_sha256}"
        ok = False
    else:
        detail = f"verified {observed_size} bytes"
        ok = True
    return CheckResult(
        artifact=artifact,
        ok=ok,
        detail=detail,
        observed_size=observed_size,
        observed_sha256=observed_sha256,
        elapsed_seconds=elapsed,
        resolved_url=resolved_url,
    )


def verify_all(
    artifacts: Sequence[Artifact],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    workers: int = DEFAULT_WORKERS,
) -> list[CheckResult]:
    """Verify every artifact, preserving the input order in the results."""
    if workers <= 1 or len(artifacts) <= 1:
        return [verify_artifact(artifact, timeout=timeout) for artifact in artifacts]
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(verify_artifact, artifact, timeout=timeout) for artifact in artifacts
        ]
        return [future.result() for future in futures]


def render_report(results: Sequence[CheckResult], *, root: Path) -> str:
    """Render a Markdown report suitable for a tracking issue or CI artifact."""
    now = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    failures = [result for result in results if not result.ok]
    lines = [
        "# Pin health report",
        "",
        f"- Checked: {now}",
        f"- Root: `{root}`",
        f"- Artifacts: {len(results)}",
        f"- Verified: {len(results) - len(failures)}",
        f"- Failed: {len(failures)}",
        "",
        "| Status | Pinned artifact | URL | Expected SHA-256 | Detail |",
        "|---|---|---|---|---|",
    ]
    for result in results:
        artifact = result.artifact
        status = "PASS" if result.ok else "FAIL"
        detail = result.detail.replace("|", "\\|")
        lines.append(
            f"| {status} | `{artifact.label}` | {artifact.url} | `{artifact.sha256}` | {detail} |"
        )
    if failures:
        lines.extend(
            [
                "",
                "A failed pin is an upstream artifact that moved, disappeared, or no longer "
                "matches the lock. Refresh the pin from a verified copy, update the mirror "
                "or lock and generated notices, and rerun `scripts/check_pins.py`.",
            ]
        )
    return "\n".join(lines) + "\n"


def run(
    root: Path,
    *,
    report: Path | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    workers: int = DEFAULT_WORKERS,
) -> int:
    """Check every lock under ``root`` and return 0 only if all verify."""
    try:
        artifacts = collect_artifacts(root)
    except PinConfigError as error:
        print(f"check_pins: {error}")
        return 1
    results = verify_all(artifacts, timeout=timeout, workers=workers)
    for result in results:
        status = "PASS" if result.ok else "FAIL"
        print(f"{status}  {result.artifact.label}  {result.detail}")
    if report is not None:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(render_report(results, root=root), encoding="utf-8")
    failures = sum(1 for result in results if not result.ok)
    print(f"check_pins: {len(results) - failures} verified, {failures} failed")
    return 0 if failures == 0 else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    args = parser.parse_args(argv)
    return run(
        args.root,
        report=args.report,
        timeout=args.timeout,
        workers=args.workers,
    )


if __name__ == "__main__":
    raise SystemExit(main())
