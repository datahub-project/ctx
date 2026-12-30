# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""How ctx runs git: never waiting forever, never reading the terminal, and reading a commit once."""

import shutil
import subprocess
import time
from pathlib import Path

import click
import pytest
from click.testing import CliRunner
from conftest import git

from datahub_context import (
    agent_skills,
    cli,
    codeowners,
    gitrun,
    integrations,
    lifecycle,
    pages,
    status,
)
from datahub_context import deploy as dp
from datahub_context.answer import selection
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
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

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


# ------------------------------------------------------------------------------------------- paths git would quote

# git quotes each of these in a listing unless it is asked for `-z`, but for the second, which a listing split on
# whitespace breaks.
ODD = [
    "guides/café.md",
    "guides/two words.md",
    'guides/a "quoted" page.md',
    "guides/日本.md",
    "guides/back\\slash.md",
]


def _guide(name: str, text: str = "Text.") -> str:
    return f"---\nid: guide:{name}\ntype: Guide\ntitle: {name}\ndescription: d\n---\n{text}\n"


def _odd_repo(tmp_path: Path) -> tuple[Path, str]:
    """A repo whose second commit adds a page at each path in ODD. Returns (path, the first commit)."""
    root = tmp_path / "odd"
    (root / "guides").mkdir(parents=True)
    (root / "ctx.yaml").write_text("exclude: []\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "c1")
    base = git(root, "rev-parse", "HEAD").strip()
    for i, path in enumerate(ODD):
        (root / path).write_text(_guide(f"g{i}"))
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "c2")
    return root, base


def test_deploy_lists_and_reads_a_page_whatever_its_path(tmp_path):
    """A path left out here is a page that never reaches DataHub, or that is removed from it when a published file
    takes such a name, with nothing said."""
    pytest.importorskip("datahub.ingestion.source.github_documents.github_api")
    root, _ = _odd_repo(tmp_path)
    client = dp.LocalGitClient(str(root), "HEAD")
    files, _ = client.list_matching_files("o/r", "main", "", [".md"])
    assert sorted(f.path for f in files) == sorted(ODD)
    for f in files:
        assert client.fetch_file_content("o/r", f.path, "main").startswith("---\nid:")
    assert sorted(f.path for f in files) == sorted(
        p.path for p in Repo(root, ref="HEAD").pages()
    )


def test_what_a_branch_changes_is_listed_whatever_the_path(tmp_path):
    root, base = _odd_repo(tmp_path)
    assert Repo(root, ref="HEAD").changed(base) == sorted(ODD)
    # ctx status: committed on the branch, then edited, renamed and added but not committed.
    assert status._changed(Repo(root), base) == sorted(ODD)
    (root / ODD[0]).write_text(_guide("g0", "Edited."))
    git(root, "mv", ODD[1], "guides/three more words.md")
    (root / "guides" / "ñew.md").write_text("x\n")
    assert status._changed(Repo(root), None) == sorted(
        [ODD[0], "guides/three more words.md", "guides/ñew.md"]
    )


def test_ctx_test_sees_a_changed_page_or_eval_whatever_its_path(tmp_path):
    root, base = _odd_repo(tmp_path)
    g = selection.Git(root)
    assert sorted(selection.touched_pages(g, base, "HEAD")) == sorted(ODD)
    (root / "guides" / "año one.yaml").write_text(
        "id: eval:e1\nkind: Nope\nquestion: q\n"
    )
    skill = root / "skills" / "résumé notes"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: notes\ndescription: d\n---\nx\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "c3")
    assert [e["path"] for e in selection.not_read_evals(g, "HEAD")] == [
        "guides/año one.yaml"
    ]
    assert selection.touched_skills(g, "HEAD~1", "HEAD") == {"skill:résumé notes"}


def _last_change(root: Path, path: str):
    client = dp.LocalGitClient(str(root), "HEAD")
    return lifecycle.last_change(
        client._git, client.show, "HEAD", path, lambda _, text: ("", text)
    )


