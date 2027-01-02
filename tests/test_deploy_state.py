# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""A page removed from the repo is removed from DataHub, whatever happened to the deploys in between (SPEC §7.7).

Each test runs `ctx deploy`, its real recipe and pipeline included, again and again against a `Server` that behaves
as DataHub does where it matters: an aspect can be read back at once, except a timeseries one (the checkpoint that
lists what a deploy published), which shows only once it is indexed."""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from datahub_context import deploy as dp
from datahub_context.cli import main

pytest.importorskip("datahub.ingestion.run.pipeline")

from datahub.metadata.schema_classes import (  # noqa: E402
    DatahubIngestionCheckpointClass,
    DataJobInfoClass,
    StatusClass,
)

MINUTE = 60.0
DAY = 24 * 60 * MINUTE
JOB = "urn:li:dataJob:"


class Clock:
    """Time as ctx and the server see it: it runs, and a wait is over at once. `wrong`: how far off ctx's own is."""

    def __init__(self) -> None:
        self.ahead = 0.0
        self.slept = 0.0
        self.wrong = 0.0

    def time(self) -> float:
        return self.monotonic() + self.wrong

    def monotonic(self) -> float:
        return time.time() + self.ahead

    def sleep(self, seconds: float) -> None:
        self.ahead += seconds
        self.slept += seconds


def aspect_value(mcp) -> str:
    value = json.loads(mcp.aspect.value)
    return json.dumps(value["patch"] if isinstance(value, dict) else value)


