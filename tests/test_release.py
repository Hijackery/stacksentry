"""Релизная ветка и локальные установщики по ОС должны быть согласованы."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from stacksentry import updates
from stacksentry.settings import BASE_DIR

WORKFLOW = BASE_DIR / ".github" / "workflows" / "release.yml"
INSTALLERS = BASE_DIR / "installers"
EXPECTED_INSTALLERS = (
    "debian.sh",
    "ubuntu.sh",
    "fedora.sh",
    "arch.sh",
    "alpine.sh",
    "opensuse.sh",
    "void.sh",
    "gentoo.sh",
    "solus.sh",
)


def _syntax_ok(path: Path) -> None:
    result = subprocess.run(
        ["bash", "-n", str(path)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, f"{path.name}: {result.stderr.strip()}"


def test_default_ref_is_release() -> None:
    assert updates.DEFAULT_REF == "release"


def test_installers_use_release_ref() -> None:
    for path in (
        BASE_DIR / "install.sh",
        BASE_DIR / "install-agent.sh",
        BASE_DIR / "install" / "stacksentry-ctl",
        BASE_DIR / "install" / "stacksentry-menu",
    ):
        text = path.read_text(encoding="utf-8")
        assert 'REPO_REF="${REPO_REF:-release}"' in text or "release" in text
        assert "${REPO_REF:-main}" not in text
        assert "UPDATE_REF:-main" not in text


def test_update_check_reads_release_for_versions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / ".stacksentry-install"
    path.write_text("REF=main\nSHA=old\nREPO=Hijackery/stacksentry\n", encoding="utf-8")
    calls: list[str] = []

    def fake_commit(repo: str, ref: str) -> dict[str, object]:
        calls.append(ref)
        return {"sha": "new", "commit": {"message": "x", "author": {"date": ""}}}

    def fake_version(repo: str, ref: str) -> str:
        calls.append(ref)
        return "1.27.0"

    monkeypatch.setattr(updates, "_remote_commit", fake_commit)
    monkeypatch.setattr(updates, "_remote_version", fake_version)
    info = updates.check_for_update(install_path=path)
    assert calls == ["release", "release"]
    assert info.update_available is True


def test_release_workflow_moves_branch_after_ci() -> None:
    assert WORKFLOW.exists(), "нет .github/workflows/release.yml"
    text = WORKFLOW.read_text(encoding="utf-8")
    assert 'workflows: ["CI"]' in text
    assert "conclusion == 'success'" in text
    assert "refs/heads/release" in text


def test_local_installers_exist_and_check_os() -> None:
    for name in EXPECTED_INSTALLERS:
        path = INSTALLERS / name
        assert path.exists(), f"нет установщика installers/{name}"
        text = path.read_text(encoding="utf-8")
        assert "/etc/os-release" in text
        assert "STACKSENTRY_REF:-release" in text
        assert "install.sh" in text
        _syntax_ok(path)


def test_installers_are_checked_in_ci() -> None:
    ci = (BASE_DIR / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "bash -n installers/*.sh" in ci
    assert "shellcheck install.sh install-agent.sh install/stacksentry-ctl" in ci
    assert "installers/*.sh" in ci


def test_install_guide_exists_and_lists_installers() -> None:
    guide = BASE_DIR / "docs" / "INSTALL.md"
    assert guide.exists(), "нет docs/INSTALL.md"
    text = guide.read_text(encoding="utf-8")
    for name in EXPECTED_INSTALLERS:
        assert f"installers/{name}" in text
    assert "release" in text


def test_readme_mentions_release_and_installers() -> None:
    for name in ("README.md", "README.en.md"):
        text = (BASE_DIR / name).read_text(encoding="utf-8")
        assert "release/install.sh" in text
        assert "installers/debian.sh" in text
        assert "docs/INSTALL.md" in text


def test_release_workflow_builds_offline_archives() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    for distro in ("debian", "fedora", "arch", "opensuse", "alpine"):
        assert f"distro: {distro}" in text, f"нет матрицы для {distro}"
        assert f"offline-{distro}" in text or "offline-${{ matrix.distro }}" in text
    assert "pip download" in text
    assert "manylinux2014_x86_64" in text
    assert "musllinux_1_2_x86_64" in text
    assert "requirements-offline.txt" in text
    assert "sha256sum" in text
    assert "SHA256SUMS" in text
    assert "gh release create" in text
    assert "gh release upload" in text


def test_install_sh_supports_offline_wheels() -> None:
    text = (BASE_DIR / "install.sh").read_text(encoding="utf-8")
    assert 'WHEELS_DIR="$SOURCE_DIR/wheels"' in text
    assert "--no-index" in text
    assert "--find-links" in text
    assert "requirements-offline.txt" in text


def test_distro_installers_skip_packages_for_local_copy() -> None:
    for name in EXPECTED_INSTALLERS:
        text = (INSTALLERS / name).read_text(encoding="utf-8")
        assert "HAS_LOCAL" in text
        assert "HAS_PYTHON" in text
        assert "import venv, ensurepip" in text


def test_install_guide_describes_offline_releases() -> None:
    text = (BASE_DIR / "docs" / "INSTALL.md").read_text(encoding="utf-8")
    assert "GitHub Releases" in text
    assert "SHA256SUMS" in text
    for distro in ("debian", "fedora", "arch", "opensuse", "alpine"):
        assert f"stacksentry-<версия>-{distro}-x86_64.tar.gz" in text


def test_readme_mentions_offline_releases() -> None:
    for name in ("README.md", "README.en.md"):
        text = (BASE_DIR / name).read_text(encoding="utf-8")
        assert "SHA256SUMS" in text
        assert "releases" in text.lower()


def test_release_matrix_covers_all_local_installers() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    for name in EXPECTED_INSTALLERS:
        distro = name.removesuffix(".sh")
        assert f"- distro: {distro}" in text, distro
