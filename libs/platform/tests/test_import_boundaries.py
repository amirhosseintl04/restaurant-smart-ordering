"""Import boundaries between workspace members (backlog F1-03, F1-14; CLAUDE.md rule 3; ADR-15).

Every member shares the local `.venv`, so a stray `import catalog_service` inside Order would
import fine. Each member's manifest therefore bans the other deployable packages through ruff
`TID251`. The member `dev` groups, which CI installs with `uv sync --package <member>`, must
hold tools only, never another workspace member.
"""

import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


def _members() -> dict[Path, dict]:
    manifests = {}
    for parent in ("libs", "services", "adapters"):
        for manifest in sorted((REPO_ROOT / parent).glob("*/pyproject.toml")):
            manifests[manifest.parent] = tomllib.loads(manifest.read_text(encoding="utf-8"))
    return manifests


def _package(member_dir: Path) -> str:
    (package,) = [p.name for p in (member_dir / "src").iterdir() if p.is_dir()]
    return package


MEMBERS = _members()
PACKAGES = {member_dir: _package(member_dir) for member_dir in MEMBERS}
DEPLOYABLE = {pkg for pkg in PACKAGES.values() if pkg != "platform_lib"}
DISTRIBUTIONS = {data["project"]["name"] for data in MEMBERS.values()}


def test_root_lint_selects_the_banned_api_rule() -> None:
    root = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "TID251" in root["tool"]["ruff"]["lint"]["select"]


@pytest.mark.parametrize("member_dir", list(MEMBERS), ids=lambda p: p.name)
def test_member_bans_every_other_deployable_package(member_dir: Path) -> None:
    ruff = MEMBERS[member_dir]["tool"]["ruff"]
    assert ruff["extend"] == "../../pyproject.toml"
    banned = set(ruff["lint"]["flake8-tidy-imports"]["banned-api"])
    assert banned == DEPLOYABLE - {PACKAGES[member_dir]}


@pytest.mark.parametrize("member_dir", list(MEMBERS), ids=lambda p: p.name)
def test_member_dev_group_holds_tools_only(member_dir: Path) -> None:
    group = MEMBERS[member_dir]["dependency-groups"]["dev"]
    names = {re.split(r"[\s<>=!~\[;]", entry, maxsplit=1)[0] for entry in group}
    assert {"pytest", "ruff"} <= names
    assert not names & DISTRIBUTIONS, "a workspace member in a dev group breaks CI isolation"


def _ruff(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--no-cache", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def test_stray_cross_service_import_fails_ruff(tmp_path: Path) -> None:
    """Scratch copy of the root and Order manifests with a deliberate stray import."""
    shutil.copy(REPO_ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    member = tmp_path / "services" / "order"
    package = member / "src" / "order_service"
    package.mkdir(parents=True)
    shutil.copy(REPO_ROOT / "services" / "order" / "pyproject.toml", member / "pyproject.toml")
    (package / "allowed.py").write_text(
        "import platform_lib\nfrom order_service import domain\n\nprint(platform_lib, domain)\n",
        encoding="utf-8",
    )
    assert _ruff("services/order", cwd=tmp_path).returncode == 0

    (package / "stray.py").write_text(
        "import catalog_service\nfrom catalog_service.domain import x\n\n"
        "print(catalog_service, x)\n",
        encoding="utf-8",
    )
    result = _ruff("services/order", cwd=tmp_path)
    assert result.returncode == 1
    assert result.stdout.count("TID251") == 2
    assert "`catalog_service` is banned" in result.stdout
