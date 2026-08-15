from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import tempfile
from urllib.request import Request, urlopen

from release_tools import load_linuxdeploy_manifest, verify_linuxdeploy


def fetch_linuxdeploy(
    manifest_path: Path,
    output: Path,
    supplied: Path | None = None,
) -> dict[str, object]:
    manifest = load_linuxdeploy_manifest(manifest_path)
    if output.exists() or output.is_symlink():
        return verify_linuxdeploy(output, manifest_path)
    with tempfile.TemporaryDirectory(prefix="pretty-listener-linuxdeploy-") as value:
        downloaded = Path(value) / str(manifest["filename"])
        if supplied is None:
            request = Request(
                str(manifest["url"]),
                headers={"User-Agent": "Pretty-Listener-release/1"},
            )
            with urlopen(request, timeout=120) as response, downloaded.open("wb") as handle:
                shutil.copyfileobj(response, handle, length=1024 * 1024)
        else:
            shutil.copy2(supplied, downloaded, follow_symlinks=False)
        verify_linuxdeploy(downloaded, manifest_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(downloaded, output, follow_symlinks=False)
        output.chmod(0o755)
    return verify_linuxdeploy(output, manifest_path)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fetch and verify the pinned linuxdeploy release tool."
    )
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    fetch_linuxdeploy(args.manifest, args.output, args.archive)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