class Server:
    """What DataHub holds. `lag`: seconds until a checkpoint shows; `refuses`: says which writes are refused."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.lag = 20.0
        self.aspects: dict[tuple[str, str], object] = {}
        self.checkpoints: list[tuple[float, str, DatahubIngestionCheckpointClass]] = []
        self.refuses = lambda urn, aspect: False
        self.why = "refused"
        self.reading = lambda urn, aspect_type: None  # called once an aspect is read
        self.noting = lambda urn: None  # called before a note is written

    def write(self, urn: str, aspect) -> None:
        if self.refuses(urn, aspect):
            raise RuntimeError(self.why)
        if isinstance(aspect, DatahubIngestionCheckpointClass):
            # DataHub's key for one: another with the same replaces it.
            key = (urn, aspect.timestampMillis, aspect.messageId)
            self.checkpoints = [
                c
                for c in self.checkpoints
                if (c[1], c[2].timestampMillis, c[2].messageId) != key
            ]
            self.checkpoints.append((self.clock.monotonic() + self.lag, urn, aspect))
        else:
            self.aspects[urn, type(aspect).__name__] = aspect

    # What ctx's pipeline uses of DataHub's client.
    def get_config(self) -> dict:
        return {"statefulIngestionCapable": True}

    def emit_mcp(self, mcp, emit_mode=None, **_) -> None:
        urn, aspect = mcp.entityUrn, mcp.aspect
        known = (urn, "DataJobInfoClass")
        if mcp.changeType == "PATCH" or isinstance(aspect, DataJobInfoClass):
            assert str(emit_mode).endswith("SYNC_PRIMARY"), "the next deploy reads it"
            self.noting(urn)
        if mcp.changeType == "PATCH":  # the only aspect ctx patches here
            if known not in self.aspects:
                raise RuntimeError("field is required but not found")
            aspect = copy.deepcopy(self.aspects[known])
            for op in json.loads(aspect_value(mcp)):
                _, field, key = op["path"].split("/")
                assert field == "customProperties"
                key = key.replace("~1", "/").replace("~0", "~")
                if op["op"] == "add":
                    aspect.customProperties[key] = op["value"]
                else:
                    aspect.customProperties.pop(key, None)
        elif mcp.changeType == "CREATE" and known in self.aspects:
            raise RuntimeError("it exists")
        self.write(urn, aspect)

    def get_aspect(self, entity_urn: str, aspect_type: type, **_):
        found = self.aspects.get((entity_urn, aspect_type.__name__))
        self.reading(entity_urn, aspect_type)
        return found

    def get_timeseries_values(
        self, entity_urn: str, aspect_type: type, filter: dict, limit: int = 10
    ) -> list:
        """The newest first, and no more than `limit`. A field matches any of the values asked for."""
        criteria = filter["or"][0]["and"]
        assert all(c["condition"] == "EQUAL" for c in criteria)
        shown = [
            c
            for at, urn, c in self.checkpoints
            if at <= self.clock.monotonic()
            and urn == entity_urn
            and all(getattr(c, by["field"]) in by["values"] for by in criteria)
        ]
        return sorted(shown, key=lambda c: -c.timestampMillis)[:limit]

    def get_latest_timeseries_value(
        self, entity_urn: str, aspect_type: type, filter_criteria_map: dict
    ):
        criteria = [
            {"field": k, "values": [v], "condition": "EQUAL"}
            for k, v in filter_criteria_map.items()
        ]
        return next(
            iter(
                self.get_timeseries_values(
                    entity_urn, aspect_type, {"or": [{"and": criteria}]}, limit=1
                )
            ),
            None,
        )

    def sink_write(self, envelope, callback) -> None:
        record = envelope.record
        try:
            self.write(record.entityUrn, record.aspect)
        except RuntimeError as e:
            callback.on_failure(envelope, e, {})
        else:
            callback.on_success(envelope, {})

    def pages(self) -> dict[str, str]:
        """Each page a reader finds, with its URN."""
        out = {}
        for (urn, aspect), info in self.aspects.items():
            status = self.aspects.get((urn, "StatusClass"))
            if aspect == "DocumentInfoClass" and not (status and status.removed):
                out[info.customProperties.get("github_file_path", urn)] = urn
        return out


class Deploys:
    def __init__(self, root: Path, server: Server) -> None:
        self.root = root
        self.server = server
        self.clock = server.clock
        for name in ("keep-a", "keep-b", "keep-c"):
            self.write(name)

    def path(self, name: str) -> str:
        return f"shared/guides/{name}.md"

    def write(self, name: str) -> None:
        f = self.root / self.path(name)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(
            f"---\nid: guide:{name}\ntype: Guide\ntitle: {name}\n---\n\nSay {name}.\n"
        )

    def remove(self, name: str) -> None:
        (self.root / self.path(name)).unlink()

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")

    def deploy(self, *args: str):
        self.commit()
        return self.again(*args)

    def again(self, *args: str):
        """Deploys the commit that is there."""
        return CliRunner().invoke(main, ["deploy", "--repo", str(self.root), *args])

    def has(self, name: str) -> bool:
        return self.path(name) in self.server.pages()

    def notes(self) -> dict[str, str]:
        """What ctx left on its dataJob."""
        return next(
            a.customProperties
            for a in self.server.aspects.values()
            if isinstance(a, DataJobInfoClass)
        )

    def refuse_removals(self, on: bool = True) -> None:
        self.server.refuses = lambda urn, aspect: (
            on
            and isinstance(aspect, StatusClass)
            and aspect.removed
            and not urn.startswith(JOB)
        )


@pytest.fixture
def deploys(monkeypatch, tmp_path) -> Deploys:
    import datahub.ingestion.graph.client as client
    import datahub.ingestion.run.pipeline as pipeline
    from datahub.ingestion.source.state import checkpoint as recording
    from datahub.ingestion.source.state_provider import (
        datahub_ingestion_checkpointing_provider as provider,
    )

    from datahub_context import integrations

    clock = Clock()
    server = Server(clock)
    try:
        from datahub_context import deploy_state
    except ImportError:
        pass  # a ctx from before it: these tests say what it got wrong
    else:
        monkeypatch.setattr(deploy_state, "time", clock)

    class Skewed(dt.datetime):
        """DataHub's own code dates what it records by the machine's clock too."""

        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.time(), tz)

    monkeypatch.setattr(recording, "datetime", Skewed)
    monkeypatch.setattr(
        provider.DatahubIngestionCheckpointingProvider,
        "create",
        classmethod(lambda cls, config_dict, ctx: cls(server)),
    )
    monkeypatch.setattr(
        integrations, "datahub_credentials", lambda *_: ("http://x", "t")
    )
    monkeypatch.setattr(
        client, "DataHubGraph", lambda *_a, **_k: SimpleNamespace(name="graph")
    )
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    real = pipeline.Pipeline.create

    def create(rec, *a, **k):
        out = {"type": "file", "config": {"filename": str(tmp_path / "out.json")}}
        made = real(
            {k: v for k, v in rec.items() if k != "datahub_api"} | {"sink": out},
            *a,
            **k,
        )
        made.sink.write_record_async = server.sink_write
        return made

    monkeypatch.setattr(pipeline.Pipeline, "create", create)
    root = tmp_path / "repo"
    (root / ".ctx").mkdir(parents=True)
    (root / "ctx.yaml").write_text(
        "project: t\npublish:\n  targets:\n  - datahub: {okf: true}\n"
    )
    (root / ".ctx/datahub.yaml").write_text(
        "version: 1\npublish:\n  repo: example-org/analytics\npages: {}\n"
    )
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    return Deploys(root, server)


def _ok(result):
    assert result.exit_code == 0, result.output
    return result


def _json(result) -> dict:
    return json.loads(result.stdout)


# ---------------------------------------------------------------- a deploy right after another


def test_a_page_removed_right_after_the_deploy_that_published_it_is_removed(deploys):
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")
    _ok(deploys.deploy())
    assert deploys.has("brief")
    deploys.remove("brief")
    out = _ok(deploys.deploy())
    assert not deploys.has("brief")
    assert deploys.has("keep-a")
    assert "waiting for DataHub to show what the last deploy published" in out.stderr


def test_a_deploy_does_not_wait_when_datahub_already_shows_the_last_one(deploys):
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    slept = deploys.clock.slept
    out = _ok(deploys.deploy())
    assert deploys.clock.slept == slept
    assert "waiting" not in out.stderr


def test_a_deploy_datahub_shows_too_late_is_compared_with_by_the_next_one(deploys):
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")
    deploys.server.lag = 5 * MINUTE  # longer than a deploy waits
    _ok(deploys.deploy())
    deploys.remove("brief")
    out = _ok(deploys.deploy("--json"))
    assert deploys.has("brief"), "nothing says yet that ctx published it"
    (missed,) = _json(out)["deploys_not_compared"]
    assert missed["why"] == "not_shown"
    assert "a page removed since may still be there" in _json(out)["warning"]
    deploys.clock.sleep(5 * MINUTE)
    out = _ok(deploys.deploy("--json"))
    assert not deploys.has("brief")
    assert _json(out)["deploys_not_compared"] is None


def test_a_deploy_datahub_never_shows_is_waited_for_once_and_named_every_time(deploys):
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")
    deploys.server.lag = 1000 * DAY
    _ok(deploys.deploy())
    deploys.server.lag = 20.0
    deploys.remove("brief")
    slept = deploys.clock.slept
    first = _ok(deploys.deploy())
    assert "the next ctx deploy looks again" in first.stderr
    assert 100 < deploys.clock.slept - slept < 130
    deploys.clock.sleep(30 * DAY)
    slept = deploys.clock.slept
    assert "the next ctx deploy looks again" in _ok(deploys.deploy()).stderr
    assert deploys.clock.slept == slept, "looked for, not waited for again"


@pytest.mark.parametrize("wrong", [-8 * DAY, 8 * DAY])
def test_a_page_published_by_a_deploy_whose_clock_was_wrong_is_removed(deploys, wrong):
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")
    deploys.clock.wrong = wrong
    _ok(deploys.deploy())
    deploys.clock.wrong = 0.0
    deploys.remove("brief")
    out = _ok(deploys.deploy())
    assert not deploys.has("brief")
    assert "waiting for DataHub" in out.stderr


@pytest.mark.parametrize("step", ["close", "process_commits"])
def test_a_page_published_by_a_deploy_that_ran_during_another_is_removed(
    deploys, monkeypatch, step
):
    """Two deploys at once (one by hand, one in CI), the second over before the first lists what it published
    (`close`) or before it saves that (`process_commits`): each compares with what came before both."""
    import datahub.ingestion.run.pipeline as pipeline

    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    create = pipeline.Pipeline.create

    def create_and_overlap(*a, **k):
        slow = create(*a, **k)
        part = slow.source if step == "close" else slow
        finish = getattr(part, step)

        def overlap() -> None:
            monkeypatch.setattr(pipeline.Pipeline, "create", create)
            deploys.write("brief")
            _ok(deploys.deploy())
            deploys.remove("brief")
            finish()

        setattr(part, step, overlap)
        return slow

    monkeypatch.setattr(pipeline.Pipeline, "create", create_and_overlap)
    _ok(deploys.deploy())
    assert deploys.has("brief")
    deploys.clock.sleep(5 * MINUTE)
    _ok(deploys.deploy())
    assert not deploys.has("brief")


def test_a_page_is_removed_though_the_clock_of_the_deploy_that_published_it_was_behind(
    deploys,
):
    """DataHub's newest checkpoint is the one with the latest time, as the machine that ran the deploy gives it."""
    _ok(deploys.deploy())
    _, _, first = deploys.server.checkpoints[0]
    first.timestampMillis += int(DAY * 1000)  # by a clock a day ahead
    deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.remove("brief")
    _ok(deploys.deploy())
    assert not deploys.has("brief")


