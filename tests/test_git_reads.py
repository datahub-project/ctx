# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""How ctx runs git: never waiting forever, never reading the terminal, and reading a commit once."""

import subprocess
import time
from pathlib import Path

import click
import pytest
from conftest import git

from datahub_context import codeowners, gitrun, pages
from datahub_context.pages import Repo


def _repo(tmp_path: Path) -> tuple[Path, str]:
    """A repo with a context root `ctx/`, a CODEOWNERS file at the git root, and one file of each kind a read
    can meet. Returns (path, commit id)."""
    root = tmp_path / "r"
    (root / "ctx" / "guides").mkdir(parents=True)
    (root / ".github").mkdir()
    (root / ".github" / "CODEOWNERS").write_text("* @team\n")
    (root / "ctx" / "ctx.yaml").write_text("exclude: []\n")
    (root / "ctx" / "guides" / "a.md").write_text("---\ntype: Guide\n---\n# A\n")
    (root / "ctx" / "guides" / "crlf.md").write_bytes(b"line one\r\nline two\r\n")
    (root / "ctx" / "guides" / "latin1.md").write_bytes("caf\xe9\n".encode("latin-1"))
    (root / "ctx" / "guides" / "big.md").write_text("x" * 5000)
    (root / "ctx" / "guides" / "café.md").write_text("# Café\n")
    (root / "ctx" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (root / "outside.md").write_text("not context\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "c")
    return root, git(root, "rev-parse", "HEAD").strip()


def _count_git(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []
    real = gitrun.run

    def counting(args, **kw):
        calls.append(list(args))
        return real(args, **kw)

    monkeypatch.setattr(gitrun, "run", counting)
    return calls


# ------------------------------------------------------------------------------------------- gitrun


@pytest.mark.parametrize(
    ("args", "sub"),
    [
        (["-C", "/r", "show", "HEAD:a"], "show"),
        (
            ["-C", "/r", "-c", "user.name=ctx", "-c", "x=y", "commit-tree", "t"],
            "commit-tree",
        ),
        (["--git-dir", "/r/.git", "--literal-pathspecs", "ls-tree", "HEAD"], "ls-tree"),
        (["-C", "/r"], ""),
    ],
)
def test_the_subcommand_is_found_past_global_options(args, sub):
    assert gitrun.subcommand(args) == sub


def test_a_git_that_never_answers_stops_with_a_message_naming_it(tmp_path):
    started = time.monotonic()
    with pytest.raises(gitrun.GitTimeout) as e:
        gitrun.run(
            ["-C", str(tmp_path), "-c", "alias.stall=!sleep 30", "stall"], timeout=0.5
        )
    assert time.monotonic() - started < 10
    assert "`git stall`" in e.value.message and str(tmp_path) in e.value.message
    # The CLI prints it as an error line; telemetry's own git calls still catch it.
    assert isinstance(e.value, click.ClickException)
    assert isinstance(e.value, subprocess.SubprocessError)


def test_git_never_reads_the_terminal(tmp_path):
    """With no input given, git's stdin is empty: a command that reads it ends at once instead of waiting."""
    out = gitrun.run(["-C", str(tmp_path), "-c", "alias.echo=!cat", "echo"], timeout=10)
    assert out.stdout == ""


def test_input_larger_than_any_pipe_buffer_reaches_git_whole(tmp_path):
    """Input goes through a file, so a writer can never block on a full pipe while git blocks on its output."""
    payload = "".join(f"line {i:07d}\n" for i in range(150_000))  # about 2 MB
    out = gitrun.run(
        ["-C", str(tmp_path), "-c", "alias.echo=!cat", "echo"],
        input=payload,
        timeout=60,
    )
    assert out.stdout == payload


@pytest.mark.parametrize(
    ("sub", "limit"),
    [
        ("show", gitrun.TIMEOUT),
        ("ls-tree", gitrun.TIMEOUT),
        ("push", None),
        ("fetch", None),
        ("commit", None),
    ],
)
def test_only_commands_that_wait_on_a_remote_or_a_hook_run_without_a_limit(
    monkeypatch, sub, limit
):
    seen = {}

    def fake(cmd, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake)
    gitrun.run(["-C", "/r", sub])
    assert seen["timeout"] == limit and seen["stdin"] is subprocess.DEVNULL


# ------------------------------------------------------------------------------------------- reading a commit


def test_a_repo_at_a_commit_reads_what_git_show_reads(tmp_path):
    root, commit = _repo(tmp_path)
    at, by_name = Repo(root, commit, "ctx"), Repo(root, "main", "ctx")
    assert at.files() == by_name.files()
    assert "logo.png" in at.files() and not any("outside" in f for f in at.files())
    for rel in [*at.files(), "missing.md", "guides/nope.yaml"]:
        assert at.read(rel) == by_name.read(rel), rel
    assert at.read("guides/crlf.md") == "line one\nline two\n"
    assert (
        at.read("guides/café.md") == "# Café\n"
    )  # git quotes such a name unless asked not to
    assert at.read("guides/latin1.md") is None  # not UTF-8
    assert at.read("missing.md") is None
    assert at.read_bytes("logo.png") == b"\x89PNG\r\n\x1a\n"
    assert codeowners.load(at) == codeowners.load(by_name)
    assert codeowners.load(at)[0] == ".github/CODEOWNERS"


def test_a_repo_at_a_commit_lists_and_reads_its_files_in_two_git_calls(
    monkeypatch, tmp_path
):
    root, commit = _repo(tmp_path)
    pages._SNAPSHOTS.clear()
    calls = _count_git(monkeypatch)
    for _ in range(3):  # several Repos at one commit, as a deploy makes
        repo = Repo(root, commit, "ctx")
        for rel in repo.files():
            if rel.endswith(".md"):
                repo.read(rel)
        repo.config()
        codeowners.load(repo)
        repo.read("missing.md")
    assert [gitrun.subcommand(c) for c in calls] == ["config", "ls-tree", "cat-file"]


def test_a_large_file_is_read_from_git_when_asked_for(monkeypatch, tmp_path):
    root, commit = _repo(tmp_path)
    pages._SNAPSHOTS.clear()
    monkeypatch.setattr(pages, "_SNAPSHOT_MAX_BYTES", 1000)
    calls = _count_git(monkeypatch)
    repo = Repo(root, commit, "ctx")
    assert repo.read("guides/big.md") == "x" * 5000
    assert repo.read("guides/a.md").startswith("---")
    assert [gitrun.subcommand(c) for c in calls] == [
        "config",
        "ls-tree",
        "cat-file",
        "show",
    ]


def test_a_repo_at_a_branch_reads_git_each_time(monkeypatch, tmp_path):
    """A branch can move, so nothing read at one is kept."""
    root, _ = _repo(tmp_path)
    repo = Repo(root, "main", "ctx")
    assert repo.read("guides/a.md").startswith("---")
    (root / "ctx" / "guides" / "a.md").write_text("changed\n")
    git(root, "commit", "-qam", "c2")
    assert repo.read("guides/a.md") == "changed\n"


def test_a_missing_object_leaves_the_other_files_readable(tmp_path):
    """A damaged clone: one file's object is gone. That file reads as missing, as before; the rest still read."""
    root, commit = _repo(tmp_path)
    oid = git(root, "rev-parse", f"{commit}:ctx/guides/a.md").strip()
    (root / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
    repo = Repo(root, commit, "ctx")
    assert repo.read("guides/a.md") is None
    assert repo.config() == {"exclude": []}
    assert codeowners.load(repo)[0] == ".github/CODEOWNERS"


def test_a_commit_this_clone_lacks_reads_as_missing(tmp_path):
    root, _ = _repo(tmp_path)
    repo = Repo(root, "1" * 40, "ctx")
    assert repo.read("ctx.yaml") is None
    assert codeowners.load(repo) == (None, [])


def test_a_repo_below_the_git_root_reads_as_before(monkeypatch, tmp_path):
    """Paths in `git show <commit>:<path>` are from the git root, whatever folder git runs in."""
    root, commit = _repo(tmp_path)
    calls = _count_git(monkeypatch)
    repo = Repo(root / "ctx", commit, "")
    assert repo.read("ctx.yaml") is None  # there is no ctx.yaml at the git root
    assert repo.read("ctx/ctx.yaml") == "exclude: []\n"
    assert "ls-tree" not in [gitrun.subcommand(c) for c in calls[:2]]


def test_a_partial_clone_reads_each_file_on_its_own(monkeypatch, tmp_path):
    """Listing sizes in a blobless clone would fetch every file, so ctx reads only the files it asks for."""
    src, commit = _repo(tmp_path)
    git(src, "config", "uploadpack.allowFilter", "true")
    clone = tmp_path / "clone"
    subprocess.run(
        [
            "git",
            "clone",
            "-q",
            "--filter=blob:none",
            "--no-checkout",
            src.as_uri(),
            str(clone),
        ],
        check=True,
        capture_output=True,
    )
    calls = _count_git(monkeypatch)
    repo = Repo(clone, commit, "ctx")
    assert repo.read("guides/a.md").startswith("---")
    assert [gitrun.subcommand(c) for c in calls] == ["config", "show"]


def test_a_path_git_resolves_reads_as_git_show_reads_it(tmp_path):
    """An eval's `reference_query: ./q.sql` at the context root reads `./q.sql`."""
    root, commit = _repo(tmp_path)
    at, by_name = Repo(root, commit, ""), Repo(root, "main", "")
    for rel in ("./outside.md", "ctx/./ctx.yaml", "ctx/guides/../ctx.yaml"):
        assert at.read(rel) == by_name.read(rel), rel
    assert at.read("./outside.md") == "not context\n"


def test_a_name_that_differs_only_in_how_a_character_is_encoded_reads_its_own_file(
    tmp_path,
):
    """é as one character and as e plus a combining accent are two files in git. git on macOS would read the
    second as the first unless told to take the name as written."""
    from datahub_context import deploy, snapshot

    root, _ = _repo(tmp_path)
    nfc, nfd = "ctx/caf\u00e9.md", "ctx/cafe\u0301.md"
    exact = ["-c", "core.precomposeunicode=false"]
    for name, text in ((nfc, "composed\n"), (nfd, "decomposed\n")):
        blob = subprocess.run(
            ["git", *exact, "hash-object", "-w", "--stdin"],
            cwd=root,
            input=text,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
        subprocess.run(
            [
                "git",
                *exact,
                "update-index",
                "--add",
                "--cacheinfo",
                f"100644,{blob},{name}",
            ],
            cwd=root,
            check=True,
        )
    git(root, *exact, "commit", "-qm", "both")
    commit = git(root, "rev-parse", "HEAD").strip()
    for ref in ("main", commit):
        repo = Repo(root, ref, "ctx")
        assert repo.read("cafe\u0301.md") == "decomposed\n", ref
        assert repo.read("caf\u00e9.md") == "composed\n", ref
        assert repo.read_bytes("cafe\u0301.md") == b"decomposed\n", ref
    assert deploy.LocalGitClient(str(root), "main").show("main", nfd) == "decomposed\n"
    git(root, *exact, "rm", "-q", "--cached", nfc)
    git(root, *exact, "commit", "-qm", "only the decomposed one")
    assert not snapshot.has_file(root, "HEAD", nfc)
    assert snapshot.has_file(root, "HEAD", nfd)