def test_a_pages_last_change_is_found_whatever_its_path(tmp_path):
    """A page whose history cannot be read is never certified. The last commits also move a page: one as it is, one
    rewritten past what git's rename detection matches."""
    root, _ = _odd_repo(tmp_path)
    (root / "guides" / "at @@ sign.md").write_text(_guide("at"))
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "c3")
    head = git(root, "rev-parse", "HEAD").strip()
    for path in ODD:
        assert (
            _last_change(root, path).commit == git(root, "rev-parse", "HEAD~1").strip()
        ), path
    assert _last_change(root, "guides/at @@ sign.md").commit == head
    (root / ODD[0]).unlink()
    (root / "guides" / "thé.md").write_text(_guide("g0", "All new text. " * 40))
    git(root, "mv", ODD[2], "guides/moved ñ.md")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "c4")
    change = _last_change(root, "guides/thé.md")
    assert change.commit == git(root, "rev-parse", "HEAD").strip()
    assert change.moved_from == ODD[0]
    # A plain move changes nothing a reader sees: the change is still the commit that wrote the page.
    assert (
        _last_change(root, "guides/moved ñ.md").commit
        == git(root, "rev-parse", "HEAD~2").strip()
    )


def test_two_spellings_of_one_accent_have_their_own_history(tmp_path):
    """é as one character, and as e with a combining accent, are two files to git. macOS git rewrites the second to
    the first in its arguments, and one page's edit would then hide behind the other's history."""
    root = tmp_path / "nfd"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    # As a clone made on a Mac is set up; the paths go straight to the index, as a Mac's disk may hold only one.
    git(root, "config", "core.precomposeunicode", "true")
    one, two = "caf\u00e9.md", "cafe\u0301.md"

    first = _commit_index(root, {one: _guide("one"), two: _guide("two")})
    second = _commit_index(root, {two: _guide("two", "Edited.")})
    assert _last_change(root, one).commit == first
    assert _last_change(root, two).commit == second
    # ctx status: the second page now reads as the first did, which is a change to it.
    third = _commit_index(root, {two: _guide("one")})
    assert status.seen_changes(Repo(root, ref=third), first, [two]) == [two]


@pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="needs ssh-keygen to sign")
def test_a_signed_commit_is_read_when_git_is_set_to_show_signatures(tmp_path):
    """`log.showSignature` puts the signature check in git log's output, ahead of what ctx asked for."""
    root, key = tmp_path / "signed", tmp_path / "key"
    root.mkdir()
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True
    )
    public = key.with_suffix(".pub").read_text()
    (tmp_path / "signers").write_text(f"t@example.com {public}")
    git(root, "init", "-q", "-b", "main")
    for name, value in {
        "user.email": "t@example.com",
        "gpg.format": "ssh",
        "user.signingkey": str(key.with_suffix(".pub")),
        "gpg.ssh.allowedSignersFile": str(tmp_path / "signers"),
        "log.showSignature": "true",
    }.items():
        git(root, "config", name, value)
    (root / "a.md").write_text(_guide("a"))
    git(root, "add", "-A")
    git(root, "commit", "-q", "-S", "-m", f"start {integrations.CTX_COMMIT}")
    assert "signature" in git(root, "log", "--format=%s")
    head = git(root, "rev-parse", "HEAD").strip()
    assert _last_change(root, "a.md").commit == head
    assert integrations.ctx_committed(root, "a.md")
    assert integrations.only_ctx_history(root)


def _commit_index(root: Path, files: dict[str, str]) -> str:
    """Commit `files` through the index alone, as a Mac's disk refuses some names. `\\udce9` is the byte 0xe9."""
    entries = b""
    for path, text in files.items():
        oid = gitrun.run(
            ["-C", str(root), "hash-object", "-w", "--stdin"], input=text
        ).stdout.strip()
        entries += f"100644 {oid}\t{path}\0".encode(errors="surrogateescape")
    gitrun.run(["-C", str(root), "update-index", "-z", "--index-info"], input=entries)
    git(root, "commit", "-q", "-m", "c")
    return git(root, "rev-parse", "HEAD").strip()


