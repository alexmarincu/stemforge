#!/usr/bin/env bash
# Fail before CI does: the default runs the single-machine checks in CI's
# marker split; --fast keeps the commit hook quick.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

usage() {
  echo "usage: scripts/check.sh [--fast]" >&2
}

fast=0
if [[ $# -gt 1 ]]; then
  usage
  exit 2
fi
case "${1:-}" in
  --fast) fast=1 ;;
  -h | --help) usage; exit 0 ;;
  "") ;;
  *)
    usage
    exit 2
    ;;
esac

if (( ! fast )); then
  # A full gate that skips a CI check can pass locally and fail remotely, so
  # every required tool is probed together before the expensive checks run.
  missing=()
  if ! command -v shellcheck >/dev/null 2>&1; then
    missing+=("shellcheck (install it with pacman -S shellcheck or apt-get install shellcheck)")
  fi
  # PowerShell 7.5 targets .NET 9; rolling forward lets it start on a host with
  # only a newer runtime, matching check_powershell.py's child environment.
  export DOTNET_ROLL_FORWARD="${DOTNET_ROLL_FORWARD:-Major}"
  if ! command -v pwsh >/dev/null 2>&1; then
    missing+=("pwsh (PowerShell 7; see https://github.com/PowerShell/PowerShell)")
  elif ! pwsh -NoProfile -NonInteractive -Command 'exit 0' >/dev/null 2>&1; then
    missing+=("a usable pwsh (PowerShell 7; check its .NET runtime or DOTNET_ROLL_FORWARD)")
  fi
  if ! command -v node >/dev/null 2>&1 && ! command -v deno >/dev/null 2>&1; then
    missing+=("Node.js or Deno (see https://nodejs.org/ or https://deno.com/)")
  fi
  if (( ${#missing[@]} > 0 )); then
    echo "check.sh: missing full-gate prerequisites:" >&2
    for item in "${missing[@]}"; do
      echo "  - $item" >&2
    done
    exit 1
  fi
  uv lock --check
fi

uv sync --frozen --inexact
uv run ruff format --check .
uv run ruff check .
uv run mypy src/warblekit
uv run lint-imports

if (( fast )); then
  exit 0
fi

shellcheck -x scripts/*.sh packaging/linux/*.sh .githooks/pre-push .githooks/pre-commit

uv run --frozen --no-sync python scripts/check_powershell.py

uv run python scripts/generate_notices.py --check-release
uv run python scripts/generate_notices.py --check
uv run pytest -m licensing
uv run pytest -m unit
uv run pytest -m ui

# A mixed UI-then-unit process catches NiceGUI state that leaks between tests
# even though the split runs above isolate each marker in its own process.
uv run pytest -q \
  tests/ui/test_accessibility.py::test_the_empty_page_has_one_h1_and_named_landmarks \
  tests/unit/test_semantics.py::test_dialog_headings_are_programmatically_focusable_and_marked

self_test_home="$(mktemp -d "${TMPDIR:-/tmp}/warblekit-selftest.XXXXXX")"
trap 'rm -rf "$self_test_home"' EXIT
WARBLEKIT_HOME="$self_test_home" uv run warblekit --self-test

# The pinned vendor set is optional locally, but if present it must
# match vendor.lock.json before the integration layer uses it.
if [[ -x vendor/ffmpeg/ffmpeg || -x vendor/deno/deno ]]; then
  scripts/vendor-fetch.sh --verify-only
fi

# Integration tests need the real tools: use PATH, or the vendored set when present.
if command -v ffmpeg >/dev/null 2>&1 && command -v ffprobe >/dev/null 2>&1; then
  uv run pytest -m integration
elif [[ -d vendor ]]; then
  uv run pytest -m integration
else
  echo "check.sh: ffmpeg/ffprobe not found; skipping integration tests" >&2
fi
