from __future__ import annotations

from pathlib import Path
import shutil


def stage_flat_package(project_root: Path, destination: Path) -> Path:
    """Materialize the flat source tree as a conventional Python package."""
    project_root = project_root.resolve()
    destination = destination.resolve()
    if destination == project_root:
        raise ValueError("Package staging destination cannot be the project root.")

    if destination.exists():
        shutil.rmtree(destination)
    package_root = destination / "pretty_listener"
    package_root.mkdir(parents=True)

    for source in sorted(project_root.glob("*.py")):
        shutil.copy2(source, package_root / source.name)

    assets = project_root / "assets"
    if assets.is_dir():
        shutil.copytree(assets, package_root / "assets")
    return destination
