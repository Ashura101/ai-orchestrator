"""Keep agy's writes inside the worktree.

Two layers, both verified against agy on macOS in M3:

1. OS wall (macOS): agy runs under `sandbox-exec` with a profile that denies
   file writes anywhere in $HOME except the worktree, the worktree's git
   metadata and agy's own state/caches. It covers agy's file tools and every
   shell command it runs (shell, node, mkdir... all get EPERM). agy's own
   `--sandbox` can't nest inside it (sandbox_apply: Operation not permitted),
   and it would not help anyway: it lets commands write anywhere in $HOME.

2. agy permission rules (all platforms): agy's file tools (write_file,
   edit_file) can write anywhere by default. agy permission rules can stop that:
a `write_file(<dir>/)` deny rule blocks writes and edits anywhere under <dir>,
paths are resolved through symlinks before the check, and deny rules apply in
every mode, including headless accept-edits.

Deny beats allow, so "deny everything except the worktree" can't be written
directly. Instead we deny every sibling of every directory on the path from `/`
down to the worktree. That covers everything that exists outside the worktree
when the run starts, including the user's repo, the rest of the run folder
(state.json, plans, reports) and the user's dotfiles and agent configs.

Not covered: a brand-new top-level entry created during the run in one of those
ancestor directories. The orchestrator also checks the user's repo after every
Gemini call (see Orchestrator._check_repo_untouched).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

USER_SETTINGS = Path("~/.gemini/antigravity-cli/settings.json").expanduser()


def _rule(p: Path) -> str:
    try:
        is_dir = p.is_dir()
    except OSError:
        is_dir = False
    return f"write_file({p}/)" if is_dir else f"write_file({p})"


def write_deny_rules(workspace: Path, extra: list[str] | None = None) -> list[str]:
    ws = workspace.resolve()
    rules: list[str] = []
    for parent, keep in zip(reversed(ws.parents), list(reversed(ws.parents))[1:] + [ws]):
        try:
            children = list(parent.iterdir())
        except OSError:
            continue
        for child in children:
            if child == keep:
                continue
            rules.append(_rule(child))
            if child.is_symlink():  # e.g. /tmp -> /private/tmp: deny the target too
                try:
                    target = child.resolve()
                except OSError:
                    continue
                if target != ws and ws not in target.parents and target not in ws.parents:
                    rules.append(_rule(target))
    for e in extra or []:
        rules.append(_rule(Path(os.path.expanduser(e)).resolve()))
    return sorted(set(rules))


def session_settings(workspace: Path, extra: list[str] | None = None, user_settings: Path = USER_SETTINGS) -> dict:
    """Settings for `agy --settings`: the user's allow/ask rules plus our write denies."""
    perms: dict[str, list[str]] = {}
    try:
        user = json.loads(user_settings.read_text())
        perms = {k: list(v) for k, v in (user.get("permissions") or {}).items() if isinstance(v, list)}
    except (OSError, ValueError):
        pass
    perms["deny"] = sorted(set(perms.get("deny", [])) | set(write_deny_rules(workspace, extra)))
    return {"allowNonWorkspaceAccess": False, "permissions": perms}


def seatbelt_available() -> bool:
    return sys.platform == "darwin" and shutil.which("sandbox-exec") is not None


def _git_dir(workspace: Path) -> Path | None:
    """A linked worktree keeps its index and HEAD in <repo>/.git/worktrees/<name>."""
    try:
        out = subprocess.run(["git", "rev-parse", "--absolute-git-dir"], cwd=workspace,
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    gd = Path(out.stdout.strip()).resolve()
    return None if gd == workspace.resolve() / ".git" else gd


def _sb_str(p: Path) -> str:
    return '"' + str(p).replace("\\", "\\\\").replace('"', '\\"') + '"'


def seatbelt_profile(workspace: Path, extra_writable: list[str] | None = None, home: Path | None = None,
                     agent_state: list[str] | None = None) -> str:
    """agent_state: paths under home (relative) that the agent CLI itself keeps state in.
    Each is allowed as a prefix, so `.claude` also covers `.claude.json` and its temp files."""
    home = (home or Path.home()).resolve()
    writable = [workspace.resolve(), home / "Library" / "Caches"]
    prefixes = [home / rel for rel in (agent_state if agent_state is not None else [".gemini"])]
    gd = _git_dir(workspace)
    if gd:
        writable.append(gd)
    writable += [Path(os.path.expanduser(e)).resolve() for e in extra_writable or []]
    allow = "\n".join([f"  (subpath {_sb_str(p)})" for p in writable] +
                      [f'  (regex #"^{re.escape(str(p))}")' for p in prefixes])
    return (
        "(version 1)\n"
        "(allow default)\n"
        f"(deny file-write* (subpath {_sb_str(home)}))\n"
        f"(allow file-write*\n{allow})\n"
        # agy may keep its state in ~/.gemini, but must not rewrite its own permission settings.
        f"(deny file-write* (literal {_sb_str(home / '.gemini' / 'antigravity-cli' / 'settings.json')}))\n"
    )