def _stopped(out, deploys) -> None:
    """Each deploy after one that stopped says so, and how to find what it could not know of."""
    (missed,) = _json(out)["deploys_not_compared"]
    assert missed["why"] == "not_recorded" and missed["started"]
    assert missed["message"] in _json(out)["warning"]
    assert f"! {missed['message']}" in out.stderr
    assert _to_search_for(out, deploys) == [deploys.path("brief")]
    slept = deploys.clock.slept
    (again,) = _json(_ok(deploys.deploy("--json")))["deploys_not_compared"]
    (first,) = _json(out)["deploys_not_compared"]
    assert again["run"] == first["run"], "until someone has looked, nobody knows"
    assert deploys.clock.slept - slept < 60, "never waited for"


def _to_search_for(out, deploys) -> list[str]:
    """What the command in the message lists, run as it is given."""
    (missed,) = _json(out)["deploys_not_compared"]
    command = re.search(r"`git (.*?)`", missed["message"])
    found = subprocess.run(
        ["git", "-C", str(deploys.root), *command.group(1).split()],
        check=True,
        capture_output=True,
        text=True,
    )
    return found.stdout.split()


def _cancelled(self) -> None:
    raise KeyboardInterrupt


def _stops(deploys, monkeypatch) -> None:
    """A deploy that publishes its pages and is cancelled before it records them."""
    import datahub.ingestion.run.pipeline as pipeline

    with monkeypatch.context() as m:
        m.setattr(pipeline.Pipeline, "process_commits", _cancelled)
        assert deploys.deploy().exit_code != 0


def test_a_page_removed_and_restored_since_is_not_one_to_delete(deploys, monkeypatch):
    """The history since the deploy that stopped removes it; the repo has it."""
    deploys.write("brief")
    deploys.write("gone")
    _stops(deploys, monkeypatch)
    deploys.remove("brief")
    deploys.remove("gone")
    deploys.commit()
    deploys.write("brief")
    out = _ok(deploys.deploy("--json"))
    assert deploys.has("brief")
    assert _to_search_for(out, deploys) == [deploys.path("gone")]


def test_a_deploy_that_could_not_read_the_note_still_leaves_its_own(
    deploys, monkeypatch
):
    """It writes its pages all the same: should it stop, the next one has to know of it."""
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")

    def down(urn, aspect_type) -> None:
        if aspect_type is DataJobInfoClass:
            raise RuntimeError("DataHub is restarting")

    deploys.server.reading = down
    _stops(deploys, monkeypatch)
    deploys.server.reading = lambda urn, aspect_type: None
    assert deploys.has("brief")
    deploys.remove("brief")
    _stopped(_ok(deploys.deploy("--json")), deploys)


def test_a_deploy_that_could_not_read_the_note_at_all_is_named_by_the_next(deploys):
    """It fails, removes nothing and records nothing. The next one removes what it would have, and names it."""
    deploys.write("old")
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.remove("old")
    deploys.write("brief")

    def down(urn, aspect_type) -> None:
        if aspect_type is DataJobInfoClass:
            raise RuntimeError("DataHub is restarting")

    deploys.server.reading = down
    assert deploys.deploy().exit_code != 0
    deploys.server.reading = lambda urn, aspect_type: None
    assert deploys.has("old") and deploys.has("brief")
    deploys.remove("brief")
    _stopped(_ok(deploys.deploy("--json")), deploys)
    assert not deploys.has("old") and deploys.has("keep-a")


def test_a_deploy_that_stopped_is_not_named_while_its_commit_is_the_one_deployed(
    deploys, monkeypatch
):
    """As re-running a cancelled job does: every page it had is in the repo. The next commit may remove one."""
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")
    _stops(deploys, monkeypatch)
    assert _json(_ok(deploys.again("--json")))["deploys_not_compared"] is None
    deploys.clock.sleep(5 * MINUTE)
    deploys.remove("brief")
    _stopped(_ok(deploys.deploy("--json")), deploys)
    assert not deploys.has("brief"), "the one that was run again recorded it"


