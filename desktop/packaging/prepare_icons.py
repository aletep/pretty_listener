from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image


PNG_SIZES = (16, 32, 48, 64, 128, 256, 512, 1024)


def prepare_icons(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as image:
        master = image.convert("RGBA")
        for size in PNG_SIZES:
            resized = master.resize((size, size), Image.Resampling.LANCZOS)
            resized.save(destination / f"pretty-listener-{size}.png")
        master.save(
            destination / "pretty-listener.ico",
            sizes=[(size, size) for size in PNG_SIZES if size <= 256],
        )
        master.save(
            destination / "pretty-listener.icns",
            format="ICNS",
            sizes=[(size, size) for size in PNG_SIZES],
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    prepare_icons(args.source, args.destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
