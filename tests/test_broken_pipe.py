# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""Output piped into a reader that stops early (`ctx check --verbose | head`): ctx stops quietly with 141 (SPEC.md §7.5),
and telemetry counts the command as interrupted, never as a crash."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from datahub_context import cli, scaffold, telemetry
from datahub_context.cli import main

# The console script, run the way it is installed; never sends telemetry.
CTX = [
    sys.executable,
    "-c",
    "from datahub_context.cli import main; main(prog_name='ctx')",
]
ENV = {**os.environ, "CTX_TELEMETRY_ENABLED": "false"}
NOISE = ("Traceback", "BrokenPipeError", "Exception ignored", "Errno 32")


def into_a_closed_pipe(
    *args: str, cwd: Path, stderr_too: bool = False
) -> tuple[int, str]:
    """ctx with stdout a pipe whose reader has already gone, so its first write fails; stderr to a file, or into the
    same pipe (`2>&1 | head`)."""
    r, w = os.pipe()
    os.close(r)
    try:
        with tempfile.TemporaryFile("w+") as err:
            code = subprocess.run(
                [*CTX, *args],
                stdout=w,
                stderr=w if stderr_too else err,
                cwd=cwd,
                env=ENV,
                timeout=120,
            ).returncode
            err.seek(0)
            return code, err.read()
    finally:
        os.close(w)


def into_a_reader_that_stops(*args: str, cwd: Path) -> tuple[int, bytes, str]:
    """ctx with stdout read for its first 64 bytes, then closed, as `| head -c 64` does."""
    with tempfile.TemporaryFile("w+") as err:
        p = subprocess.Popen(
            [*CTX, *args], stdout=subprocess.PIPE, stderr=err, cwd=cwd, env=ENV
        )
        assert p.stdout is not None
        head = os.read(p.stdout.fileno(), 64)
        p.stdout.close()
        code = p.wait(timeout=120)
        err.seek(0)
        return code, head, err.read()


@pytest.mark.parametrize(
    "args", [["explain"], ["explain", "--all"], ["plugins"], ["--help"]]
)
def test_a_reader_that_has_gone_ends_ctx_quietly(
    args: list[str], tmp_path: Path
) -> None:
    code, err = into_a_closed_pipe(*args, cwd=tmp_path)
    assert code == cli.EXIT_OUTPUT_CLOSED, err
    assert not any(n in err for n in NOISE), err
    code, _ = into_a_closed_pipe(*args, cwd=tmp_path, stderr_too=True)
    assert code == cli.EXIT_OUTPUT_CLOSED


