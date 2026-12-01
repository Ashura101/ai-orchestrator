"""Git helpers: baseline capture, worktree isolation and diff inspection.

Every run works in its own git worktree created from HEAD, outside the user's
repository, so the user's working tree and uncommitted changes are never touched.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


class GitError(RuntimeError):
    pass


def git(cwd: Path, *args: str) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if p.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {p.stderr.strip()}")
    return p.stdout


def repo_root(path: Path) -> Path:
    return Path(git(path, "rev-parse", "--show-toplevel").strip())


@dataclass
class Baseline:
    head: str
    branch: str
    dirty: list[str] = field(default_factory=list)


def baseline(root: Path) -> Baseline:
    head = git(root, "rev-parse", "HEAD").strip()
    branch = git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    dirty = [line[3:] for line in git(root, "status", "--porcelain").splitlines() if line.strip()]
    return Baseline(head=head, branch=branch, dirty=dirty)


def fingerprint(root: Path) -> str:
    """Cheap snapshot of the user's repo: HEAD, status and the content of uncommitted changes."""
    import hashlib

    h = hashlib.sha256()
    for args in (("rev-parse", "HEAD"), ("status", "--porcelain", "-uall"), ("diff", "HEAD")):
        h.update(git(root, *args).encode())
    return h.hexdigest()


def create_worktree(root: Path, dest: Path, branch: str, base: str) -> None:
    git(root, "worktree", "add", "-b", branch, str(dest), base)


def run_setup(commands: list[str], worktree: Path, repo: Path) -> None:
    env = {**os.environ, "AI_WORK_REPO": str(repo)}
    for cmd in commands:
        p = subprocess.run(cmd, shell=True, cwd=worktree, env=env, capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError(f"setup command failed ({cmd}): {(p.stderr or p.stdout).strip()[-500:]}")


def _pathspec(exclude: list[str]) -> list[str]:
    return ["--", ".", *[f":(exclude){p}" for p in exclude]]


def _track_untracked(worktree: Path, exclude: list[str]) -> None:
    # Intent-to-add makes new files visible to `git diff` without staging content.
    git(worktree, "add", "--intent-to-add", *_pathspec(exclude))


def changed_files(worktree: Path, base: str, exclude: list[str] | None = None) -> list[str]:
    exclude = exclude or []
    _track_untracked(worktree, exclude)
    out = git(worktree, "diff", "--name-only", base, *_pathspec(exclude))
    return sorted({line for line in out.splitlines() if line})


def diff(worktree: Path, base: str, exclude: list[str] | None = None) -> str:
    exclude = exclude or []
    _track_untracked(worktree, exclude)
    return git(worktree, "diff", base, *_pathspec(exclude))


def snapshot(worktree: Path, exclude: list[str] | None = None) -> str:
    """A git tree object of the worktree as it is now, tracked and untracked files alike, written
    through a throwaway index so the worktree's real index is untouched. Used to diff one batch."""
    exclude = exclude or []
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        for args in (["read-tree", "HEAD"], ["add", "-A", *_pathspec(exclude)]):
            subprocess.run(["git", *args], cwd=worktree, env=env, check=True, capture_output=True, text=True)
        out = subprocess.run(["git", "write-tree"], cwd=worktree, env=env, check=True, capture_output=True, text=True)
        return out.stdout.strip()


def diff_between(worktree: Path, a: str, b: str, exclude: list[str] | None = None) -> str:
    return git(worktree, "diff", a, b, *_pathspec(exclude or []))


def changed_between(worktree: Path, a: str, b: str, exclude: list[str] | None = None) -> list[str]:
    out = git(worktree, "diff", "--name-only", a, b, *_pathspec(exclude or []))
    return sorted({line for line in out.splitlines() if line})
