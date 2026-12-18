#!/usr/bin/env python3
"""Render the release notes used by ``release.yml``'s ``prepare`` job.

Inputs are the repository's single version source, ``uv.lock`` (the shipped
yt-dlp version), ``packaging/vendor.lock.json`` (the pinned native tools), and
``packaging/release.toml`` (the only URL source). The output deliberately names
the unsigned-build caveat, the source offer, and the manual QA checklist; a
release page missing those is a gate failure, not a style preference.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
import tomllib
from pathlib import Path
from typing import Final

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
_PYTHON_RANGE: Final = re.compile(r">=3\.(\d+),<3\.(\d+)")


def _version_file(root: Path) -> str:
    with (root / "packaging" / "release.toml").open("rb") as handle:
        config = tomllib.load(handle)
    return str(config["project"]["version_file"])


def read_version(root: Path) -> str:
    """Read ``__version__`` without importing the package."""
    source = root / _version_file(root)
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__version__":
                    value = ast.literal_eval(node.value)
                    if isinstance(value, str) and value:
                        return value
    raise ValueError(f"{source} does not define __version__")


def package_version(root: Path, name: str) -> str:
    """Return the locked version of ``name`` from ``uv.lock``."""
    with (root / "uv.lock").open("rb") as handle:
        lock = tomllib.load(handle)
    for package in lock.get("package", []):
        if isinstance(package, dict) and package.get("name") == name:
            return str(package["version"])
    raise ValueError(f"uv.lock has no package named {name}")


def python_minor(root: Path) -> str:
    """The one CPython minor named by ``[project].requires-python``."""
    with (root / "pyproject.toml").open("rb") as handle:
        requires = str(tomllib.load(handle)["project"]["requires-python"])
    match = _PYTHON_RANGE.fullmatch(requires)
    if match is None or int(match.group(2)) != int(match.group(1)) + 1:
        raise ValueError(
            "requires-python must name exactly one CPython minor as "
            f"'>=3.N,<3.N+1', got {requires!r}"
        )
    return f"3.{match.group(1)}"


def _vendor_versions(root: Path) -> dict[str, str]:
    with (root / "packaging" / "vendor.lock.json").open(encoding="utf-8") as handle:
        import json

        lock = json.load(handle)
    return {
        name: str(record.get("version", ""))
        for name, record in lock.get("components", {}).items()
        if isinstance(record, dict)
    }


def render(root: Path) -> str:
    """Render the release notes for the version in ``root``."""
    version = read_version(root)
    yt_dlp = package_version(root, "yt-dlp")
    python = python_minor(root)
    vendor = _vendor_versions(root)
    with (root / "packaging" / "release.toml").open("rb") as handle:
        release = tomllib.load(handle)
    repo = release["repo"]
    repo_url = str(repo["url"])
    releases_url = str(repo["releases_url"])
    tag = f"v{version}"
    source_archive = str(release["assets"]["source_archive"]).format(version=version)
    third_party = str(release["assets"]["third_party_sources_archive"]).format(version=version)

    lines = [
        f"# StemForge {version}",
        "",
        "Local stem separation, integer pitch shifting, preview, and export. No",
        "accounts, no cloud processing, no telemetry.",
        "",
        "## Highlights",
        "",
        "- **Speed and one Render pair:** shift a Track or all of its Stems by -12 to",
        "  +12 semitones and set Speed from 50% to 150% in one Render, in one Rubber",
        "  Band pass: Pitch keeps the duration, Speed keeps the pitch and formants, and",
        "  one pair produces one Render set and one Output version. A/B compares only",
        "  100% Speed sets and says why when a slowed set cannot be compared.",
        "- **Mixer:** per-Stem Mixer gain, Mute, and Solo shape Preview and a Mixdown",
        "  only; they never rewrite an Artifact or an Export. A settled balance renders",
        "  one temporary lossless mix on the server (FLAC, WAV fallback), the Clipping",
        "  badge reports the measured post-gain peak, and Mixer state is session-only",
        "  per Track.",
        "- **Waveform:** the transport draws the selected Artifact's peak envelope on a",
        "  canvas with a Playhead and the Section handles for every Source, Separation,",
        "  and Render output; envelopes are manifest-listed derived sidecars committed",
        "  with their Artifact set.",
        "- **Sections:** set in and out points shared by every output of one Output",
        "  version; Play starts at In and stops once at Out, and Section export writes",
        "  the span from one output or every output in a batch. Sections are",
        "  session-only and clear when the Output version changes. Loop is deferred.",
        "- **Mixdown:** export the stereo sum of one Stem-bearing Output version under",
        "  a frozen Mixer state as one file, optionally cut to the Section and Peak",
        "  normalized; the Export Job stages its mix in two stages and refuses a",
        "  changed input set rather than mixing a different one.",
        "- **Export filename template:** one Settings template with `{track}`,",
        "  `{output}`, `{version}`, `{pitch}`, `{speed}`, and `{section}` tokens, token",
        "  help, Reset to default, and a live preview. The default reproduces the old",
        "  names; single, batch, Section, and Mixdown Exports freeze the template into",
        "  their Job identity, and Save original keeps its own name.",
        "- **Peak normalize:** optional Export-time gain that scales the written copy",
        "  so its loudest sample reaches -1 dBFS; a batch shares one gain across its",
        "  files, and the Artifact, Preview, and Cache are untouched. The target is",
        "  sample peak, so MP3 can decode slightly above it.",
        "- **Restore:** at launch with an empty Workspace, choose up to 50 Tracks most",
        "  recently open, newest first, and reopen them from committed cache manifests",
        "  with each selected Output version. A moved local file and an offline YouTube",
        "  Source both reopen with no Job, origin read, or network call.",
        "- **Keyboard shortcuts:** Space, Left/Right and Shift+Left/Right for seek, A/B",
        "  for the Original and 100% Render sides, 1 to 9 for the visible Outputs, M/S",
        "  for the Selected Stem, and `?` for the Keyboard shortcuts dialog; the same",
        "  key map drives tooltips and `aria-keyshortcuts`, and Settings can turn the",
        "  layer off.",
        "- **Separation model management:** Settings → Separation models lists each",
        "  pinned model's installed state and sizes, downloads absent weights through",
        "  the install Job, and removes installed weights; removal is refused while a",
        "  Job is queued or running and never deletes committed Stems or Separations.",
        "- **Accessibility:** every control has an accessible name, role, and state;",
        "  focus order follows the layout with visible focus and trapped dialogs; Job",
        "  state changes are announced, reduced motion is honoured, and shipped text",
        "  clears WCAG AA contrast. The verification record covers the Linux Orca and",
        "  Windows NVDA passes and files #225 and #226 for follow-up.",
        "- **Windows packaging and export fixes:** refreshed the WebView2 bootstrapper",
        "  pin, refused an Export save name with no usable base instead of writing an",
        "  invalid file, and tied the Mixer Clipping badge to the measured balance.",
        "- **Everything from 0.3.1 carries forward:** choose Standard (`htdemucs`),",
        "  Fine-tuned (`htdemucs_ft`), or Six stems (`htdemucs_6s`) per Separation;",
        "  Six stems adds Guitar and Piano; Outputs keeps the Original and each Render",
        "  set as Output versions.",
        "",
        "## Downloads",
        "",
        "| Asset | Purpose |",
        "|---|---|",
        "| `StemForge-" + version + "-linux-x86_64.tar.gz` | Linux, canonical bundle |",
        "| `StemForge-" + version + "-linux-x86_64.tar.zst` | Same tree, smaller |",
        "| `StemForge-" + version + "-linux-x86_64.AppImage` | Thin host-dependent wrapper |",
        "| `StemForge-" + version + "-win64-portable.zip` | Windows, portable |",
        "| `StemForge-" + version + "-win64-setup.exe` | Windows, per-user installer |",
        "| `" + source_archive + "` | First-party source for this tag |",
        "| `" + third_party + "` | Third-party corresponding source |",
        "| `SHA256SUMS` | Integrity check for every asset above |",
        "",
        "## Shipped versions",
        "",
        f"- **CPython {python}** is the frozen runtime; StemForge never uses the",
        "  system Python.",
        f"- **yt-dlp {yt_dlp}** (pinned; YouTube changes can break import until a new",
        "  StemForge release — there is no runtime updater).",
        f"- FFmpeg {vendor.get('ffmpeg', 'see vendor.lock.json')} (GPL static; includes"
        " `ffprobe`).",
        f"- Rubber Band {vendor.get('rubberband', 'see vendor.lock.json')} and"
        f" libsndfile {vendor.get('libsndfile', 'see vendor.lock.json')}.",
        f"- Deno {vendor.get('deno', 'see vendor.lock.json')} for the pinned yt-dlp EJS runtime.",
        "- Demucs model weights are **not bundled**. Standard (`htdemucs`) downloads",
        "  about 84 MB, Fine-tuned (`htdemucs_ft`) about 336 MB, and Six stems",
        "  (`htdemucs_6s`) about 55 MB; each is pinned to a revision, downloaded once",
        "  after an explicit consent gate, and verified by SHA-256.",
        "",
        "## Unsigned build",
        "",
        f"StemForge v{version} is **unsigned**. Windows SmartScreen may show",
        '"Windows protected your PC" or "Unknown publisher" the first time a',
        "download runs. That is expected for an unsigned build. Compare each file",
        "with `SHA256SUMS` from this release page before choosing **More info** and",
        "**Run anyway**. Never disable SmartScreen globally.",
        "",
        "Linux bundles are unsigned too. `SHA256SUMS` is the integrity check.",
        "",
        "## Verify and install",
        "",
        "```sh",
        "sha256sum -c SHA256SUMS",
        "```",
        "",
        "Linux needs GTK 3, WebKitGTK 4.1 (2.44+), and GStreamer good plugins for",
        "the native window and preview. `run.sh` falls back to browser mode when the",
        "native stack is missing; the tar.gz is the primary artifact. The AppImage",
        "is thin and host-dependent; use `--appimage-extract-and-run` on hosts without",
        "FUSE.",
        "",
        "## Source offer",
        "",
        f"- Source offer: {repo_url}/blob/{tag}/SOURCE_OFFER.md",
        f"- Full source: {releases_url}/download/{tag}/{source_archive}",
        f"- Third-party source: {releases_url}/download/{tag}/{third_party}",
        "",
        "## Known limitations",
        "",
        "- 48 kHz sources are resampled to 44.1 kHz and multichannel input is downmixed",
        "  for Separation, Preview, and Export; Save original copies the Native file",
        "  byte for byte.",
        "- Artifact Previews are MP3 192 kbit/s with the Presentation gain; the Mixer's",
        "  temporary mix is lossless FLAC with a float WAV fallback. The media route has",
        "  no `HEAD` and returns 416 for suffix or multi-range requests.",
        "- Peak normalize targets -1 dBFS sample peak before encoding; there is no",
        "  loudness normalization, true-peak metering, or limiter, and MP3 can decode",
        "  slightly above the target.",
        "- Loop is deferred: a Section plays once from In to Out, and Loop waits for a",
        "  gapless seam that passes the WebKitGTK and WebView2 re-test.",
        "- Mixer state, Sections, and the Selected Stem are session-only; Restore reopens",
        "  Tracks and their selected Output versions only.",
        "- One active Job: an export waits behind a Separation. The Workspace starts",
        "  empty; the cache, Restore record, and recent list survive restarts, and the",
        "  Workspace is not a project library.",
        "- One Separation is kept per Source. Comparing two Separation models costs a",
        "  re-Separation, and switching models downloads that model's weights if they",
        "  are not cached.",
        "- CI covers preflight, the frozen server, the frozen pipeline, and the",
        "  frozen separation; it does not exercise the native window, native",
        "  dialogs, or live YouTube import.",
        "- **Windows figures are unmeasured** in this effort (startup, render-to-first-",
        "  frame, and RSS); measuring them is hardening work, and this release does",
        "  not claim they meet the envelope.",
        "- The Linux AppImage is not self-contained. It is a thin wrapper over the",
        "  host GTK/WebKitGTK/GStreamer stack, not the primary artifact.",
        "- Two accessibility follow-ups remain open: Linux speech gaps with WebKitGTK",
        "  2.54.4 and Orca 51.2 (#226), and focus retention across some re-renders and",
        "  dialog closes (#225), whose branch-tip fix is automated-tested only.",
        "- No auto-update and no version check. Patch releases are best effort; pinned",
        "  yt-dlp can lag YouTube changes.",
        "",
        f"Report issues at {repo['source_offer_contact']}.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--output", type=Path, help="write the notes here instead of stdout")
    args = parser.parse_args(argv)
    try:
        text = render(args.root)
    except (OSError, KeyError, ValueError) as error:
        print(f"release_notes: {error}", file=sys.stderr)
        return 1
    if args.output is None:
        print(text, end="")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
        print(f"release_notes: wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
