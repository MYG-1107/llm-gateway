"""Tests for version/tag/changelog consistency before publishing a release."""

from pathlib import Path

import pytest

from scripts.validate_release import validate_release_tag


def write_release_metadata(root: Path, *, package: str = "1.0.0", app: str = "1.0.0") -> None:
    (root / "app").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "llm-gateway"\nversion = "{package}"\n',
        encoding="utf-8",
    )
    (root / "app" / "main.py").write_text(
        f'application = FastAPI(version="{app}")\n',
        encoding="utf-8",
    )
    (root / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [1.0.0] - 2026-12-15\n\n- Release notes.\n",
        encoding="utf-8",
    )


def test_release_tag_matches_package_api_and_changelog(tmp_path: Path) -> None:
    write_release_metadata(tmp_path)
    assert validate_release_tag("v1.0.0", tmp_path) == "1.0.0"


@pytest.mark.parametrize("tag", ["1.0.0", "v1.0", "v1.0.0-rc.1", "latest", "v01.0.0"])
def test_rejects_non_stable_or_non_semver_tags(tmp_path: Path, tag: str) -> None:
    write_release_metadata(tmp_path)
    with pytest.raises(ValueError, match="stable SemVer"):
        validate_release_tag(tag, tmp_path)


def test_rejects_package_version_mismatch(tmp_path: Path) -> None:
    write_release_metadata(tmp_path, package="0.18.0")
    with pytest.raises(ValueError, match="pyproject.toml"):
        validate_release_tag("v1.0.0", tmp_path)


def test_rejects_fastapi_version_mismatch(tmp_path: Path) -> None:
    write_release_metadata(tmp_path, app="0.18.0")
    with pytest.raises(ValueError, match="FastAPI version"):
        validate_release_tag("v1.0.0", tmp_path)


def test_rejects_missing_dated_changelog_entry(tmp_path: Path) -> None:
    write_release_metadata(tmp_path)
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    with pytest.raises(ValueError, match="CHANGELOG.md"):
        validate_release_tag("v1.0.0", tmp_path)
