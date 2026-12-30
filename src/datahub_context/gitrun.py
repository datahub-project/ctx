# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""Running git. Every call gets no terminal input and a time limit, and input comes from a file, never a pipe,
so a git that never answers fails with a message instead of leaving ctx waiting forever."""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from typing import Any

import click

# Seconds. A local git command that has not answered by then is stuck, not slow.
TIMEOUT = 300.0
# No limit for these: they wait on a remote (git's own network timeouts bound them), or run the repo's hooks or
# filters (git-lfs, fsmonitor), which may take as long as their authors chose.
UNBOUNDED = frozenset(
    {
        "add",
        "checkout",
        "clone",
        "commit",
        "fetch",
        "ls-remote",
        "merge",
        "pull",
        "push",
        "status",
    }
)
# `<ref>:<path>` names a file in a commit by its exact characters. git on macOS rewrites a decomposed é in its
# arguments to the composed one by default, and would then read another file whose name differs only in that.
EXACT_PATH = ("-c", "core.precomposeunicode=false")
# Options that take a value before the subcommand.
_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})


class GitTimeout(click.ClickException, subprocess.SubprocessError):
    """A git command that gave no answer within its time limit."""


def subcommand(args: Sequence[str]) -> str:
    """The git subcommand in `args` (what follows `git`), past global options such as `-C <path>`."""
    skip = False
    for a in args:
        if skip:
            skip = False
        elif a in _WITH_VALUE:
            skip = True
        elif not a.startswith("-"):
            return a
    return ""


def names(out: str) -> list[str]:
    """The paths in the output of a listing with `-z` (`ls-tree --name-only`, `diff --name-only`, `grep -l`).
    Without `-z` git quotes a path with a non-ASCII character, a quote or a backslash ("guides/caf\\303\\251.md"), and
    the quoted name matches no file, so everything that lists paths asks for it."""
    return [n for n in out.split("\0") if n]


def ignored(repo: Any, paths: Sequence[str], *, no_index: bool = False) -> set[str]:
    """Those of `paths` (relative to `repo`) that git ignores; with `no_index`, a file git tracks too. None are
    outside a git repo."""
    done = run(
        [
            "-C",
            str(repo),
            "check-ignore",
            "-z",
            "--stdin",
            *(["--no-index"] if no_index else []),
        ],
        input="".join(f"{p}\0" for p in paths),
        check=False,
    )
    return set(names(done.stdout)) if done.returncode in (0, 1) else set()


def status_entries(out: str) -> list[tuple[str, str]]:
    """(the two status letters, the path) of each entry `git status --porcelain -z` lists; a rename's new path."""
    entries: list[tuple[str, str]] = []
    items = iter(out.split("\0"))
    for item in items:
        if len(item) < 4:
            continue
        entries.append((item[:2], item[3:]))
        if "R" in item[:2] or "C" in item[:2]:
            next(items, None)  # -z puts a rename's source after its destination
    return entries


def run(
    args: Sequence[str],
    *,
    cwd: Any = None,
    input: str | bytes | None = None,
    text: bool = True,
    check: bool = True,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[Any]:
    """`git <args>`, its output captured. `timeout` defaults to TIMEOUT, or none for an UNBOUNDED command.

    Input goes through a temporary file: writing it to a pipe can block while git blocks writing its output
    back, and on a Mac short of pipe memory that happens with a few KB."""
    sub = subcommand(args)
    limit = timeout if timeout is not None else (None if sub in UNBOUNDED else TIMEOUT)
    with tempfile.TemporaryFile() as f:
        if input is not None:
            f.write(input.encode() if isinstance(input, str) else input)
            f.seek(0)
        try:
            return subprocess.run(
                ["git", *args],
                cwd=cwd,
                stdin=f if input is not None else subprocess.DEVNULL,
                capture_output=True,
                text=text,
                # `-z` gives each file name's bytes, and Linux allows ones that are not UTF-8. Such a name is read as
                # `caf\xe9.md`: it can be printed, and it names no file.
                errors="backslashreplace" if text and "-z" in args else None,
                check=check,
                env=dict(env) if env is not None else None,
                timeout=limit,
            )
        except subprocess.TimeoutExpired as e:
            repo = args[list(args).index("-C") + 1] if "-C" in args else cwd
            where = f" in {repo}" if repo else ""
            raise GitTimeout(
                f"`git {sub}`{where} gave no answer in {limit:.0f} s, so ctx stopped it. "
                "Run the command again; if it stops again, check the repo with `git fsck`."
            ) from e
