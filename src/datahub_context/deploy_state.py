# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""What `ctx deploy` remembers from one deploy to the next (SPEC §7.7).

Each deploy ends by recording the URNs it published, in a checkpoint on its pipeline's dataJob. The next deploy
soft-deletes what the checkpoint has and the repo no longer does. DataHub's own checkpoint provider loses a removal
in these cases, and then no later deploy finds it either, as the newer checkpoint does not list the page:

- The checkpoint is a timeseries aspect, so it can be read only once DataHub has indexed it, seconds to a minute
  after it was written. A deploy started in that time compares with an older one.
- A deploy that stopped halfway, or ran during another, is not in the checkpoint the next one reads.
- A removal DataHub refused is not in the new checkpoint. Here it is put back, so the next deploy tries again.

For the first two, each deploy notes its run on the dataJob before it writes anything, and again once its checkpoint
is written. The next deploy compares with the checkpoint of every run noted, waits for one that was written and does
not show yet, and says so of one it cannot find. The notes are properties of the dataJob: they can be read at once,
an earlier ctx leaves them alone, and each is added and removed by itself, so deploys that overlap keep each other's.

Imports `acryl-datahub`: the recipe names the class, and only a deploy loads it.
"""

from __future__ import annotations

import datetime as dt
import sys
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from typing import Any

from datahub.emitter.mcp import MetadataChangeProposalWrapper
from datahub.emitter.rest_emitter import EmitMode
from datahub.ingestion.api.common import PipelineContext
from datahub.ingestion.api.ingestion_job_checkpointing_provider_base import JobId
from datahub.ingestion.source.state.checkpoint import Checkpoint
from datahub.ingestion.source.state.entity_removal_state import GenericCheckpointState
from datahub.ingestion.source.state.stateful_ingestion_base import (
    StatefulIngestionConfig,
)
from datahub.ingestion.source.state_provider.datahub_ingestion_checkpointing_provider import (
    DatahubIngestionCheckpointingProvider,
)
from datahub.metadata.schema_classes import (
    ChangeTypeClass,
    DatahubIngestionCheckpointClass,
    DataJobInfoClass,
    StatusClass,
)
from datahub.specific.datajob import DataJobPatchBuilder

NOTE = "ctx_deploy."
WAIT_SECONDS = 120.0
POLL_SECONDS = 2.0
# After this many deploys have looked for a run's checkpoint, it is taken for lost (an index that was reset). Counted,
# not timed: the clocks of the machines that deploy need not agree.
LOOKS = 30
# How many of the runs it could not compare with a deploy says one by one.
SAID = 3
# How long a deploy asks whether the pages it was refused to remove are removed already.
ASK_SECONDS = 30.0


@dataclass(frozen=True)
class Run:
    """A deploy whose checkpoint the next deploy has to compare with. Each field is a property by itself."""

    id: str
    started: str = ""  # by its own clock: shown, never reckoned with
    commit: str = ""
    recorded: str = ""  # when its checkpoint was written, if it is known to be
    looked: int = 0  # how many deploys have looked for that and not found it


@dataclass(frozen=True)
class Missed:
    """A run this deploy could not compare with, so a page it added and the repo has removed since may still be in
    DataHub."""

    run: Run
    why: str
    deploying: str = ""  # the commit this deploy publishes

    @property
    def message(self) -> str:
        run = self.run
        which = f"the deploy of {run.started or 'an unknown time'}" + (
            f" (commit {run.commit[:10]})" if run.commit else ""
        )
        if self.why == "not_shown":
            return (
                f"DataHub does not show yet what {which} published, so a page removed since may still be there; the "
                "next ctx deploy looks again"
            )
        said = (
            f"ctx cannot tell what {which} published: it stopped, DataHub refused its note, or it is still running "
            "(then look once it has ended)"
            if self.why == "not_recorded"
            else f"{LOOKS} deploys have looked for what {which} published, and DataHub does not show it, so ctx stops "
            "looking"
        )
        # The two commits compared, not the history between them: a file removed and then restored is in both, and
        # one that only a newer deploy had is missing from an older commit deployed after it.
        find = (
            f"`git diff --no-renames --diff-filter=D --name-only {run.commit[:10]} {self.deploying[:10]}` lists the "
            "files it had and this deploy does not. Search DataHub for each page among them, and delete it there "
            "unless `ctx deploy --dry-run --json` has its URN under `documents`: a page that only moved keeps its "
            "document, and DataHub may still show its old file"
            if run.commit and self.deploying
            else "Search DataHub for it, and delete it there"
        )
        return f"{said}. A page it added that the repo has removed since may still be in DataHub. {find}"


class DeployState(DatahubIngestionCheckpointingProvider):
    """DataHub's checkpoint provider, made to compare with every deploy since the last one it compared with, and to
    keep a removal that did not happen."""

    def __init__(self, graph: Any) -> None:
        super().__init__(graph)
        self.run_id = ""
        # Set by the deploy (`attach`): the commit it deploys, the URNs DataHub refused a write for (filled as the
        # run writes), and how to tell the user something, there and then.
        self.deploying = ""
        self.refused: Collection[str] = set()
        self.say: Callable[[str], None] = lambda message: None
        # What the deploy reports at its end: removals to try again, runs it could not compare with, and every
        # warning said along the way, those runs included.
        self.retry: list[str] = []
        self.missed: list[Missed] = []
        self.warned: list[str] = []
        self._compared: list[Run] = []
        self._recorded: set[str] = set()
        self._newest = 0

    @classmethod
    def create(cls, config_dict: dict[str, Any], ctx: PipelineContext) -> DeployState:
        state = super().create(config_dict, ctx)
        assert isinstance(state, cls)
        state.run_id = ctx.run_id
        return state

    def get_latest_checkpoint(
        self, pipeline_name: str, job_name: JobId
    ) -> DatahubIngestionCheckpointClass | None:
        """The checkpoint to compare with: every noted run's in one, with the newest when that is none of theirs (an
        earlier ctx's, which leaves no note). Called before the deploy writes anything."""
        urn = self._job(pipeline_name, job_name)
        runs = self._note_start(urn)
        shown = self._find(urn, runs)
        found = list(shown.values())
        latest = super().get_latest_checkpoint(pipeline_name, job_name)
        if (
            latest
            and latest.runId not in shown
            and latest.timestampMillis
            >= max((c.timestampMillis for c in found), default=0)
        ):
            found.append(latest)
        self._compared = [r for r in runs if r.id in shown]
        self._miss(urn, [r for r in runs if r.id not in shown])
        self._newest = max((c.timestampMillis for c in found), default=0)
        last = max(found, key=lambda c: c.timestampMillis, default=None)
        if last is None:
            return None
        if len(found) > 1:
            # Compared with, never written: two that fit what DataHub stores may not fit as one.
            last = _listing(last, [u for c in found for u in _urns(c)], sys.maxsize)
        self._recorded = set(_urns(last))
        return last

    def commit(self) -> None:
        for job_name, checkpoint in self.state_to_commit.items():
            listed = _urns(checkpoint)
            refused = (self._recorded - set(listed)).intersection(self.refused)
            self.retry = self._not_removed(sorted(refused))
            if self.retry:
                checkpoint = _listing(
                    checkpoint,
                    [*listed, *self.retry],
                    StatefulIngestionConfig().max_checkpoint_state_size,
                )
            # DataHub returns the newest by this time: never older than the one it replaces, whatever the clocks say.
            checkpoint.timestampMillis = max(
                checkpoint.timestampMillis, self._newest + 1
            )
            # DataHub keeps one for each time and message id: two deploys that end up with the same time keep both.
            checkpoint.messageId = checkpoint.runId
            self.state_to_commit[job_name] = checkpoint
        super().commit()
        for job_name, checkpoint in self.state_to_commit.items():
            # Its checkpoint now stands for the runs this one compared with. Until here they stay noted: had it
            # stopped, the next deploy would compare with them.
            self._note(
                self._job(checkpoint.pipelineName, job_name),
                add={_key(checkpoint.runId, "recorded"): _now()},
                # A deploy that ran during this one may have looked for it already; the next is to wait for it.
                remove=[_key(checkpoint.runId, "looked"), *_keys(self._compared)],
                what="that this deploy has recorded what it published",
                so="A ctx deploy started in the next minute or so may not wait for that record, and a page removed by "
                "then may stay in DataHub",
            )

    def _miss(self, urn: str, missing: list[Run]) -> None:
        """Says which runs DataHub shows no checkpoint for, then counts that this deploy looked: in that order, so
        that one that stops here has said it, or leaves it for the next to say. Every deploy says it again, until ctx
        stops looking: one that is still running may publish a page after this, and then stop. One that deployed this
        very commit is counted and not said: this deploy has all its pages, and the next may not."""
        self.missed = []
        looked: dict[str, str] = {}
        given_up: list[Run] = []
        for run in sorted(missing, key=lambda r: r.looked):  # the newest first
            why = "not_shown" if run.recorded else "not_recorded"
            if run.looked >= LOOKS:
                why = "gave_up"
                given_up.append(run)
            else:
                looked[_key(run.id, "looked")] = str(run.looked + 1)
            if why == "gave_up" or not run.commit or run.commit != self.deploying:
                self.missed.append(Missed(run, why, self.deploying))
        for missed in self.missed[:SAID]:
            self._warn(missed.message)
        if len(self.missed) > SAID:
            self._warn(
                f"{len(self.missed) - SAID} more earlier deploys that this one could not compare with (--json lists "
                "all)"
            )
        if looked or given_up:
            self._note(
                urn,
                add=looked,
                remove=_keys(given_up),
                what="of the earlier deploys this one looked for",
                so="Nothing is lost: the next ctx deploy looks for them again, and may wait for them again",
            )

    def _not_removed(self, urns: list[str]) -> list[str]:
        """These without the ones removed already, by someone in DataHub: nothing to try again. One it cannot tell of
        is tried again, and so are all after it: a DataHub that is down or slow is not asked about each."""
        deadline = time.monotonic() + ASK_SECONDS
        left: list[str] = []
        for i, urn in enumerate(urns):
            if time.monotonic() >= deadline:
                return left + urns[i:]
            try:
                status = self.graph.get_aspect(urn, StatusClass)
            except Exception:  # noqa: BLE001
                return left + urns[i:]
            if not (status and status.removed):
                left.append(urn)
        return left

    def _job(self, pipeline_name: str, job_name: JobId) -> str:
        return self.get_data_job_urn(self.orchestrator_name, pipeline_name, job_name)

    def _note_start(self, urn: str) -> list[Run]:
        """Notes that this run started, before it writes a page: should it stop before it has recorded what it
        published, the next one knows of it. Returns the other runs noted."""
        info, unread = None, None
        try:
            info = self.graph.get_aspect(urn, DataJobInfoClass)
        except Exception as e:  # noqa: BLE001 - raised below: this run still writes its pages, so it is noted first
            unread = e
        self._note(
            urn,
            add={
                _key(self.run_id, "started"): _now(),
                _key(self.run_id, "commit"): self.deploying,
            },
            create=info is None,
            what="that this deploy started",
            so="Should it stop before its end, the next ctx deploy does not know that it ran, and a page it published "
            "may stay in DataHub once the repo has removed it",
        )
        if unread:
            raise unread
        runs: dict[str, dict[str, Any]] = {}
        for key, value in ((info.customProperties if info else None) or {}).items():
            run, _, field = key.removeprefix(NOTE).rpartition(".")
            if not key.startswith(NOTE) or not run or run == self.run_id:
                continue
            known = runs.setdefault(run, {})
            if field == "looked":
                known[field] = int(value) if value.isdecimal() else 0
            elif field in ("started", "commit", "recorded"):
                known[field] = value
        return [Run(id=run, **fields) for run, fields in runs.items()]

    def _note(
        self,
        urn: str,
        add: dict[str, str],
        what: str,
        so: str,
        remove: Iterable[str] = (),
        create: bool = False,
    ) -> None:
        """Adds and removes properties of the dataJob, and no others. One DataHub refuses does not stop the deploy:
        its pages are still written, and its checkpoint; but it is said at once, as it may not live to say it: `what`
        was to be noted, and what comes of it (`so`)."""
        patch = DataJobPatchBuilder(urn)
        for key, value in add.items():
            patch.add_custom_property(key, value)
        for key in remove:
            patch.remove_custom_property(key)
        try:
            if create:
                self._create(urn)
            for change in patch.build():
                # Synchronous whatever DATAHUB_EMIT_MODE says: the next deploy relies on reading it back.
                self.graph.emit_mcp(change, emit_mode=EmitMode.SYNC_PRIMARY)
        except Exception as e:  # noqa: BLE001
            why = f"{type(e).__name__}: {e}"[:300]
            self._warn(f"DataHub refused the note {what} ({why}). {so}")

    def _warn(self, message: str) -> None:
        """Says it there and then, once. On one line: DataHub's own words are in it, and a line that starts with
        `::` in the log of a GitHub job is a command."""
        message = " ".join(message.split())
        if message not in self.warned:
            self.warned.append(message)
            self.say(f"! {message}")

    def _create(self, urn: str) -> None:
        """The dataJob's own aspects, which a property needs. Soft-deleted first, so search never shows it."""
        self.graph.emit_mcp(
            MetadataChangeProposalWrapper(
                entityUrn=urn, aspect=StatusClass(removed=True)
            ),
            emit_mode=EmitMode.SYNC_PRIMARY,
        )
        try:
            self.graph.emit_mcp(
                MetadataChangeProposalWrapper(
                    entityUrn=urn,
                    changeType=ChangeTypeClass.CREATE,
                    aspect=DataJobInfoClass(
                        name="ctx deploy",
                        type="COMMAND",
                        description="What ctx deploy remembers between deploys, to find the pages removed from the "
                        "repo.",
                    ),
                ),
                emit_mode=EmitMode.SYNC_PRIMARY,
            )
        except Exception:  # noqa: BLE001 - another deploy created it meanwhile; else the property is refused, and said
            pass

    def _find(
        self, urn: str, runs: list[Run]
    ) -> dict[str, DatahubIngestionCheckpointClass]:
        """The checkpoints DataHub shows for these runs, by run: all asked for at once, so that every deploy looks for
        every run, however many there are and however slowly DataHub answers. It waits for one that was written and
        that no deploy has looked for yet; for the others it only looks."""
        found: dict[str, DatahubIngestionCheckpointClass] = {}
        deadline = time.monotonic() + WAIT_SECONDS
        said = False
        while True:
            missing = [r.id for r in runs if r.id not in found]
            if missing:
                any_of = {"field": "runId", "condition": "EQUAL", "values": missing}
                for checkpoint in self.graph.get_timeseries_values(
                    entity_urn=urn,
                    aspect_type=DatahubIngestionCheckpointClass,
                    filter={"or": [{"and": [any_of]}]},
                    limit=len(missing),  # a run writes one
                ):
                    found[checkpoint.runId] = checkpoint
            due = [r for r in runs if r.recorded and not r.looked and r.id not in found]
            if not due or time.monotonic() >= deadline:
                return found
            if not said:
                said = True
                self.say(
                    "waiting for DataHub to show what the last deploy published (about "
                    f"{WAIT_SECONDS / 60:.0f} minutes at most), to tell which pages were removed since"
                )
            time.sleep(POLL_SECONDS)