@pytest.fixture(scope="module")
def noisy_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A repo whose `ctx check` reports far more than a pipe holds: 2000 pages with no frontmatter."""
    root = tmp_path_factory.mktemp("noisy") / "repo"
    opts = scaffold.InitOptions(
        project="Acme",
        domains=[scaffold.parse_domain("revenue:Revenue")],
        repo_id="0" * 32,
    )
    scaffold.write(root, scaffold.build(opts))
    for i in range(2000):
        (root / "domains" / "revenue" / f"page-{i}.md").write_text(
            f"no frontmatter {i}\n"
        )
    return root


@pytest.mark.parametrize("args", [["check", "--json"], ["check", "--verbose"]])
def test_a_long_output_into_a_reader_that_stops_early(
    args: list[str], noisy_repo: Path
) -> None:
    """--json writes its envelope at once; --verbose writes a line per finding."""
    code, head, err = into_a_reader_that_stops(*args, cwd=noisy_repo)
    assert head
    assert code == cli.EXIT_OUTPUT_CLOSED, err
    assert not any(n in err for n in NOISE), err


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict]:
    """Telemetry on, outside CI, sending to a list, with a fresh ~/.datahub."""
    for var in (
        *telemetry.CI_VARS,
        "GITHUB_EVENT_NAME",
        "GITHUB_WORKFLOW",
        "CTX_WORKFLOW",
        "DO_NOT_TRACK",
        *telemetry.OFF_VARS,
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(telemetry, "HOME", tmp_path / "home" / ".datahub")
    events: list[dict] = []

    class Sink(telemetry.TelemetrySink):
        def send(self, batch) -> None:
            events.extend(batch)

    monkeypatch.setattr(telemetry, "_sinks", lambda: [Sink()])
    monkeypatch.chdir(tmp_path)
    return events


def a_command_whose_output_breaks(monkeypatch: pytest.MonkeyPatch, gone: set[str]):
    """Runs a command that hits a broken pipe, with `gone` the streams whose reader went away."""
    monkeypatch.setattr(cli, "_closed_outputs", lambda: set(gone))
    dropped: list[set[str]] = []
    monkeypatch.setattr(cli, "_drop_output", lambda g: dropped.append(set(g)))

    @main.command(name="pipe-for-test", hidden=True)
    def pipe_for_test() -> None:
        raise BrokenPipeError(32, "Broken pipe")

    try:
        return CliRunner().invoke(main, ["pipe-for-test"]), dropped
    finally:
        main.commands.pop("pipe-for-test")


def by_event(sent: list[dict]) -> dict[str, dict]:
    return {e["event"]: e["properties"] for e in sent}


def test_a_reader_that_stops_early_is_an_interruption_not_a_crash(
    sent: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    res, dropped = a_command_whose_output_breaks(monkeypatch, {"stdout"})
    assert res.exit_code == cli.EXIT_OUTPUT_CLOSED and dropped == [{"stdout"}]
    got = by_event(sent)
    assert got["ctx_command"]["outcome"] == "interrupted"
    assert got["ctx_command"]["exit_code"] == cli.EXIT_OUTPUT_CLOSED
    assert "ctx_error" not in got
    assert all("exception" not in e["properties"] for e in sent)


def test_a_broken_pipe_that_is_not_the_output_is_still_a_crash(
    sent: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    """stdout and stderr still have their readers (in CI, an agent's harness): some other pipe broke."""
    res, dropped = a_command_whose_output_breaks(monkeypatch, set())
    assert res.exit_code != cli.EXIT_OUTPUT_CLOSED and not dropped
    got = by_event(sent)
    assert got["ctx_command"]["outcome"] == "crash"
    assert got["ctx_error"]["exception"] == "builtins.BrokenPipeError"


def test_the_first_run_notice_waits_for_a_stderr_someone_reads(
    sent: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`ctx ... 2>&1 | head` as a machine's first command: the notice would go nowhere, so nothing is sent or
    recorded. The next run shows the notice, then sends."""
    res, dropped = a_command_whose_output_breaks(monkeypatch, {"stdout", "stderr"})
    assert res.exit_code == cli.EXIT_OUTPUT_CLOSED
    assert dropped == [{"stdout", "stderr"}]
    assert sent == [] and not (telemetry.HOME / telemetry.STATE).exists()

    res = CliRunner().invoke(main, ["explain", "telemetry"])
    assert telemetry.NOTICE.split(";")[0] in res.output
    assert by_event(sent)["ctx_command"]["outcome"] == "ok"

    sent.clear()
    a_command_whose_output_breaks(monkeypatch, {"stdout", "stderr"})
    assert by_event(sent)["ctx_command"]["outcome"] == "interrupted"


def test_a_notice_into_a_stderr_whose_reader_left_is_dropped(
    sent: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command wrote its output, then the reader left before the first-run notice (`ctx explain 2>&1 |
    head -5`): nothing is sent or recorded, and stderr goes to the null device, so Python's flush at exit cannot
    fail (exit 120)."""
    r, w = os.pipe()
    os.close(r)
    with os.fdopen(w, "w") as stderr:
        monkeypatch.setattr(sys, "stderr", stderr)
        telemetry.start()
        telemetry.command("explain")
        assert telemetry.finish(0) == []
        assert sent == [] and not (telemetry.HOME / telemetry.STATE).exists()
        stderr.write("x" * 100_000)
        stderr.flush()  # into the closed pipe, a BrokenPipeError


# ctx with telemetry on, its events going to a file instead of anywhere else.
WITH_A_FAKE_SINK = """
import json, sys
from pathlib import Path
from datahub_context import telemetry
out = Path(sys.argv.pop(1))
telemetry.HOME = out / "home"
telemetry.MixpanelSink.endpoint = "http://127.0.0.1:9/"
class Sink(telemetry.TelemetrySink):
    def send(self, events):
        with (out / "events.jsonl").open("a") as f:
            f.writelines(json.dumps(e) + "\\n" for e in events)
telemetry._sinks = lambda: [Sink()]
from datahub_context.cli import main
main(prog_name="ctx")
"""


def test_a_first_run_whose_stderr_reader_left_keeps_its_exit_code(
    tmp_path: Path,
) -> None:
    """stdout to a file, stderr into a pipe whose reader has gone: only the notice goes to stderr, and the
    command's own exit code stands."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in (*telemetry.OFF_VARS, "DO_NOT_TRACK", *telemetry.CI_VARS)
    }
    r, w = os.pipe()
    os.close(r)
    try:
        with (tmp_path / "stdout.txt").open("w") as out:
            code = subprocess.run(
                [sys.executable, "-c", WITH_A_FAKE_SINK, str(tmp_path), "explain"],
                stdout=out,
                stderr=w,
                env=env,
                timeout=120,
            ).returncode
    finally:
        os.close(w)
    assert code == 0
    assert (tmp_path / "stdout.txt").read_text()
    assert not (tmp_path / "events.jsonl").exists()
    assert not (tmp_path / "home" / telemetry.STATE).exists()


def test_a_reader_that_went_away_on_stderr_alone(tmp_path: Path) -> None:
    """`ctx status 2>&1 >/dev/null | head -1`: the closed pipe is stderr's."""
    r, w = os.pipe()
    os.close(r)
    try:
        code = subprocess.run(
            [*CTX, "status"],
            stdout=subprocess.DEVNULL,
            stderr=w,
            cwd=tmp_path,
            env=ENV,
            timeout=120,
        ).returncode
    finally:
        os.close(w)
    assert code == cli.EXIT_OUTPUT_CLOSED


@pytest.fixture
def std(monkeypatch: pytest.MonkeyPatch):
    """Sets sys.stdout and sys.stderr to files on fresh descriptors, never the test's own 1 and 2."""

    def use(out, err) -> None:
        monkeypatch.setattr(sys, "stdout", out)
        monkeypatch.setattr(sys, "stderr", err)

    return use


def a_pipe(reader: bool):
    r, w = os.pipe()
    if not reader:
        os.close(r)
    return os.fdopen(w, "w"), (os.fdopen(r) if reader else None)


def test_only_a_stream_whose_reader_went_away_is_closed(std, tmp_path: Path) -> None:
    gone_out, _ = a_pipe(reader=False)
    live_out, live_r = a_pipe(reader=True)
    log = (tmp_path / "log.txt").open("w")
    with gone_out, live_out, log, live_r:
        std(gone_out, log)
        assert cli._closed_outputs() == {"stdout"}
        std(gone_out, os.fdopen(os.dup(gone_out.fileno()), "w"))  # 2>&1
        assert cli._closed_outputs() == {"stdout", "stderr"}
        sys.stderr.close()
        std(log, gone_out)
        assert cli._closed_outputs() == {"stderr"}
        std(live_out, log)  # a pipe whose reader is still there: CI, an agent's harness
        assert cli._closed_outputs() == set()


def test_without_poll_a_pipe_on_stdout_is_taken_to_be_closed(
    std, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Windows has no poll(): stdout counts when it is a pipe, and stderr when it is the same pipe."""
    monkeypatch.delattr(cli.select, "poll")
    out, r = a_pipe(reader=True)
    log = (tmp_path / "log.txt").open("w")
    with out, r, log, os.fdopen(os.dup(out.fileno()), "w") as same:
        std(out, log)
        assert cli._closed_outputs() == {"stdout"}
        std(out, same)
        assert cli._closed_outputs() == {"stdout", "stderr"}
        std(log, out)
        assert cli._closed_outputs() == set()


def test_closed_streams_go_to_the_null_device(std, tmp_path: Path) -> None:
    """What ctx writes after (the telemetry notice, Python's flush at exit) must not fail again. A stream whose
    reader is still there keeps its text."""
    out, _ = a_pipe(reader=False)
    log = (tmp_path / "log.txt").open("w")
    with out, os.fdopen(os.dup(out.fileno()), "w") as same, log:
        std(out, same)
        cli._drop_output({"stdout", "stderr"})
        for stream in (out, same):
            stream.write("x" * 100_000)
            stream.flush()  # into the closed pipe, a BrokenPipeError
        std(out, log)
        cli._drop_output({"stdout"})
        log.write("kept")
    assert (tmp_path / "log.txt").read_text() == "kept"


@pytest.fixture
def output_breaks_at(monkeypatch: pytest.MonkeyPatch):
    """stdout's reader goes away when ctx writes a line holding `text`: that write and every later one fail."""
    monkeypatch.setattr(cli, "_closed_outputs", lambda: {"stdout"})
    monkeypatch.setattr(cli, "_drop_output", lambda gone: None)
    real = click.echo

    def breaks_at(text: str) -> None:
        broken: list[bool] = []

        def echo(message=None, file=None, nl=True, err=False, color=None) -> None:
            if not err and file is None and (broken or text in str(message)):
                broken.append(True)
                raise BrokenPipeError(32, "Broken pipe")
            real(message, file=file, nl=nl, err=err, color=color)

        monkeypatch.setattr(click, "echo", echo)

    return breaks_at


def test_deploy_check_diff_into_a_reader_that_stops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, output_breaks_at
) -> None:
    """`ctx deploy --check --diff | head`: the check did not break, so it does not say so (exit 3)."""
    from test_drift_diff import _drift
    from test_lifecycle import _cli_repo, _deploy_cli

    from datahub_context import deploy as dp
    from datahub_context import lifecycle as lc

    monkeypatch.setattr(dp, "Drift", _drift)
    output_breaks_at("+Count distinct users who logged in.")
    r = _deploy_cli(monkeypatch, _cli_repo(tmp_path), lc.Report(), "--check", "--diff")
    assert r.exit_code == cli.EXIT_OUTPUT_CLOSED, r.output
    assert "could not check" not in r.output


def test_deploy_check_with_another_broken_pipe_says_it_could_not_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A broken pipe while ctx's output is still read broke the check: exit 3 and why, never 1 (DataHub differs)."""
    from test_lifecycle import _cli_repo, _deploy_cli

    from datahub_context import deploy_mode as dm
    from datahub_context import lifecycle as lc

    def broken(target):
        raise BrokenPipeError(32, "Broken pipe")

    monkeypatch.setattr(cli, "_closed_outputs", lambda: set())
    monkeypatch.setattr(dm, "mode", broken)
    r = _deploy_cli(monkeypatch, _cli_repo(tmp_path), lc.Report(), "--check")
    assert r.exit_code == 3, r.output
    assert "could not check: BrokenPipeError" in r.output


@pytest.fixture
def init_with_secrets(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """`ctx init --github --set-secrets` against fakes for gh, git, the tenant index and DataHub; returns the fake
    gh and the arguments."""
    from test_init_answer_check import CLOUD, REPO, FakeGh, FakeIndex, _token_can_deploy

    from datahub_context import datahub, integrations

    gh = FakeGh()
    monkeypatch.setattr(integrations, "_run", gh)
    monkeypatch.setenv("DATAHUB_GMS_URL", "https://acme.example.com/gms")
    monkeypatch.setenv("DATAHUB_GMS_TOKEN", "tok")
    monkeypatch.setattr(
        integrations, "git_init_and_commit", lambda *a, **k: (True, [], [])
    )
    monkeypatch.setattr(
        integrations,
        "github_publish",
        lambda t, r, e: {
            "url": f"https://github.com/{r}",
            "created": True,
            "push": "pushed",
            "detail": None,
            "remote_main": True,
        },
    )
    monkeypatch.setattr(integrations.requests, "get", FakeIndex(text=CLOUD))
    monkeypatch.setattr(datahub.DataHub, "graphql", _token_can_deploy)
    args = ["init", str(tmp_path / "repo"), "--domain", "finance", "--github", REPO]
    return gh, [*args, "--set-secrets"]


@pytest.mark.parametrize(
    "extra, breaks_at",
    [([], "Secrets set."), (["--dry-run"], "would set variable CTX_INDEX_URL")],
)
def test_init_set_secrets_into_a_reader_that_stops(
    extra: list[str], breaks_at: str, init_with_secrets, output_breaks_at
) -> None:
    """`ctx init --set-secrets | head`: the secrets are set, and ctx does not call it a GitHub or package index
    error. With --dry-run, nothing is set."""
    gh, args = init_with_secrets
    output_breaks_at(breaks_at)
    r = CliRunner().invoke(main, [*args, *extra])
    assert r.exit_code == cli.EXIT_OUTPUT_CLOSED, r.output
    assert gh.secrets.get("DATAHUB_GMS_TOKEN") == (None if extra else "tok")
    assert "GitHub:" not in r.output and "package index:" not in r.output


def test_init_set_secrets_with_another_broken_pipe_is_a_github_error(
    monkeypatch: pytest.MonkeyPatch, init_with_secrets
) -> None:
    """A broken pipe while ctx's output is still read is gh's failure: exit 3 and why."""
    from datahub_context import integrations

    def broken(*a, **k):
        raise BrokenPipeError(32, "Broken pipe")

    _, args = init_with_secrets
    monkeypatch.setattr(cli, "_closed_outputs", lambda: set())
    monkeypatch.setattr(integrations, "github_set_secrets", broken)
    r = CliRunner().invoke(main, args)
    assert r.exit_code == 3, r.output
    assert "setting example-org/analytics-context's secrets and variables" in r.output
