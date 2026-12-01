# Icon sources

`src/stemforge/assets/stemforge.ico` is generated from the Badge sources here.
Edit a source and run:

```sh
python packaging/icon/build.py
```

| Frames | Source | Rule |
| --- | --- | --- |
| 16, 20, 24 | `badge-<size>.svg` | hand-hinted so the bars land on whole pixels |
| 32, 40, 48 | 16, 20, 24 | exact nearest-neighbour 2x, so a halved frame stays sharp |
| 64, 96, 128, 256 | `../../src/stemforge/assets/stemforge.svg` | vector render |

The 2x frames matter because the Windows window icon is one HICON: at 100%, 125%,
and 150% display scaling the system loads the 32, 40, or 48 px frame and draws
the title bar at half that size.

`build.py` needs `rsvg-convert` and ImageMagick's `magick` on PATH. It is
developer tooling; the release build consumes the committed ICO.