def test_a_warning_cannot_end_its_annotation(deploys, monkeypatch):
    """What DataHub answers is in it: a line of its own in the log is a command to GitHub Actions."""
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.server.refuses = lambda urn, aspect: isinstance(aspect, DataJobInfoClass)
    deploys.server.why = "90% full\n::error::not ours"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    out = _ok(deploys.deploy())
    told = [x for x in out.stderr.splitlines() if x.startswith("::warning title=ctx")]
    assert told and all("90%25 full ::error::not ours" in x for x in told)
    assert not [x for x in out.stderr.splitlines() if x.startswith("::error")]


def test_a_page_that_moved_is_not_one_to_delete(deploys, monkeypatch):
    """The command lists its old file, which DataHub may still show for it. It keeps its document, and that is what the
    message says to go by."""
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")
    _stops(deploys, monkeypatch)
    urn = deploys.server.pages()[deploys.path("brief")]
    deploys.git("mv", deploys.path("brief"), deploys.path("moved"))
    (deploys.root / ".ctx/datahub.yaml").write_text(
        "version: 1\npublish:\n  repo: example-org/analytics\npages:\n"
        f"  {deploys.path('moved')}:\n    urn: {urn}\n    identity: backlink\n"
    )
    out = _ok(deploys.deploy("--json"))
    (missed,) = _json(out)["deploys_not_compared"]
    assert _to_search_for(out, deploys) == [deploys.path("brief")]
    command = re.search(r"unless `ctx (deploy .*?)` has its URN", missed["message"])
    dry = CliRunner().invoke(
        main, [*command.group(1).split(), "--repo", str(deploys.root)]
    )
    assert {d["path"]: d["urn"] for d in _json(_ok(dry))["documents"]}[
        deploys.path("moved")
    ] == urn


def test_a_datahub_that_answers_slowly_is_not_asked_for_each_file_it_kept(monkeypatch):
    """Only the names are missing then: every page is listed."""
    from datahub_context import cli

    clock, asked = Clock(), []
    monkeypatch.setattr(cli, "time", clock)

    def slowly(urn, aspect_type):
        asked.append(urn)
        clock.ahead += 10

    urns = [PAGE.format(i) for i in range(50)]
    kept = SimpleNamespace(retry=urns, graph=SimpleNamespace(get_aspect=slowly))
    assert [x["urn"] for x in cli._not_removed(kept)] == urns
    assert len(asked) == 3


def test_an_earlier_ctx_that_recorded_at_the_same_time_is_compared_with(deploys):
    """It leaves no note: only that DataHub returns its record as the newest shows that it ran."""
    server = deploys.server
    server.lag = 0.0
    noted = _state(server, "noted")
    _read(noted)
    _publishes(noted, PAGE.format("noted"))
    ((at, urn, record),) = server.checkpoints
    theirs = _listing(record, [PAGE.format("theirs")])
    theirs.runId = "theirs"
    server.checkpoints.insert(0, (at, urn, theirs))
    assert _read(_state(server, "next")) == {
        PAGE.format("noted"),
        PAGE.format("theirs"),
    }


@pytest.mark.parametrize("answers", ["slowly", "not at all"])
def test_a_datahub_that_answers_late_is_not_asked_of_each_refused_removal(
    deploys, answers
):
    """Ten seconds for each of 50 would be eight minutes, before it records what it published."""
    server = deploys.server
    server.lag = 0.0
    pages = [PAGE.format(i) for i in range(50)]
    first = _state(server, "first")
    _read(first)
    _publishes(first, *pages)
    state = _state(server, "second")
    _read(state)
    state.refused = set(pages)
    asked = []

    def late(urn, aspect_type) -> None:
        asked.append(urn)
        deploys.clock.ahead += 10
        if answers == "not at all":
            raise RuntimeError("timed out")

    server.reading = late
    _publishes(state)
    assert len(asked) == (1 if answers == "not at all" else 3)
    assert state.retry == sorted(pages), "one it did not ask about is tried again"
    server.reading = lambda urn, aspect_type: None
    assert _read(_state(server, "third")) == set(pages)


def test_github_actions_shows_what_a_deploy_could_not_tell(
    deploys, monkeypatch, tmp_path
):
    """The run passes, so without an annotation nobody reads its log."""
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")
    _stops(deploys, monkeypatch)
    deploys.remove("brief")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    out = _ok(deploys.deploy())
    told = "ctx cannot tell what the deploy of"
    assert f"::warning title=ctx deploy::{told}" in out.stderr
    assert told in summary.read_text()
    deploys.clock.sleep(5 * MINUTE)
    deploys.remove("keep-b")
    deploys.refuse_removals()
    out = deploys.deploy()
    assert out.exit_code != 0
    (line,) = [
        x
        for x in out.stderr.splitlines()
        if x.startswith("::warning") and "refused the removal" in x
    ]
    assert deploys.path("keep-b") in line


def test_a_page_only_a_newer_deploy_had_is_one_to_delete(deploys, monkeypatch):
    """An older commit deployed after it: no commit since has removed the page."""
    deploys.commit()
    older = deploys.git("rev-parse", "HEAD")
    deploys.write("brief")
    _stops(deploys, monkeypatch)
    deploys.git("checkout", "-q", "--detach", older)
    out = _ok(deploys.deploy("--json"))
    assert deploys.has("brief"), "ctx cannot know of it"
    assert _to_search_for(out, deploys) == [deploys.path("brief")]


@pytest.mark.parametrize("first", [True, False])
def test_a_deploy_that_stopped_halfway_is_said_to_have(deploys, monkeypatch, first):
    """A page it published may be gone from the repo by the next deploy, which cannot know of it."""
    import datahub.ingestion.run.pipeline as pipeline

    if not first:
        _ok(deploys.deploy())
        deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")

    with monkeypatch.context() as m:
        m.setattr(pipeline.Pipeline, "process_commits", _cancelled)
        assert deploys.deploy().exit_code != 0
    assert deploys.has("brief")
    deploys.remove("brief")
    _stopped(_ok(deploys.deploy("--json")), deploys)


