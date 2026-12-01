"""Rebuild ``src/stemforge/assets/stemforge.ico`` from the Badge sources.

The 16, 20, and 24 px frames are hand-hinted so the four bars land on whole
pixels; 32, 40, and 48 are exact 2x copies of them, because Windows loads one
frame for the window icon and halves it for the title bar. The larger frames are
vector renders, and 256 stays PNG-compressed.

``rsvg-convert`` and ImageMagick's ``magick`` must be on PATH; this is developer
tooling, not a release build step.
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ASSETS = REPO_ROOT / "src" / "stemforge" / "assets"
ICON = ASSETS / "stemforge.ico"
VECTOR = ASSETS / "stemforge.svg"
HINTED = {
    16: Path(__file__).with_name("badge-16.svg"),
    20: Path(__file__).with_name("badge-20.svg"),
    24: Path(__file__).with_name("badge-24.svg"),
}
DOUBLED = {32: 16, 40: 20, 48: 24}
VECTOR_FRAMES = (64, 96, 128, 256)
FRAME_ORDER = (256, 128, 96, 64, 48, 40, 32, 24, 20, 16)


def _run(*argv: str) -> None:
    subprocess.run(argv, check=True)


def _render(source: Path, size: int, target: Path) -> None:
    _run("rsvg-convert", "-w", str(size), "-h", str(size), str(source), "-o", str(target))


def _double(source: Path, size: int, target: Path) -> None:
    _run(
        "magick",
        str(source),
        "-filter",
        "point",
        "-resize",
        f"{size}x{size}",
        str(target),
    )


def _replace_256_with_png(ico: bytes, png: bytes) -> bytes:
    """Swap the assembled 256 px BMP payload for its lossless PNG source."""
    count = struct.unpack_from("<H", ico, 4)[0]
    entries = [list(struct.unpack_from("<BBBBHHII", ico, 6 + 16 * index)) for index in range(count)]
    payloads = [ico[entry[7] : entry[7] + entry[6]] for entry in entries]
    output = bytearray(ico[: 6 + 16 * count])
    cursor = len(output)
    for index, entry in enumerate(entries):
        is_256 = entry[0] == 0 and entry[1] == 0
        payload = png if is_256 else payloads[index]
        entry[6] = len(payload)
        entry[7] = cursor
        struct.pack_into("<BBBBHHII", output, 6 + 16 * index, *entry)
        output += payload
        cursor += len(payload)
    return bytes(output)


def main() -> int:
    for tool in ("rsvg-convert", "magick"):
        if shutil.which(tool) is None:
            raise SystemExit(f"packaging/icon/build.py: {tool} is not on PATH")

    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        frames: dict[int, Path] = {}
        for size, source in HINTED.items():
            frames[size] = work / f"badge-{size}.png"
            _render(source, size, frames[size])
        for size, source_size in DOUBLED.items():
            frames[size] = work / f"badge-{size}.png"
            _double(frames[source_size], size, frames[size])
        for size in VECTOR_FRAMES:
            frames[size] = work / f"badge-{size}.png"
            _render(VECTOR, size, frames[size])

        assembled = work / "assembled.ico"
        _run(
            "magick",
            *(str(frames[size]) for size in FRAME_ORDER),
            "-type",
            "TrueColorAlpha",
            "-depth",
            "8",
            str(assembled),
        )
        png = frames[256].read_bytes()
        ICON.write_bytes(_replace_256_with_png(assembled.read_bytes(), png))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
