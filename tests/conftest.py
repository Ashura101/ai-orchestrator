import subprocess
from pathlib import Path

import pytest

from ai_orchestrator.config import Config, VerifyCmd
from ai_orchestrator.agents.mock import MOCK_FILE


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    (r / "README.md").write_text("# test repo\n")
    _git(r, "add", ".")
    _git(r, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "init")
    return r


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    return Config(
        runs_root=str(tmp_path / "runs"),
        verification=[VerifyCmd(name="mockfile", run=f"test -f {MOCK_FILE}")],
        plan_approval="never",  # most tests run straight through; test_approval.py covers the pause
        check_load_limit=0,  # don't wait on the developer's machine load; test_resume.py covers the wait
    )