def test_a_deploy_whose_checkpoint_was_refused_is_said_to_have_recorded_none(deploys):
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")
    deploys.server.refuses = lambda urn, aspect: isinstance(
        aspect, DatahubIngestionCheckpointClass
    )
    assert deploys.deploy().exit_code != 0
    deploys.server.refuses = lambda urn, aspect: False
    deploys.remove("brief")
    _stopped(_ok(deploys.deploy("--json")), deploys)


def test_a_deploy_that_stopped_still_leaves_the_ones_before_it_to_compare_with(
    deploys, monkeypatch
):
    import datahub.ingestion.run.pipeline as pipeline

    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")
    _ok(deploys.deploy())

    with monkeypatch.context() as m:
        m.setattr(pipeline.Pipeline, "process_commits", _cancelled)
        assert deploys.deploy().exit_code != 0
    deploys.remove("brief")
    _ok(deploys.deploy())
    assert not deploys.has("brief")


def test_what_a_deploy_found_missing_is_said_though_it_stops_as_well(
    deploys, monkeypatch
):
    """Said as it starts, before the note says that a deploy has looked."""
    import datahub.ingestion.run.pipeline as pipeline

    _ok(deploys.deploy())
    with monkeypatch.context() as m:
        m.setattr(pipeline.Pipeline, "process_commits", _cancelled)
        assert deploys.deploy().exit_code != 0
        out = deploys.deploy()
        assert out.exit_code != 0
    assert "! ctx cannot tell what the deploy of" in out.stderr


def test_a_refused_note_is_said_before_any_page_is_written(deploys):
    """A deploy that stops after this leaves nothing for the next one to know it by."""
    from datahub_context import deploy_state

    said = []
    deploys.server.refuses = lambda urn, aspect: isinstance(aspect, DataJobInfoClass)
    state = _state(deploys.server, "a")
    deploy_state.attach(
        SimpleNamespace(
            state_provider=SimpleNamespace(ingestion_checkpointing_state_provider=state)
        ),
        "abc",
        set(),
        said.append,
    )
    assert _read(state) == set()
    assert len(said) == 1
    assert "the next ctx deploy does not know that it ran" in said[0]


@pytest.mark.parametrize("which", ["first", "last", "both"])
def test_a_deploy_whose_note_was_refused_is_compared_with_all_the_same(deploys, which):
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")

    def refuses(urn, aspect) -> bool:
        if not isinstance(aspect, DataJobInfoClass):
            return False
        last = len(deploys.server.checkpoints) == 2
        return which == "both" or (which == "last") == last

    deploys.server.refuses = refuses
    out = _ok(deploys.deploy())
    started = "DataHub refused the note that this deploy started" in out.stderr
    recorded = "DataHub refused the note that this deploy has recorded" in out.stderr
    assert (started, recorded) == (which != "last", which != "first")
    deploys.server.refuses = lambda urn, aspect: False
    if (
        which == "last"
    ):  # the next one, at once: it knows of this one, and not whether it is over
        out = _ok(deploys.deploy("--json"))
        assert _json(out)["deploys_not_compared"][0]["why"] == "not_recorded"
    deploys.clock.sleep(5 * MINUTE)
    deploys.remove("brief")
    _ok(deploys.deploy())
    assert not deploys.has("brief")


def test_a_page_an_earlier_ctx_published_is_removed(deploys, monkeypatch):
    """An earlier ctx leaves no note: its newest checkpoint is the one to compare with."""
    with monkeypatch.context() as m:
        m.setattr(dp, "STATE_CLASS", "datahub")
        deploys.write("brief")
        _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.remove("brief")
    _ok(deploys.deploy())
    assert not deploys.has("brief")


def test_a_deploy_by_an_earlier_ctx_in_between_loses_nothing(deploys, monkeypatch):
    """It compares with a checkpoint from before the last deploy's, and leaves the note alone."""
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.write("brief")
    _ok(deploys.deploy())
    deploys.remove("brief")
    with monkeypatch.context() as m:
        m.setattr(dp, "STATE_CLASS", "datahub")
        _ok(deploys.deploy())
    assert deploys.has("brief")
    deploys.clock.sleep(5 * MINUTE)
    _ok(deploys.deploy())
    assert not deploys.has("brief")


def test_what_others_keep_on_the_same_data_job_stays(deploys):
    """ctx adds and removes its own properties, and reads past what it cannot use."""
    _ok(deploys.deploy())
    (job,) = [
        a for a in deploys.server.aspects.values() if isinstance(a, DataJobInfoClass)
    ]
    job.description = "theirs"
    job.customProperties |= {
        "team": "data",
        "ctx_deploy.odd.looked": "many",
        "ctx_deploy.x": "",
    }
    deploys.write("brief")
    deploys.clock.sleep(5 * MINUTE)
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.remove("brief")
    _ok(deploys.deploy())
    assert not deploys.has("brief")
    (job,) = [
        a for a in deploys.server.aspects.values() if isinstance(a, DataJobInfoClass)
    ]
    assert job.description == "theirs"
    assert deploys.notes()["team"] == "data"