def attach(
    source: Any, commit: str, refused: Collection[str], say: Callable[[str], None]
) -> DeployState | None:
    """The run's state, told the commit it deploys, which writes DataHub refuses (`refused`, filled as the run
    writes) and how to tell the user something; None for a run that keeps none (a dry run, `--check`)."""
    state = getattr(
        getattr(source, "state_provider", None),
        "ingestion_checkpointing_state_provider",
        None,
    )
    if not isinstance(state, DeployState):
        return None
    state.deploying, state.refused, state.say = commit, refused, say
    return state


def _now() -> str:
    now = dt.datetime.fromtimestamp(time.time(), tz=dt.timezone.utc)
    return f"{now:%Y-%m-%dT%H:%M:%SZ}"


def _key(run_id: str, field: str) -> str:
    return f"{NOTE}{run_id}.{field}"


def _keys(runs: Iterable[Run]) -> list[str]:
    fields = ("started", "commit", "recorded", "looked")
    return [_key(r.id, f) for r in runs for f in fields]


def _urns(checkpoint: DatahubIngestionCheckpointClass) -> list[str]:
    read = Checkpoint.create_from_checkpoint_aspect(
        "", checkpoint, GenericCheckpointState
    )
    return list(read.state.urns) if read else []


def _listing(
    checkpoint: DatahubIngestionCheckpointClass, urns: Iterable[str], max_bytes: int
) -> DatahubIngestionCheckpointClass:
    """The same run's checkpoint, listing these URNs."""
    listing = Checkpoint(
        job_name="",
        pipeline_name=checkpoint.pipelineName,
        run_id=checkpoint.runId,
        state=GenericCheckpointState(urns=list(dict.fromkeys(urns))),
    ).to_checkpoint_aspect(max_bytes)
    if listing is None:
        raise ValueError("the deploy's record of what it published is too large")
    listing.timestampMillis = checkpoint.timestampMillis
    return listing