def test_a_file_name_that_is_not_utf8_stops_no_command(tmp_path):
    """Linux allows such a name, and one anywhere in the repo made every listing of a commit fail."""
    root, base = _odd_repo(tmp_path)
    head = _commit_index(
        root, {"assets/\udcff.png": "x", "guides/caf\udce9.md": _guide("latin1")}
    )
    listed = sorted([*ODD, r"assets/\xff.png", r"guides/caf\xe9.md"])
    for ref in ("HEAD", head):  # a branch name is listed on its own, a commit id once
        repo = Repo(root, ref=ref)
        assert repo.files() == sorted(["ctx.yaml", *listed]), ref
        assert repo.changed(base) == listed, ref
    assert set(status._changed(Repo(root), base)) == set(listed)
    g = selection.Git(root)
    assert sorted(selection.touched_pages(g, base, "HEAD")) == sorted(ODD)
    said = CliRunner().invoke(cli.main, ["check", "--repo", str(root), "--ref", "HEAD"])
    assert r"guides/caf\xe9.md  no frontmatter" in said.output


def test_deploy_says_which_page_it_could_not_read(tmp_path):
    """A page whose name is not UTF-8 cannot be named in DataHub: the rest are published, and a warning names it."""
    pytest.importorskip("datahub.ingestion.source.github_documents.github_api")
    from datahub.ingestion.run.pipeline import Pipeline

    root, _ = _odd_repo(tmp_path)
    _commit_index(root, {"guides/caf\udce9.md": _guide("latin1")})
    rec = dp.recipe(
        repo_path=root,
        prefix="",
        owner_repo="example-org/context",
        branch="main",
        ref="HEAD",
        target={},
        sink={"type": "file", "config": {"filename": str(tmp_path / "mcps.json")}},
    )
    rec["source"]["config"]["stateful_ingestion"] = {"enabled": False}
    pipeline = Pipeline.create(rec)
    pipeline.run()
    source = pipeline.source
    assert not source.report.failures
    published = {d["path"] for d in source.documents if d["kind"] == "page"}
    assert published == set(ODD)
    [unread] = [
        w for w in source.report.warnings if w.title == "Repository file not read"
    ]
    assert r"path=guides/caf\xe9.md" in list(unread.context)[0]


def test_an_ignored_file_is_told_from_the_rest_whatever_its_path(tmp_path):
    root, _ = _odd_repo(tmp_path)
    (root / ".gitignore").write_text("*.bin\nguides/two*\n")
    paths = ["a.bin", "guides/é x.bin", 'guides/"q".bin', "guides/ok é.md", ODD[1]]
    assert gitrun.ignored(root, paths) == set(paths[:3])  # git tracks the last one
    assert gitrun.ignored(root, paths, no_index=True) == {*paths[:3], ODD[1]}
    assert gitrun.ignored(tmp_path, ["a.bin"]) == set()  # not a git repo


def test_an_ignored_file_in_a_skill_is_left_out_whatever_its_path(tmp_path):
    root, _ = _odd_repo(tmp_path)
    skill = root / "skills" / "notes"
    (skill / "assets").mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: notes\ndescription: d\n---\nx\n")
    (skill / "assets" / "café one.bin").write_bytes(b"\x00\x01")
    (root / ".gitignore").write_text("*.bin\n")
    repo = Repo(root)
    assert agent_skills._bundle_files(repo, repo.files(), "skills/notes") == [
        "skills/notes/SKILL.md"
    ]


def test_import_stages_what_git_does_not_ignore_whatever_the_path(tmp_path):
    root, _ = _odd_repo(tmp_path)
    (root / ".gitignore").write_text("guides/café*\n")
    (root / "guides" / "café two.md").write_text("x\n")
    (root / "guides" / "plain.md").write_text("x\n")
    staged = cli._stage(root, "", ["guides/café two.md", "guides/plain.md"], [])
    assert staged.count == 1
    assert staged.notes == [
        "not staged, as git ignores them (.gitignore): guides/café two.md"
    ]


def test_a_file_the_base_lacks_reads_as_missing_whatever_its_path(tmp_path):
    """`ctx status` reads each new eval at the base; git answers `<ref>:<path> missing`, spaces and all."""
    root, base = _odd_repo(tmp_path)
    got = Repo(root)._read_at(base, [ODD[1], "ctx.yaml", ODD[0], "a b 12.yaml"])
    assert got == {
        ODD[1]: None,
        "ctx.yaml": "exclude: []\n",
        ODD[0]: None,
        "a b 12.yaml": None,
    }