def test_the_note_names_only_the_last_deploy_when_all_went_well(deploys):
    for _ in range(3):
        _ok(deploys.deploy())
        deploys.clock.sleep(5 * MINUTE)
    fields = sorted(k.rpartition(".")[2] for k in deploys.notes())
    assert fields == ["commit", "recorded", "started"]
    head = subprocess.run(
        ["git", "-C", str(deploys.root), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert head in deploys.notes().values()


def test_what_ctx_remembers_is_not_found_in_search(deploys):
    _ok(deploys.deploy())
    (status,) = [
        a
        for (urn, _), a in deploys.server.aspects.items()
        if urn.startswith(JOB) and isinstance(a, StatusClass)
    ]
    assert status.removed is True


def test_a_glossary_term_an_earlier_ctx_recorded_stays_when_two_deploys_are_compared_with(
    deploys,
):
    """Terms and tags are not ctx's to remove: also when the list is made of several deploys'."""
    from datahub_context import deploy_state

    term = "urn:li:glossaryTerm:finance.revenue"
    _ok(deploys.deploy())
    at, urn, first = deploys.server.checkpoints[0]
    listing = _listing(first, [*deploy_state._urns(first), term])
    deploys.server.checkpoints[0] = (at, urn, listing)
    deploys.server.lag = 5 * MINUTE
    deploys.write("brief")
    _ok(deploys.deploy())
    deploys.clock.sleep(10 * MINUTE)
    deploys.remove("brief")
    _ok(deploys.deploy())
    assert not deploys.has("brief")
    assert (term, "StatusClass") not in deploys.server.aspects


# ---------------------------------------------------------------- the provider by itself


def _state(server: Server, run: str):
    from datahub_context import deploy_state

    state = deploy_state.DeployState(server)
    state.run_id = run
    return state


def _listing(checkpoint, urns):
    from datahub_context import deploy_state

    try:
        return deploy_state._listing(checkpoint, urns, 2**24)
    except TypeError:  # before the limit was the caller's to say
        return deploy_state._listing(checkpoint, urns)


def _publishes(state, *urns: str) -> None:
    """The run ends having published these."""
    empty = DatahubIngestionCheckpointClass(
        timestampMillis=int(state.graph.clock.time() * 1000),
        pipelineName="p",
        platformInstanceId="",
        config="",
        state=None,
        runId=state.run_id,
    )
    state.state_to_commit["job"] = _listing(empty, urns)
    state.commit()


def _read(state) -> set[str]:
    from datahub_context import deploy_state

    found = state.get_latest_checkpoint("p", "job")
    return set(deploy_state._urns(found)) if found else set()


PAGE = "urn:li:document:{}"


@pytest.mark.parametrize("step", ["start", "end"])
def test_a_deploy_noted_while_another_writes_its_own_note_stays_noted(deploys, step):
    """Each adds its own: a deploy that reads the note, then writes, does not put back what it read."""
    server = deploys.server
    _read(_state(server, "earlier"))
    a, b = _state(server, "a"), _state(server, "b")

    def meanwhile(urn) -> None:
        server.noting = lambda _: None
        _read(b)  # it starts, publishes, and stops: nothing but this note tells of it

    if step == "start":
        server.noting = meanwhile
        _read(a)
    else:
        _read(a)
        server.noting = meanwhile
    _publishes(a, PAGE.format("a"))
    deploys.clock.sleep(5 * MINUTE)
    c = _state(server, "c")
    assert _read(c) == {PAGE.format("a")}
    assert "b" in [m.run.id for m in c.missed]


def test_two_deploys_that_end_at_the_same_moment_are_both_compared_with(deploys):
    server = deploys.server
    a, b = _state(server, "a"), _state(server, "b")
    _read(a), _read(b)

    def meanwhile(urn) -> None:
        server.noting = lambda _: None
        _publishes(b, PAGE.format("b"))

    server.noting = meanwhile
    _publishes(a, PAGE.format("a"))
    c = _state(server, "c")
    assert _read(c) == {PAGE.format("a"), PAGE.format("b")}, "waited for, both"
    assert not c.missed


def test_a_deploy_named_while_it_ran_is_named_again_once_it_has_stopped(deploys):
    """Whoever looked when it was first named may have found nothing: it had not published its page yet."""
    server = deploys.server
    server.lag = 0.0
    _read(_state(server, "running"))
    other = _state(server, "other")
    _read(other)
    assert [m.run.id for m in other.missed] == ["running"]
    _publishes(other, PAGE.format("kept"))
    # It publishes a page here, and stops before it records it.
    after = _state(server, "after")
    _read(after)
    assert [(m.run.id, m.why) for m in after.missed] == [("running", "not_recorded")]


def test_two_deploys_that_record_at_the_same_time_are_both_compared_with(deploys):
    """Both after one whose clock was ahead, so that both take the time right after it."""
    server = deploys.server
    server.lag = 0.0
    deploys.clock.wrong = 8 * DAY
    ahead = _state(server, "ahead")
    _read(ahead)
    _publishes(ahead, PAGE.format("ahead"))
    deploys.clock.wrong = 0.0
    a, b = _state(server, "a"), _state(server, "b")
    _read(a), _read(b)
    _publishes(a, PAGE.format("a"))
    _publishes(b, PAGE.format("b"))
    times = [c.timestampMillis for _, _, c in server.checkpoints if c.runId in "ab"]
    assert len(times) == 2 and len(set(times)) == 1
    c = _state(server, "c")
    assert {PAGE.format("a"), PAGE.format("b")} <= _read(c)
    assert not c.missed


def test_a_deploy_looked_for_before_it_ended_is_waited_for_by_the_next(deploys):
    server = deploys.server
    a, b = _state(server, "a"), _state(server, "b")
    _read(a)
    _read(b)
    assert [m.why for m in b.missed] == ["not_recorded"], "it was still running"
    _publishes(a, PAGE.format("a"))
    # `b` stops. `a` is waited for as one that no deploy has looked for since it ended.
    c = _state(server, "c")
    assert _read(c) == {PAGE.format("a")}
    assert [m.run.id for m in c.missed] == ["b"]


def test_ctx_says_when_it_stops_looking_though_the_commit_is_the_same(deploys):
    """Nothing is missing yet, and no later deploy will name it."""
    whys = []
    for run in ("stopped", *(f"run{i}" for i in range(32))):
        state = _state(deploys.server, run)
        state.deploying = "a" * 40
        _read(state)
        _publishes(state, PAGE.format("kept"))
        if run == "stopped":  # before it recorded anything
            deploys.server.checkpoints.clear()
            deploys.notes().pop("ctx_deploy.stopped.recorded")
        deploys.clock.sleep(MINUTE)
        whys.append([m.why for m in state.missed])
    assert whys == [[]] * 31 + [["gave_up"], []]


def test_ctx_stops_looking_after_30_deploys_and_says_so_once(deploys):
    """Whatever the clocks of the machines that deploy say."""
    server = deploys.server
    lost = _state(server, "lost")
    lost.deploying = "abcdef0123456789"
    _read(lost)
    server.lag = 1000 * DAY
    _publishes(lost, PAGE.format("lost"))
    server.lag = 0.0
    whys = []
    for i in range(32):
        deploys.clock.wrong = (-1) ** i * 8 * DAY
        state = _state(server, f"run{i}")
        state.deploying = "9876543210abcdef"
        _read(state)
        whys.append([m.why for m in state.missed])
        if state.missed:
            last = state.missed[0].message
        _publishes(state, PAGE.format("kept"))
    assert whys == [["not_shown"]] * 30 + [["gave_up"], []]
    assert (
        "`git diff --no-renames --diff-filter=D --name-only abcdef0123 9876543210` "
        in last
    )
    assert not [k for k in deploys.notes() if "lost" in k]


def test_deploys_that_never_record_do_not_pile_up(deploys):
    """Each says what the ones before it left unknown, in a few lines, and the note stays small."""
    for i in range(70):
        state = _state(deploys.server, f"run{i}")
        _read(state)
        missed = len(state.missed)
        assert missed == min(i, 31)
        assert [f"{missed - 3} more earlier" in w for w in state.warned] == (
            [False] * min(missed, 3) + [True] * (missed > 3)
        ), "three by name, and how many more"
        deploys.clock.sleep(1)
    runs = {k.rpartition(".")[0] for k in deploys.notes()}
    assert len(runs) <= 32


def test_the_newest_record_is_the_last_deploys_whatever_the_clocks_say(deploys):
    """An earlier ctx, which may deploy the same repo, compares with the newest and no other."""
    server = deploys.server
    server.lag = 0.0
    deploys.clock.wrong = 8 * DAY
    ahead = _state(server, "ahead")
    _read(ahead)
    _publishes(ahead, PAGE.format("ahead"))
    deploys.clock.wrong = 0.0
    last = _state(server, "last")
    _read(last)
    _publishes(last, PAGE.format("last"))
    newest = server.get_latest_timeseries_value(
        last._job("p", "job"), DatahubIngestionCheckpointClass, {"pipelineName": "p"}
    )
    assert newest.runId == "last"


def test_what_ctx_remembers_is_hidden_from_search(deploys):
    """From the start: DataHub's own code hides it at the end of a deploy, and the first one may stop before that."""
    server = deploys.server
    first = _state(server, "first")
    _read(first)
    assert server.aspects[first._job("p", "job"), "DataJobInfoClass"]
    assert server.aspects[first._job("p", "job"), "StatusClass"].removed


def test_a_note_refused_twice_is_said_once(deploys):
    """A deploy that could not read the note asks for it again, and then notes its start again."""
    server = deploys.server
    server.refuses = lambda urn, aspect: isinstance(aspect, DataJobInfoClass)

    def down(urn, aspect_type) -> None:
        raise RuntimeError("DataHub is restarting")

    server.reading = down
    state, said = _state(server, "r1"), []
    state.say = said.append
    for _ in range(2):
        with pytest.raises(RuntimeError, match="restarting"):
            _read(state)
    assert len(said) == len(state.warned) == 1
    assert "that this deploy started" in said[0]


def test_the_state_knows_its_run(deploys):
    from datahub_context import deploy_state

    ctx = SimpleNamespace(graph=deploys.server, run_id="r1")
    assert deploy_state.DeployState.create({}, ctx).run_id == "r1"


def test_the_wait_is_about_two_minutes_however_slowly_datahub_answers(deploys):
    server = deploys.server
    for run in ("a", "b"):
        state = _state(server, run)
        server.lag = 0.0
        _read(state)
        server.lag = DAY
        _publishes(state, PAGE.format(run))
    query = server.get_timeseries_values

    def slow(*a, **k):
        deploys.clock.ahead += 70
        return query(*a, **k)

    server.get_timeseries_values = slow
    started = deploys.clock.monotonic()
    state = _state(server, "c")
    _read(state)
    # Two looks at 70 seconds each, and DataHub's own newest; no third and fourth once the time is up.
    assert deploys.clock.monotonic() - started < 120 + 2 * 70 + 5
    # The one that fewer deploys have looked for is said first: the newest.
    assert [m.run.id for m in state.missed] == ["b", "a"]


def test_deploys_that_never_record_do_not_pile_up_on_a_datahub_that_answers_slowly(
    deploys,
):
    """Each looks for all of them, however long an answer takes, so that each is looked for 30 times and no more."""
    server = deploys.server
    server.lag = 0.0
    done = _state(server, "done")
    _read(done)
    _publishes(done, PAGE.format("done"))
    query = server.get_timeseries_values

    def slow(*a, **k):
        deploys.clock.ahead += 50
        return query(*a, **k)

    server.get_timeseries_values = slow
    for i in range(70):
        started = deploys.clock.monotonic()
        state = _state(server, f"run{i}")
        assert _read(state) == {PAGE.format("done")}
        assert deploys.clock.monotonic() - started < 120
        assert len(state.missed) == min(i, 31)
    assert len({k.rpartition(".")[0] for k in deploys.notes()}) <= 33


def test_a_deploy_still_running_is_named_once_another_has_deployed_its_commit(deploys):
    """It writes its page after the one that deployed its commit has recorded it, and a third has removed it."""
    server = deploys.server
    server.lag = 0.0
    running, same, without = (_state(server, r) for r in ("running", "same", "without"))
    running.deploying = same.deploying = "a" * 40
    without.deploying = "b" * 40
    _read(running)
    _read(same)
    assert not same.missed, "it has every page that one has"
    _publishes(same, PAGE.format("p"))
    assert _read(without) == {PAGE.format("p")}
    _publishes(without)
    # Now `running` publishes the page again, and stops.
    after = _state(server, "after")
    after.deploying = "b" * 40
    _read(after)
    assert [m.run.id for m in after.missed] == ["running"]


def test_deploys_are_compared_with_though_together_they_are_more_than_datahub_stores(
    deploys, monkeypatch
):
    from datahub_context import deploy_state

    server = deploys.server
    server.lag = 0.0
    each = [{PAGE.format(f"{run}-{i}") for i in range(200)} for run in ("a", "b")]
    a, b = _state(server, "a"), _state(server, "b")
    _read(a), _read(b)
    _publishes(a, *each[0])
    _publishes(b, *each[1])
    size = max(len(c.state.payload) for _, _, c in server.checkpoints)
    monkeypatch.setattr(
        deploy_state,
        "StatefulIngestionConfig",
        lambda: SimpleNamespace(max_checkpoint_state_size=size + 100),
    )
    assert _read(_state(server, "c")) == each[0] | each[1]


# ---------------------------------------------------------------- a removal DataHub refused


def test_a_removal_datahub_refused_is_named_and_the_next_deploy_tries_again(deploys):
    deploys.write("brief")
    _ok(deploys.deploy())
    urn = deploys.server.pages()[deploys.path("brief")]
    deploys.clock.sleep(5 * MINUTE)
    deploys.remove("brief")
    deploys.refuse_removals()
    out = deploys.deploy()
    assert out.exit_code != 0
    assert "1 removed from the repo, but DataHub refused the removal" in out.stderr
    assert deploys.path("brief") in out.stderr
    deploys.clock.sleep(5 * MINUTE)
    out = deploys.deploy("--json")
    assert out.exit_code != 0
    assert _json(out)["not_removed"] == [{"urn": urn, "path": deploys.path("brief")}]
    assert "The next ctx deploy tries again" in _json(out)["warning"]
    assert deploys.has("brief")
    deploys.refuse_removals(False)
    deploys.clock.sleep(5 * MINUTE)
    out = _ok(deploys.deploy("--json"))
    assert not deploys.has("brief")
    assert _json(out)["not_removed"] is None


def test_a_removal_the_sink_gives_up_on_without_calling_back_is_tried_again(
    deploys, monkeypatch
):
    deploys.write("brief")
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.remove("brief")

    def raises(envelope, callback) -> None:
        record = envelope.record
        if isinstance(record.aspect, StatusClass) and record.aspect.removed:
            raise RuntimeError("connection lost")
        Server.sink_write(deploys.server, envelope, callback)

    with monkeypatch.context() as m:
        m.setattr(deploys.server, "sink_write", raises)
        assert deploys.deploy().exit_code != 0
    deploys.clock.sleep(5 * MINUTE)
    _ok(deploys.deploy())
    assert not deploys.has("brief")


def test_every_page_datahub_did_not_remove_is_listed_with_its_path(deploys):
    """More than the log lists; and a DataHub that stops answering is not asked for the rest."""
    names = [f"p{i:02}" for i in range(25)]
    for n in range(60):
        deploys.write(f"more-{n}")
    for n in names:
        deploys.write(n)
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    for n in names:
        deploys.remove(n)
    deploys.refuse_removals()
    gone = _json(deploys.deploy("--json"))["not_removed"]
    assert {g["path"] for g in gone} == {deploys.path(n) for n in names}
    deploys.clock.sleep(5 * MINUTE)
    out = deploys.deploy()
    assert "and 5 more (--json lists all)" in out.stderr
    asked = []

    def down(urn, aspect_type) -> None:
        if aspect_type.__name__ == "DocumentInfoClass":
            asked.append(urn)
            raise ConnectionError("down")

    deploys.server.reading = down
    deploys.clock.sleep(5 * MINUTE)
    gone = _json(deploys.deploy("--json"))["not_removed"]
    assert len(gone) == 25 and not any("path" in g for g in gone)
    assert len(asked) == 1


def test_a_page_back_in_the_repo_after_a_refused_removal_stays(deploys):
    deploys.write("brief")
    _ok(deploys.deploy())
    deploys.clock.sleep(5 * MINUTE)
    deploys.remove("brief")
    deploys.refuse_removals()
    assert deploys.deploy().exit_code != 0
    deploys.refuse_removals(False)
    deploys.write("brief")
    deploys.clock.sleep(5 * MINUTE)
    _ok(deploys.deploy())
    assert deploys.has("brief")


def test_a_page_deleted_in_datahub_after_a_refused_removal_is_not_tried_for_ever(
    deploys,
):
    """The way out when DataHub goes on refusing: delete the page there."""
    deploys.write("brief")
    _ok(deploys.deploy())
    urn = deploys.server.pages()[deploys.path("brief")]
    deploys.clock.sleep(5 * MINUTE)
    deploys.remove("brief")
    deploys.refuse_removals()
    assert deploys.deploy().exit_code != 0
    deploys.server.aspects[urn, "StatusClass"] = StatusClass(removed=True)
    deploys.clock.sleep(5 * MINUTE)
    assert _json(deploys.deploy("--json"))["not_removed"] is None
    deploys.clock.sleep(5 * MINUTE)
    _ok(deploys.deploy())


def test_a_dry_run_waits_for_nothing_and_leaves_no_note(deploys):
    _ok(deploys.deploy())
    before, slept = dict(deploys.server.aspects), deploys.clock.slept
    _ok(deploys.deploy("--dry-run"))
    assert deploys.clock.slept == slept
    assert len(deploys.server.checkpoints) == 1
    job = [k for k in before if k[0].startswith(JOB)]
    assert [deploys.server.aspects[k] for k in job] == [before[k] for k in job]
