"""The Windows icon: every shell size, and hinting that survives a halved HICON.

Windows loads one ICO frame for the window icon and draws the title bar at half
that frame's size, so 32, 40, and 48 must be exact 2x copies of 16, 20, and 24.
The small frames keep the four bars on whole pixels; a resampled frame turns
them into one-pixel smears.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from functools import cached_property

import pytest

from stemforge.platform import resources

pytestmark = pytest.mark.unit

# The ICO stores the DIB in BGRA order; this is #1D1204 with full alpha.
INK = bytes((0x04, 0x12, 0x1D, 0xFF))
EXPECTED_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
DOUBLED = ((16, 32), (20, 40), (24, 48))
HINTED = (
    (16, 8, (2, 3, 5, 6, 8, 9, 11, 12), (4, 7, 10)),
    (20, 10, (2, 3, 4, 6, 7, 8, 10, 11, 12, 14, 15, 16), (5, 9, 13)),
    (24, 12, (3, 4, 5, 8, 9, 10, 13, 14, 15, 18, 19, 20), (6, 7, 11, 12, 16, 17)),
)


@dataclass(frozen=True)
class Frame:
    """One ICO directory entry and its bitmap payload."""

    size: int
    bpp: int
    payload: bytes

    @cached_property
    def pixels(self) -> bytes:
        """Top-down BGRA rows of the XOR bitmap; the AND mask is redundant."""
        _size, width, height, _planes, bits, *_rest = struct.unpack_from(
            "<IiiHHIIiiII", self.payload
        )
        assert width == self.size
        assert height == 2 * self.size
        assert bits == self.bpp == 32
        stride = width * 4
        rows = [
            self.payload[40 + row * stride : 40 + (row + 1) * stride] for row in range(self.size)
        ]
        return b"".join(reversed(rows))

    def pixel(self, x: int, y: int) -> bytes:
        offset = (y * self.size + x) * 4
        return self.pixels[offset : offset + 4]


def _frames() -> dict[int, Frame]:
    data = (resources.assets_dir() / resources.APP_ICON_ICO).read_bytes()
    count = struct.unpack_from("<H", data, 4)[0]
    directory = 6
    frames: dict[int, Frame] = {}
    for _ in range(count):
        width, _height, _colors, _reserved, _planes, bpp, size, offset = struct.unpack_from(
            "<BBBBHHII", data, directory
        )
        directory += 16
        side = width or 256
        frames[side] = Frame(side, bpp, data[offset : offset + size])
    return frames


def test_the_windows_icon_carries_every_shell_size() -> None:
    frames = _frames()

    assert tuple(sorted(frames)) == EXPECTED_SIZES
    assert {frame.bpp for frame in frames.values()} == {32}


@pytest.mark.parametrize(("small", "big"), DOUBLED)
def test_the_halved_frames_are_exact_2x_copies(small: int, big: int) -> None:
    frames = _frames()
    small_frame = frames[small]
    big_frame = frames[big]

    expected = b"".join(
        small_frame.pixel(x, y) for y in range(small) for x in range(small) for _ in range(4)
    )
    scaled = b"".join(
        big_frame.pixel(2 * x + dx, 2 * y + dy)
        for y in range(small)
        for x in range(small)
        for dy in (0, 1)
        for dx in (0, 1)
    )

    assert scaled == expected, f"{big}px is not an exact 2x copy of {small}px"


@pytest.mark.parametrize(("size", "row", "bars", "gaps"), HINTED)
def test_the_hinted_frames_keep_solid_ink_bars(
    size: int, row: int, bars: tuple[int, ...], gaps: tuple[int, ...]
) -> None:
    frame = _frames()[size]

    for x in bars:
        assert frame.pixel(x, row) == INK, f"bar pixel ({x}, {row}) is not solid ink"
    for x in gaps:
        assert frame.pixel(x, row) != INK, f"gap pixel ({x}, {row}) is not amber"
