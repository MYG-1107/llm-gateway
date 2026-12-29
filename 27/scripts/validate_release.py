"""Validate that a release tag matches the package, API, and changelog versions."""

from __future__ import annotations

import argparse
import os
import re
import tomllib
from pathlib import Path

TAG_PATTERN = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
APP_VERSION_PATTERN = re.compile(r'version\s*=\s*["\']([^"\']+)["\']')


def validate_release_tag(tag: str, root: Path) -> str:
    """Return the release version or raise ValueError when repository metadata disagrees."""
    match = TAG_PATTERN.fullmatch(tag)
    if match is None:
        raise ValueError("Release tags must use stable SemVer form vMAJOR.MINOR.PATCH.")

    version = ".".join(match.groups())
    pyproject_path = root / "pyproject.toml"
    app_path = root / "app" / "main.py"
    changelog_path = root / "CHANGELOG.md"

    try:
        package_data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        app_source = app_path.read_text(encoding="utf-8")
        changelog = changelog_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Required release metadata is missing: {exc.filename}") from exc

    package_version = package_data.get("project", {}).get("version")
    if package_version != version:
        raise ValueError(
            f"Tag version {version} does not match pyproject.toml version {package_version!r}."
        )

    app_match = APP_VERSION_PATTERN.search(app_source)
    if app_match is None:
        raise ValueError("Could not find the FastAPI application version in app/main.py.")
    if app_match.group(1) != version:
        raise ValueError(
            f"Tag version {version} does not match FastAPI version {app_match.group(1)!r}."
        )

    changelog_header = re.compile(
        rf"^## \[{re.escape(version)}\] - [0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$",
        re.MULTILINE,
    )
    if changelog_header.search(changelog) is None:
        raise ValueError(
            f"CHANGELOG.md must contain a dated heading for version {version}."
        )

    return version


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tag",
        default=os.environ.get("GITHUB_REF_NAME", ""),
        help="Stable SemVer tag to validate (defaults to GITHUB_REF_NAME).",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd(), help=argparse.SUPPRESS)
    args = parser.parse_args()

    try:
        version = validate_release_tag(args.tag, args.root)
    except ValueError as exc:
        parser.error(str(exc))

    print(f"Release tag v{version} matches package, API, and changelog metadata.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
