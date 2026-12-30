# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""ODCS, the first opt-in standard: it reads `contracts/` only in a repo whose profile names it, and reads a
contract as DataHub's `odcs` source does. The lock fixture `contracts` holds the findings for each rule."""

import json
import sys
from pathlib import Path

import pytest

from datahub_context import (
    contract_envs,
    contract_urns,
    ir,
    ruleset,
    standard,
    standards,
)
from datahub_context import deploy as dp
from datahub_context.builtin.standards.odcs import model
from datahub_context.builtin.standards.okf.listing import TOP_INDEXED
from datahub_context.pages import Layout, Repo

sys.path.insert(0, str(Path(__file__).parent / "lock"))
import collect  # noqa: E402 - the lock's helpers, as test_behavior_lock imports them

FIXTURE = Path(__file__).parent / "fixtures" / "lock" / "repos" / "contracts"
CONTRACT = """\
apiVersion: v3.1.0
kind: DataContract
id: orders
version: 1.0.0
status: active
"""


def _repo(tmp_path: Path, profile: str) -> Repo:
    (tmp_path / "ctx.yaml").write_text(f"profile:\n  okf: '0.2'\n{profile}")
    (tmp_path / "contracts").mkdir()
    (tmp_path / "contracts" / "orders.yaml").write_text("- not a contract\n")
    return Repo(tmp_path)


def _odc(repo: Repo) -> list[tuple[str, str]]:
    return [
        (f.path, f.rule) for f in standard.findings(repo) if f.rule.startswith("ODC")
    ]


def test_a_repo_that_does_not_name_odcs_reads_no_contracts(tmp_path):
    repo = _repo(tmp_path, "")
    assert _odc(repo) == []
    assert "contracts" not in standard.folders()
    assert "contracts" not in TOP_INDEXED
    assert "odcs" not in standard.pins()  # ctx init does not add it unless asked
    rules = ruleset.resolve(repo.config())
    assert not {r for r in rules.active if r.startswith("ODC")}
    assert (
        ruleset.describe(rules).split(" (")[0]
        == ruleset.describe(ruleset.resolve({"profile": {"okf": "0.2"}})).split(" (")[0]
    )


def test_a_repo_that_names_odcs_checks_its_contracts(tmp_path):
    repo = _repo(tmp_path, "  odcs: 3.1.0\n")
    assert _odc(repo) == [("contracts/orders.yaml", "ODC001")]
    assert {"ODC001", "ODC002", "ODC003", "ODC004", "ODC008"} <= ruleset.resolve(
        repo.config()
    ).active
    (tmp_path / "contracts" / "orders.yaml").write_text(CONTRACT)
    assert _odc(Repo(tmp_path)) == []


def test_a_contract_in_a_folder_ctx_does_not_read_is_reported(tmp_path):
    """A team folder inside a domain ctx.yaml does not declare: the contract is neither checked nor published, so
    ctx says so instead of skipping it."""
    repo = _repo(
        tmp_path, "  odcs: 3.1.0\ndomains:\n  ads: {name: Ads, path: domains/ads}\n"
    )
    (tmp_path / "contracts" / "orders.yaml").write_text(CONTRACT)
    for path in (
        "domains/ads/teamx/contracts/clicks.yaml",
        "guides/contracts/notes.yml",
        "domains/ads/contracts/hourly/views.yaml",  # read: a subfolder of a domain's contracts/
        "domains/ads/teamx/contracts/README.md",  # not YAML
    ):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(
            CONTRACT.replace("id: orders", f"id: {Path(path).stem}")
        )
    found = {
        f.path: f.message
        for f in standard.findings(Repo(tmp_path))
        if f.rule == "ODC005"
    }
    assert set(found) == {
        "domains/ads/teamx/contracts/clicks.yaml",
        "guides/contracts/notes.yml",
    }
    assert found["domains/ads/teamx/contracts/clicks.yaml"].endswith(
        "domains/ads/teamx is not a domain in ctx.yaml. Move the file to domains/ads/contracts/, "
        "or declare domains/ads/teamx as a domain; if it is not a contract, add it to `exclude` in ctx.yaml"
    )
    assert found["guides/contracts/notes.yml"].endswith(
        "Move the file to contracts/ or a domain's contracts/ folder; if it is not a contract, add it to "
        "`exclude` in ctx.yaml"
    )
    assert "ODC005" in ruleset.resolve(repo.config()).active


def test_a_domain_folder_named_contracts_has_its_contracts_read(tmp_path):
    """A domain at `domains/contracts`: its own `contracts/` folder is read, and a stray file names the folder under
    the domain, not the `contracts` segment of the domain's path."""
    _repo(
        tmp_path,
        "  odcs: 3.1.0\ndomains:\n  contracts: {name: Contracts, path: domains/contracts}\n"
        "  ads: {name: Ads, path: teams/ads}\n",
    )
    (tmp_path / "contracts" / "orders.yaml").write_text(CONTRACT)
    for path in (
        "domains/contracts/contracts/legal.yaml",
        "domains/contracts/teamx/contracts/nda.yaml",
        "teams/ads/sub/contracts/clicks.yaml",
    ):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(
            CONTRACT.replace("id: orders", f"id: {Path(path).stem}")
        )
    repo = Repo(tmp_path)
    assert "domains/contracts/contracts/legal.yaml" in standard.implementation(
        "odcs"
    ).files(repo)
    found = {f.path: f.message for f in standard.findings(repo) if f.rule == "ODC005"}
    assert set(found) == {
        "domains/contracts/teamx/contracts/nda.yaml",
        "teams/ads/sub/contracts/clicks.yaml",
    }
    assert found["domains/contracts/teamx/contracts/nda.yaml"].endswith(
        "domains/contracts/teamx is not a domain in ctx.yaml. Move the file to domains/contracts/contracts/, "
        "or declare domains/contracts/teamx as a domain; if it is not a contract, add it to `exclude` in ctx.yaml"
    )
    assert found["teams/ads/sub/contracts/clicks.yaml"].endswith(
        "teams/ads/sub is not a domain in ctx.yaml. Move the file to teams/ads/contracts/, "
        "or declare teams/ads/sub as a domain; if it is not a contract, add it to `exclude` in ctx.yaml"
    )


def test_a_stray_contract_with_no_domain_folder_to_name_gets_the_general_fix(
    tmp_path,
):
    """`domains/contracts/x.yaml` with no domain declared there: Layout reads `contracts` as the domain, but there
    is no folder under it to name, so the message does not tell the author to move the file where it is."""
    _repo(tmp_path, "  odcs: 3.1.0\n")
    (tmp_path / "contracts" / "orders.yaml").write_text(CONTRACT)
    (tmp_path / "domains" / "contracts").mkdir(parents=True)
    (tmp_path / "domains" / "contracts" / "x.yaml").write_text(
        CONTRACT.replace("id: orders", "id: x")
    )
    (found,) = [f for f in standard.findings(Repo(tmp_path)) if f.rule == "ODC005"]
    assert found.path == "domains/contracts/x.yaml"
    assert found.message.endswith(
        "Move the file to contracts/ or a domain's contracts/ folder; if it is not a contract, add it to "
        "`exclude` in ctx.yaml"
    )


def test_an_eval_in_a_contracts_folder_ctx_does_not_read_is_not_a_stray_contract(
    tmp_path,
):
    _repo(tmp_path, "  odcs: 3.1.0\n")
    (tmp_path / "contracts" / "orders.yaml").write_text(CONTRACT)
    (tmp_path / "guides" / "contracts").mkdir(parents=True)
    (tmp_path / "guides" / "contracts" / "q.yaml").write_text(
        "id: eval:orders-count\nquestion: How many orders?\n"
    )
    assert not [f for f in standard.findings(Repo(tmp_path)) if f.rule == "ODC005"]


def test_a_repo_that_does_not_name_odcs_reports_no_stray_contract(tmp_path):
    repo = _repo(tmp_path, "")
    (tmp_path / "guides" / "contracts").mkdir(parents=True)
    (tmp_path / "guides" / "contracts" / "notes.yaml").write_text(CONTRACT)
    assert _odc(repo) == []


@pytest.mark.parametrize(
    ("pin", "warned"), [("3.0.2", False), ("3.2.0", False), ("4.0.0", True)]
)
def test_a_profile_pin_names_a_version_datahub_reads(tmp_path, pin, warned):
    repo = _repo(tmp_path, f"  odcs: {pin}\n")
    got = [f for f in standards.profile_findings(repo) if "odcs" in f.message]
    assert bool(got) == warned
    if warned:
        assert got[0].rule == "PRF002"
        assert "3.0.0, 3.0.1, 3.0.2, 3.1.0, 3.2.0" in got[0].message


def test_dates_and_leading_zeros_stay_as_written():
    doc = model.load("id: 0777\nversion: 2026-01-01\ncount: 12\n")
    assert doc == {"id": "0777", "version": "2026-01-01", "count": 12}


def _contracts() -> list[Path]:
    return sorted(FIXTURE.rglob("contracts/*.yaml"))


@pytest.mark.parametrize("path", _contracts(), ids=lambda p: p.name)
def test_ctx_reads_a_contract_as_datahubs_odcs_source_does(path):
    """What ctx reports against a contract's version and schema is what DataHub's source refuses."""
    source = pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    config = pytest.importorskip("datahub.ingestion.source.odcs.odcs_config")
    from datahub.ingestion.api.common import PipelineContext

    text = path.read_text()
    assert model.load(text) == source._load_contract_yaml(text)
    doc = model.load(text)
    if not isinstance(doc, dict):
        return  # ODC001: DataHub's source skips it too
    dh = source.ODCSSource(
        config.ODCSSourceConfig(path=str(path), strict_validation=True),
        PipelineContext(run_id="odcs-equivalence"),
    )
    repo = Repo(FIXTURE)
    ours = [
        f
        for f in standard.implementation("odcs").check(repo)
        if f.path == path.relative_to(FIXTURE).as_posix()
        and f.rule in ("ODC002", "ODC003")
    ]
    assert dh._validate(doc, str(path)) == (not ours)


def test_odcs_rules_are_in_no_preset_and_run_where_it_applies_unless_ignored():
    from datahub_context.ruleset import PRESETS

    assert not any(r.startswith("ODC") for p in PRESETS.values() for r in p)
    cfg = {
        "profile": {"odcs": "3.2.0"},
        "rules": {"extends": "recommended-2026.11", "ignore": ["ODC003"]},
    }
    active = ruleset.resolve(cfg).active
    assert {"ODC001", "ODC002", "ODC004"} <= active and "ODC003" not in active


@pytest.mark.parametrize(
    "rules",
    [{}, {"extends": []}, {"select": ["WRD001"]}],
    ids=["empty", "no-preset", "select-only"],
)
def test_a_rules_block_that_starts_from_no_preset_runs_no_odcs_rule(rules):
    active = ruleset.resolve({"profile": {"odcs": "3.2.0"}, "rules": rules}).active
    assert not {r for r in active if r.startswith("ODC")}
    picked = ruleset.resolve(
        {"profile": {"odcs": "3.2.0"}, "rules": {"select": ["ODC001"]}}
    )
    assert {r for r in picked.active if r.startswith("ODC")} == {"ODC001"}


@pytest.mark.parametrize(("pin", "said"), [("", "empty"), ("false", "false")])
def test_an_empty_or_false_pin_is_off_and_said(tmp_path, pin, said):
    repo = _repo(tmp_path, f"  odcs: {pin}\n")
    assert _odc(repo) == []
    assert not standard.applies(standard.ODCS, repo)
    assert not {r for r in ruleset.resolve(repo.config()).active if r.startswith("ODC")}
    (got,) = [f for f in standards.profile_findings(repo) if "odcs" in f.message]
    assert (
        got.rule == "PRF002"
        and f"profile.odcs: {said}, so odcs does not apply" in got.message
    )


def test_each_supported_version_has_its_schema():
    assert set(model.SCHEMA_OF) == set(standard.ODCS.supported)
    with pytest.raises(KeyError):
        model.validator("3.3.0")


def test_a_contract_is_context_where_odcs_applies(tmp_path):
    assert (
        _repo(tmp_path, "  odcs: 3.2.0\n").change_kind()("contracts/orders.yaml")
        == "context"
    )
    assert "contracts" in standard.folders(Repo(tmp_path))
    assert "contracts" not in standard.folders()


def test_contracts_is_never_a_nested_domain_slug():
    from datahub_context.lint import RESERVED_SLUGS

    assert "contracts" in RESERVED_SLUGS


def test_upgrade_keeps_an_opt_in_pin_where_it_is_written():
    from datahub_context.migrate import _profile

    text = "profile:\n  odcs: 3.2.0\n  version: '0.1'\n  okf: '0.1'\nrules: {}\n"
    lines = _profile(text).split("\n")
    assert lines[1] == "  odcs: 3.2.0"
    assert lines.index("  odcs: 3.2.0") < next(
        i for i, ln in enumerate(lines) if ln.startswith("  okf:")
    )


def test_each_schema_entry_of_a_contract_is_a_logical_dataset_node():
    unresolved: list[str] = []
    at = ir.Resolve(
        platform="datahub",
        owner_repo="example-org/analytics",
        domains={},
        link=lambda p: [],
        domain=lambda d: None,
        table=lambda fqn: None,
        owners=lambda v: [],
        terms=lambda v: [],
        page_tables=lambda fm: [],
        pages=lambda: [],
        document=lambda page: "",
        owners_written=lambda path, v: None,
        unresolved=unresolved.append,
    )
    repo = Repo(FIXTURE)
    got = standard.implementation("odcs").nodes(repo, at)
    assert [(n.kind, n.urn, n.id, n.origin) for n in got] == [
        (
            "dataset",
            "urn:li:dataset:(urn:li:dataPlatform:odcs,product-events.events,PROD)",
            "contract:product-events",
            ir.Origin("odcs", "contracts/events.yaml", None),
        ),
        (
            "dataset",
            "urn:li:dataset:(urn:li:dataPlatform:odcs,sales-accounts.accounts,PROD)",
            "contract:sales-accounts",
            ir.Origin("odcs", "domains/sales/contracts/accounts.yaml", "sales"),
        ),
    ]
    assert got[1].fields == {
        "path": "domains/sales/contracts/accounts.yaml",
        "schema": "accounts",
    }
    # A contract ctx check reports an error on is not published, and says why.
    assert sorted(unresolved) == [
        "contract in domains/engagement/contracts/notes.yaml (ctx check: ODC001)",
        "contract in domains/sales/contracts/broken.yaml (ctx check: ODC003)",
        "contract in domains/sales/contracts/copy-of-accounts.yaml (ctx check: ODC004)",
        "contract in domains/sales/contracts/future.yaml (ctx check: ODC002)",
        "contract in domains/sales/teamx/contracts/leads.yaml (ctx check: ODC005)",
    ]


ORDERS = (
    CONTRACT
    + "authoritativeDefinitions:\n  - type: businessDefinition\n    url: not a url\n"
    + "schema:\n  - name: orders\n    properties:\n      - name: id\n        logicalType: string\n"
)


def _deploy(
    tmp_path: Path,
    contracts: dict[str, str],
    target: dict | None = None,
    uncommitted: dict[str, str] | None = None,
    ctx_yaml: str = "",
):
    """ctx deploy's pipeline on a repo of these contracts, into a file: (the source, the MCPs written). The
    `uncommitted` files are written to the clone after the commit the deploy publishes; `ctx_yaml` is added to
    ctx.yaml."""
    # acryl-datahub is the optional deploy extra.
    from datahub.ingestion.run.pipeline import Pipeline

    src = tmp_path / "src"
    src.mkdir()
    (src / "ctx.yaml").write_text("profile:\n  okf: '0.2'\n  odcs: 3.1.0\n" + ctx_yaml)
    for path, text in contracts.items():
        (src / path).parent.mkdir(parents=True, exist_ok=True)
        (src / path).write_text(text)
    root = collect.git_repo(src, tmp_path / "repo")
    for path, text in (uncommitted or {}).items():
        (root / path).write_text(text)
    repo = Repo(root, ref="HEAD")
    graph = dp.plan(repo, "example-org/analytics", repo.config(), {})
    rec = dp.recipe(
        repo_path=root,
        prefix="",
        owner_repo="example-org/analytics",
        branch="main",
        ref="HEAD",
        target=target or {},
        sink={"type": "file", "config": {"filename": str(tmp_path / "mcps.json")}},
        graph=graph,
    )
    rec["source"]["config"]["stateful_ingestion"] = {"enabled": False}
    pipeline = Pipeline.create(rec)
    pipeline.run()
    return pipeline.source, (tmp_path / "mcps.json").read_text()


def _failures(source) -> dict[str, list[str]]:
    return {f.title: list(f.context) for f in source.report.failures}


def test_what_datahubs_odcs_source_leaves_out_is_listed_with_the_contract(tmp_path):
    """The deploy runs DataHub's own source on each contract; what it cannot store is listed for the file."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    source, mcps = _deploy(tmp_path, {"contracts/orders.yaml": ORDERS})
    assert "urn:li:dataset:(urn:li:dataPlatform:odcs,orders.orders,PROD)" in mcps
    left_out = source.links_not_written["contracts/orders.yaml"]
    assert any("not a url" in why for why in left_out), left_out
    assert not _failures(source)


@pytest.mark.parametrize("written", [0, 1], ids=["before-any", "part-way"])
def test_a_contract_datahub_fails_on_is_a_failure_and_the_others_publish(
    tmp_path, monkeypatch, written
):
    """A failure, so stale removal keeps what an earlier deploy published for it; one contract never stops the rest.
    Part way through a contract is a failure too: what the source wrote of it is not all of it."""
    odcs_source = pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    real = odcs_source.ODCSSource._process_document

    def process(self, *args, **kwargs):
        # The source names each file by its path in the repo.
        failing = kwargs["odcs_file"] == "domains/sales/contracts/orders.yaml"
        for n, wu in enumerate(real(self, *args, **kwargs)):
            if failing and n == written:
                raise RuntimeError("boom")
            yield wu

    monkeypatch.setattr(odcs_source.ODCSSource, "_process_document", process)
    other = ORDERS.replace("id: orders", "id: sales-orders")
    source, mcps = _deploy(
        tmp_path,
        {"contracts/orders.yaml": ORDERS, "domains/sales/contracts/orders.yaml": other},
    )
    assert "urn:li:dataset:(urn:li:dataPlatform:odcs,orders.orders,PROD)" in mcps
    assert ("sales-orders.orders" in mcps) is bool(written)
    assert _failures(source)["Data contract not published"] == [
        "domains/sales/contracts/orders.yaml"
    ]
    # Its warnings are not listed as links left out of a contract that was not published.
    assert "domains/sales/contracts/orders.yaml" not in source.links_not_written


def _report(source) -> str:
    return json.dumps(
        [
            [e.title, e.message, list(e.context)]
            for e in [*source.report.warnings, *source.report.failures]
        ]
    )


def test_datahubs_source_reads_each_contract_at_the_deployed_commit_by_its_repo_path(
    tmp_path,
):
    """The deploy runs DataHub's source over the contracts as the deployed commit has them, each under its path in
    the repo: an uncommitted edit is not published, and no path on the machine that ran the deploy reaches DataHub
    or the report."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    path = "domains/sales/contracts/orders.yaml"
    source, mcps = _deploy(
        tmp_path,
        {path: ORDERS},
        uncommitted={path: ORDERS.replace("name: orders", "name: changed")},
    )
    assert "urn:li:dataset:(urn:li:dataPlatform:odcs,orders.orders,PROD)" in mcps
    assert "orders.changed" not in mcps
    assert "ctx-odcs-" not in mcps
    assert "ctx-odcs-" not in _report(source)
    # The source's warning about the file is listed with it.
    assert any("not a url" in why for why in source.links_not_written[path])


# What a contract names and never defines: (the column's line, the URN it names, the warning that lists it).
TERMS = (
    "classification: restricted{n}",
    "urn:li:glossaryTerm:classification-restricted{n}",
    "Glossary terms kept",
)
TAGS = ("tags: [shared{n}]", "urn:li:tag:shared{n}", "Tags kept")
names_terms_or_tags = pytest.mark.parametrize(
    "line, urn, title", [TERMS, TAGS], ids=["terms", "tags"]
)


def _naming(line: str, columns: int = 1) -> str:
    """ORDERS with this many columns, each with `line`, which names a glossary term or a tag."""
    props = "".join(
        f"      - name: c{n}\n        logicalType: string\n        {line.format(n=n)}\n"
        for n in range(columns)
    )
    return CONTRACT + "schema:\n  - name: orders\n    properties:\n" + props


def _classified(columns: int = 1) -> str:
    return _naming(TERMS[0], columns)


@names_terms_or_tags
def test_a_glossary_term_or_tag_a_contract_names_is_never_created(
    tmp_path, line, urn, title
):
    """A contract names glossary terms (a column's classification) and tags, and defines neither. No key aspect goes
    out for one, so DataHub does not create it and ctx's stale removal never soft-deletes it once no contract
    names it."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    source, mcps = _deploy(tmp_path, {"contracts/orders.yaml": _naming(line)})
    assert not _failures(source)
    assert urn.format(n=0) in mcps
    assert urn.format(n=0) not in {m["entityUrn"] for m in json.loads(mcps)}


class _Stateful:
    """A repo deployed again and again, with stale removal on, its checkpoint in a file."""

    def __init__(self, tmp_path: Path, files: dict[str, str]):
        src = tmp_path / "src"
        src.mkdir()
        (src / "ctx.yaml").write_text("profile:\n  okf: '0.2'\n  odcs: 3.1.0\n")
        (src / "guide.md").write_text("# Guide\n\nKept, so the repo is never empty.\n")
        for path, text in files.items():
            (src / path).parent.mkdir(parents=True, exist_ok=True)
            (src / path).write_text(text)
        self.tmp = tmp_path
        self.root = collect.git_repo(src, tmp_path / "repo")

    def commit(self, files: dict[str, str | None]) -> None:
        import subprocess

        for path, text in files.items():
            if text is None:
                (self.root / path).unlink()
            else:
                (self.root / path).write_text(text)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "add", "-A"], cwd=self.root, check=True)
        subprocess.run([*git, "commit", "-qm", "change"], cwd=self.root, check=True)

    def deploy(
        self,
        run: str,
        earlier_ctx: bool = False,
        target: dict | None = None,
        source: dict | None = None,
    ):
        """(the source, the URNs soft-deleted). `earlier_ctx` deploys as ctx did before it dropped the glossary
        term and tag key aspects the framework adds. `source` is added to the source's own settings."""
        import types

        from datahub.ingestion.run.pipeline import Pipeline

        repo = Repo(self.root, ref="HEAD")
        out = self.tmp / f"{run}.json"
        rec = dp.recipe(
            repo_path=self.root,
            prefix="",
            owner_repo="example-org/analytics",
            branch="main",
            ref="HEAD",
            target=target or {},
            sink={"type": "file", "config": {"filename": str(out)}},
            graph=dp.plan(repo, "example-org/analytics", repo.config(), {}),
        )
        rec["source"]["config"]["stateful_ingestion"] = {
            "enabled": True,
            "state_provider": {
                "type": "file",
                "config": {"filename": str(self.tmp / "state.json")},
            },
        }
        rec["source"]["config"].update(source or {})
        pipeline = Pipeline.create(rec)
        source = pipeline.source
        if earlier_ctx:
            source.get_workunit_processors = types.MethodType(
                lambda self: super(type(self), self).get_workunit_processors(), source
            )
        pipeline.run()
        removed = [
            m["entityUrn"]
            for m in json.loads(out.read_text())
            if m.get("aspectName") == "status" and m["aspect"]["json"]["removed"]
        ]
        return source, removed


def _listed(source, title: str) -> list[str]:
    """The URNs the warning with this title lists, over all its entries."""
    entries = [c for w in source.report.warnings if w.title == title for c in w.context]
    assert all(len(e) <= 1000 for e in entries), "DataHub cuts a longer one off"
    return [u for e in entries for u in e.split(": ", 1)[-1].split(", ")]


def _recorded(source) -> list[str]:
    """The URNs this run's checkpoint records as its own."""
    job = source.stale_entity_removal_handler.job_id
    return source.state_provider.get_current_checkpoint(job).state.urns


@names_terms_or_tags
def test_a_glossary_term_or_tag_an_earlier_deploy_recorded_is_kept_and_listed(
    tmp_path, line, urn, title
):
    """Earlier deploys recorded each term and tag a contract, page or metric named as their own, so stale removal
    would soft-delete it on the first deploy that no longer records it, one someone else defined included. Each is
    kept and listed instead. What ctx does own, a removed contract's dataset, is still removed: thirty of them gone
    from the state at once do not count as entities changed, which would trip stale removal's fail-safe."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    repo = _Stateful(tmp_path, {"contracts/orders.yaml": _naming(line, 30)})
    repo.deploy("first", earlier_ctx=True)
    repo.commit({"contracts/orders.yaml": None})
    source, removed = repo.deploy("second")
    assert not source.report.failures
    assert "urn:li:dataset:(urn:li:dataPlatform:odcs,orders.orders,PROD)" in removed
    names = {urn.format(n=n) for n in range(30)}
    assert not names & set(removed)
    assert sorted(_listed(source, title)) == sorted(names)
    # Listed once: they have left the state.
    source, removed = repo.deploy("third")
    assert removed == []
    assert _listed(source, title) == []


@names_terms_or_tags
def test_a_recorded_term_or_tag_the_repo_still_names_leaves_the_state_too(
    tmp_path, line, urn, title
):
    """The run cannot tell which ones the repo still names, so it forgets them all, with no failure and nothing
    removed. An earlier ctx run after that finds none of them to remove either."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    repo = _Stateful(tmp_path, {"contracts/orders.yaml": _naming(line, 30)})
    repo.deploy("first", earlier_ctx=True)
    for run, listed in (("second", 30), ("third", 0)):
        source, removed = repo.deploy(run)
        assert not source.report.failures, run
        assert removed == [], run
        assert len(_listed(source, title)) == listed, run
    repo.commit({"contracts/orders.yaml": None})
    _, removed = repo.deploy("rolled-back", earlier_ctx=True)
    assert "urn:li:dataset:(urn:li:dataPlatform:odcs,orders.orders,PROD)" in removed
    assert not {urn.format(n=n) for n in range(30)} & set(removed)


@names_terms_or_tags
def test_recorded_terms_and_tags_are_kept_through_a_deploy_that_fails(
    tmp_path, line, urn, title
):
    """A failure skips stale removal and carries the last state over, without the terms and tags: the deploy that
    recovers removes none of them and does not list them again."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    repo = _Stateful(tmp_path, {"contracts/orders.yaml": _naming(line)})
    repo.deploy("first", earlier_ctx=True)
    repo.commit({"contracts/orders.yaml": "kind: DataContract\nschema: 3\n"})
    source, removed = repo.deploy("second")
    assert source.report.failures
    assert removed == []
    assert _listed(source, title) == [urn.format(n=0)]
    assert urn.format(n=0) not in _recorded(source)
    repo.commit({"contracts/orders.yaml": None})
    source, removed = repo.deploy("third")
    assert not source.report.failures
    assert "urn:li:dataset:(urn:li:dataPlatform:odcs,orders.orders,PROD)" in removed
    assert urn.format(n=0) not in removed
    assert _listed(source, title) == []


def test_recorded_terms_and_tags_leave_the_state_past_the_sources_file_limit(
    tmp_path,
):
    """Past `max_files` the source reads part of the repo, and copies the last deploy's whole state into this one's
    so nothing it did not read is removed. The terms and tags are gone from it by then."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    line, urn, title = TAGS
    repo = _Stateful(tmp_path, {"contracts/orders.yaml": _naming(line)})
    repo.commit({"more.md": "# More\n\nA second page.\n"})
    repo.deploy("first", earlier_ctx=True)
    source, removed = repo.deploy("second", source={"max_files": 1})
    assert removed == []
    assert _listed(source, title) == [urn.format(n=0)]
    assert any(u.startswith("urn:li:document:") for u in _recorded(source))
    assert urn.format(n=0) not in _recorded(source)


def test_a_data_contract_the_source_keeps_is_kept_by_ctxs_stale_removal(
    tmp_path, monkeypatch
):
    """The source keeps an earlier run's entity it cannot decide about by adding it to its stale-removal state: a
    retired contract's data contract, when DataHub's lifecycle stages cannot be read. Its own removal is off, so the
    keep reaches ctx's state, and ctx does not remove what the source's report says is kept."""
    odcs_source = pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    from datahub.metadata.schema_classes import StatusClass

    repo = _Stateful(tmp_path, {"contracts/orders.yaml": _classified()})
    _, removed = repo.deploy("first")
    assert removed == []

    def stages_unknown(self):
        self.report.warning(
            title="Could not read DataHub's lifecycle stages",
            message="retired contracts' data contracts are kept",
        )
        return None

    # DataHub has the contract, live, and cannot list its lifecycle stages.
    monkeypatch.setattr(
        odcs_source.ODCSSource,
        "_stored_data_contracts",
        lambda self, urns: {u: StatusClass(removed=False) for u in urns},
    )
    monkeypatch.setattr(
        odcs_source.ODCSSource, "_usable_contract_stages", stages_unknown
    )
    repo.commit(
        {
            "contracts/orders.yaml": _classified().replace(
                "status: active", "status: retired"
            )
        }
    )
    source, removed = repo.deploy("second")
    assert not [u for u in removed if u.startswith("urn:li:dataContract:")]
    assert "Could not read DataHub's lifecycle stages" in {
        w.title for w in source.report.warnings
    }


@pytest.mark.parametrize("schema", ["orders (v2)", "orders,eu", "plain"])
def test_a_schema_name_datahub_encodes_is_published_under_the_urn_datahub_gives_it(
    tmp_path, schema
):
    """DataHub percent-encodes `,`, `(` and `)` in a dataset's name. ctx names the logical dataset as it does, so a
    published contract is not reported as unpublished (which would also stop stale removal for the whole repo)."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    from datahub_context.builtin.standards.odcs import nodes

    source, mcps = _deploy(
        tmp_path,
        {"contracts/orders.yaml": ORDERS.replace("name: orders", f"name: {schema}")},
    )
    assert not _failures(source)
    assert nodes.dataset_urn("orders", schema) in {
        m["entityUrn"] for m in json.loads(mcps)
    }


def test_ctx_encodes_a_dataset_name_as_datahub_does():
    pytest.importorskip("datahub.emitter.mce_builder")
    from datahub.emitter.mce_builder import make_dataset_urn_with_platform_instance
    from datahub.utilities.urn_encoder import RESERVED_CHARS

    from datahub_context.builtin.standards.odcs import nodes

    assert set(nodes.URN_RESERVED) == RESERVED_CHARS
    for name in ["a (b)", "a,b", "x\u241fy", "plain", "100%"]:
        assert nodes.dataset_urn("c", name) == make_dataset_urn_with_platform_instance(
            "odcs", f"c.{name}", None, "PROD"
        )


@pytest.mark.parametrize(
    "first, second",
    [
        ("contracts/orders.yaml", "contracts/Orders.yaml"),
        # é as one character, then as e and a combining accent: macOS holds the two as one file.
        ("contracts/caf\u00e9.yaml", "contracts/cafe\u0301.yaml"),
    ],
    ids=["case", "unicode-normalization"],
)
def test_two_contract_paths_a_file_system_may_hold_as_one_file(tmp_path, first, second):
    """Both publish where the file system tells them apart; where it does not, the second is a failure naming the
    first, rather than one contract published under the other's path. The deploy reads contracts from git, so the
    repo holds both paths on any file system."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    import subprocess

    repo = _Stateful(tmp_path, {first: ORDERS})
    other = ORDERS.replace("id: orders", "id: sales")
    # Without precomposeunicode off, git on macOS would store the second path as the first.
    git = [
        "git",
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "-c",
        "core.precomposeunicode=false",
    ]
    blob = subprocess.run(
        [*git, "hash-object", "-w", "--stdin"],
        cwd=repo.root,
        input=other,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    subprocess.run(
        [*git, "update-index", "--add", "--cacheinfo", f"100644,{blob},{second}"],
        cwd=repo.root,
        check=True,
    )
    subprocess.run([*git, "commit", "-qm", "both"], cwd=repo.root, check=True)
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / Path(first).name).write_text("")
    one_file = (probe / Path(second).name).exists()
    source, mcps = _deploy_ref(repo.root, tmp_path / "out.json")
    published = {m["entityUrn"] for m in json.loads(mcps)}
    if one_file:
        failed = _failures(source)["Data contract not published"]
        (path,) = failed
        why = next(f.message for f in source.report.failures if path in f.context)
        assert "only in case or in how its characters are encoded" in why
        assert len({nodes_urn("orders"), nodes_urn("sales")} & published) == 1
    else:
        assert not _failures(source)
        assert {nodes_urn("orders"), nodes_urn("sales")} <= published


def nodes_urn(contract_id: str) -> str:
    return f"urn:li:dataset:(urn:li:dataPlatform:odcs,{contract_id}.orders,PROD)"


def _deploy_ref(root: Path, out: Path):
    """ctx deploy's pipeline on this git repo at HEAD, into a file: (the source, the MCPs written)."""
    from datahub.ingestion.run.pipeline import Pipeline

    repo = Repo(root, ref="HEAD")
    rec = dp.recipe(
        repo_path=root,
        prefix="",
        owner_repo="example-org/analytics",
        branch="main",
        ref="HEAD",
        target={},
        sink={"type": "file", "config": {"filename": str(out)}},
        graph=dp.plan(repo, "example-org/analytics", repo.config(), {}),
    )
    rec["source"]["config"]["stateful_ingestion"] = {"enabled": False}
    pipeline = Pipeline.create(rec)
    pipeline.run()
    return pipeline.source, out.read_text()


def test_what_the_source_reports_as_info_reaches_the_deploy_report(tmp_path):
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    source, _ = _deploy(tmp_path, {"contracts/orders.yaml": ORDERS})
    assert "ODCS resolved no physical bindings" in {
        i.title for i in source.report.infos
    }


def test_a_source_that_cannot_start_is_one_failure(tmp_path, monkeypatch):
    config = pytest.importorskip("datahub.ingestion.source.odcs.odcs_config")

    def refuse(**_):
        raise ValueError("bad config")

    monkeypatch.setattr(config, "ODCSSourceConfig", refuse)
    source, mcps = _deploy(tmp_path, {"contracts/orders.yaml": ORDERS})
    (failure,) = [
        f for f in source.report.failures if f.title == "Data contracts not published"
    ]
    assert "bad config" in failure.message
    assert list(failure.context) == ["contracts/orders.yaml"]
    assert "urn:li:dataPlatform:odcs" not in mcps


def test_a_source_that_cannot_start_still_says_why_ctx_held_a_contract_back(
    tmp_path, monkeypatch
):
    """ctx refuses some contracts before the source runs (here an env DataHub doesn't have). Those reasons are
    reported even when the source then fails to start."""
    config = pytest.importorskip("datahub.ingestion.source.odcs.odcs_config")

    def refuse(**_):
        raise ValueError("bad config")

    monkeypatch.setattr(config, "ODCSSourceConfig", refuse)
    source, _ = _deploy(
        tmp_path,
        {
            "contracts/orders.yaml": _on_glue(ORDERS, ("glue", "dev", "sales_dev")),
            "contracts/sales.yaml": ORDERS.replace("id: orders", "id: sales"),
        },
        {"contract_envs": {"dev": "DEVELOPMENT"}},
    )
    failures = _failures(source)
    assert failures["Data contract not published"] == ["contracts/orders.yaml"]
    why = next(
        f.message
        for f in source.report.failures
        if f.title == "Data contract not published"
    )
    assert "not an env DataHub has" in why
    assert "Data contracts not published" in failures


def test_the_sources_advice_to_turn_on_its_own_state_is_not_passed_on(
    tmp_path, monkeypatch
):
    """With its own stateful ingestion off, the source advises turning it on whenever it writes AI context. ctx
    keeps that state off and the source writes nothing that needs it, so the advice is not in the deploy report."""
    odcs_source = pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    from datahub_context import deploy as dp_module

    monkeypatch.setattr(
        odcs_source.ODCSSource, "_server_has_dataset_ai_context", lambda self: True
    )
    seen: list[str] = []
    original = odcs_source.ODCSSource._remove_dropped_terms

    def remove_dropped_terms(self):
        yield from original(self)
        seen.extend(i.title for i in self.report.infos)

    monkeypatch.setattr(
        odcs_source.ODCSSource, "_remove_dropped_terms", remove_dropped_terms
    )
    contract = ORDERS.replace("apiVersion: v3.1.0", "apiVersion: v3.2.0") + (
        "    context:\n      instructions: Count only paid orders.\n"
    )
    source, mcps = _deploy(tmp_path, {"contracts/orders.yaml": contract})
    assert not _failures(source)
    assert any(m["aspectName"] == "aiContext" for m in json.loads(mcps))
    (advice,) = dp_module.ODCS_SOURCE_STATE_ADVICE
    # The source gives the advice, under the title ctx leaves out.
    assert advice in seen
    assert advice not in {i.title for i in source.report.infos}


def test_the_source_writes_nothing_outside_its_logical_datasets_that_only_its_own_state_removes():
    """What ctx leaves out of the report, and SPEC §4.6, rest on this: nothing of a contract on its table but the
    logicalParent link, and no retention terms."""
    config = pytest.importorskip("datahub.ingestion.source.odcs.odcs_config")
    got = dp.odcs_source(
        lambda cfg, ctx: cfg, config.ODCSSourceConfig, "/nowhere", None
    )
    assert got.bind_to_physical_dataset is False
    assert got.emit_physical_data_contract is False
    assert not got.retention_glossary_terms


def test_an_odcs_source_too_old_to_map_servers_per_contract_publishes_no_contract(
    tmp_path, monkeypatch
):
    """An older source has one env per server name across contracts: one failure names the release ctx needs, and
    stale removal (skipped on a failure) keeps what earlier deploys published."""
    config = pytest.importorskip("datahub.ingestion.source.odcs.odcs_config")

    class OldServerMapping:
        model_fields = {"server": None, "env": None}

    monkeypatch.setattr(config, "ServerMapping", OldServerMapping)
    source, mcps = _deploy(tmp_path, {"contracts/orders.yaml": ORDERS})
    (failure,) = source.report.failures
    assert (failure.title, list(failure.context)) == (
        "Data contracts not published",
        ["contracts/orders.yaml"],
    )
    assert f"acryl-datahub {dp.ODCS_SOURCE_VERSION} or later" in failure.message
    assert "urn:li:dataPlatform:odcs" not in mcps


def test_without_datahubs_odcs_source_the_deploy_fails_rather_than_remove_contracts(
    tmp_path, monkeypatch
):
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    monkeypatch.setitem(sys.modules, "datahub.ingestion.source.odcs.odcs_source", None)
    source, _ = _deploy(tmp_path, {"contracts/orders.yaml": ORDERS})
    assert "Data contracts not published" in _failures(source)


@pytest.mark.parametrize(
    ("where", "about"),
    [
        ("contracts/orders.yaml: not a url", ("contracts/orders.yaml", "not a url")),
        (
            "domains/sales/contracts/orders.yaml: not a url",
            ("domains/sales/contracts/orders.yaml", "not a url"),
        ),
        (
            "file=contracts/orders.yaml urn=urn:li:corpuser:x",
            ("contracts/orders.yaml", "urn=urn:li:corpuser:x"),
        ),
        ("somewhere/else.yaml: nope", None),
    ],
)
def test_a_report_entry_is_listed_with_the_whole_path_it_names(where, about):
    paths = ["domains/sales/contracts/orders.yaml", "contracts/orders.yaml"]
    assert dp._contract_of(where, paths) == about


def _on_glue(contract: str, *servers: tuple[str, str, str]) -> str:
    """The contract with these (server, environment, database) Glue servers."""
    lines = ["servers:"]
    for server, environment, database in servers:
        lines += [
            f"  - server: {server}",
            "    type: glue",
            f"    environment: {environment}",
            '    account: "123456789012"',
            f"    database: {database}",
        ]
    return contract + "\n".join(lines) + "\n"


def _linked(mcps: str) -> list[str]:
    return sorted(
        m["entityUrn"]
        for m in json.loads(mcps)
        if m.get("aspectName") == "logicalParent"
    )


@pytest.mark.parametrize(
    ("target", "env"),
    [({}, "PROD"), ({"contract_envs": {"dev": "DEV", "prod": "PROD"}}, "DEV")],
    ids=["unset", "mapped"],
)
def test_contract_envs_links_a_server_under_the_env_its_environment_maps_to(
    tmp_path, target, env
):
    """DataHub's source names the table under PROD; contract_envs says the env each environment is ingested under."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    dev = _on_glue(ORDERS, ("glue", "dev", "sales_dev"))
    prod = _on_glue(
        ORDERS.replace("id: orders", "id: orders-prod"), ("glue", "prod", "sales")
    )
    source, mcps = _deploy(
        tmp_path,
        {"contracts/orders.yaml": dev, "contracts/orders-prod.yaml": prod},
        target,
    )
    assert not _failures(source)
    # One server name, dev in one contract and prod in the other: each is linked under its own env.
    assert _linked(mcps) == sorted(
        [
            f"urn:li:dataset:(urn:li:dataPlatform:glue,sales_dev.orders,{env})",
            "urn:li:dataset:(urn:li:dataPlatform:glue,sales.orders,PROD)",
        ]
    )


ENVS = "  odcs: 3.1.0\npublish:\n  targets:\n    - datahub:\n        contract_envs: {Dev: DEV}\n"
KAFKA = "  - server: events\n    type: kafka\n    environment: uat\n    host: kafka.example.com\n"
VARIABLE = "  - server: anywhere\n    type: ${PLATFORM}\n    environment: uat\n"


def _first(server: str, contract: str) -> str:
    """The contract with this server listed before the others."""
    return contract.replace("servers:\n", "servers:\n" + server, 1)


def _no_environment(contract: str) -> str:
    return "".join(
        line
        for line in contract.splitlines(keepends=True)
        if "environment:" not in line
    )


@pytest.mark.parametrize(
    ("servers", "rule", "named"),
    [
        # DataHub links the first server whose type it maps; a later server's environment does not matter.
        (
            _on_glue(CONTRACT, ("glue-dev", "dev", "a"), ("glue-uat", "uat", "b")),
            None,
            None,
        ),
        (
            _on_glue(CONTRACT, ("glue-uat", "uat", "b"), ("glue-dev", "dev", "a")),
            "ODC006",
            "glue-uat",
        ),
        # Kafka is never linked, so the Glue server after it is the one checked.
        (
            _first(KAFKA, _on_glue(CONTRACT, ("glue-uat", "uat", "b"))),
            "ODC006",
            "glue-uat",
        ),
        # A type DataHub cannot read stops the search, as in its source: no table is linked.
        (_first(VARIABLE, _on_glue(CONTRACT, ("glue-uat", "uat", "b"))), None, None),
        # The linked server with no environment is linked under PROD: a warning, not an error.
        (_no_environment(_on_glue(CONTRACT, ("glue", "dev", "a"))), "ODC007", "glue"),
    ],
    ids=[
        "second-server",
        "first-server",
        "after-kafka",
        "variable-type",
        "no-environment",
    ],
)
def test_contract_envs_checks_the_server_datahub_links(tmp_path, servers, rule, named):
    repo = _repo(tmp_path, ENVS)
    (tmp_path / "contracts" / "orders.yaml").write_text(servers)
    found = [
        f for f in standard.findings(Repo(tmp_path)) if f.rule in ("ODC006", "ODC007")
    ]
    if rule is None:
        assert found == []
        return
    (only,) = found
    assert (only.rule, only.path) == (rule, "contracts/orders.yaml")
    assert only.message.startswith(f"server {named}: ")
    assert only.level == ("error" if rule == "ODC006" else "warning")
    assert {"ODC006", "ODC007"} <= ruleset.resolve(repo.config()).active


def test_without_contract_envs_no_environment_is_checked(tmp_path):
    """ctx reads no env from servers[].environment unless contract_envs maps it."""
    _repo(tmp_path, "  odcs: 3.1.0\n")
    (tmp_path / "contracts" / "orders.yaml").write_text(
        _on_glue(CONTRACT, ("glue-uat", "uat", "b"))
    )
    assert not [
        f for f in standard.findings(Repo(tmp_path)) if f.rule in ("ODC006", "ODC007")
    ]


def test_ctx_knows_the_server_types_datahub_links():
    """ctx keeps its own copy, so ctx check runs without acryl-datahub; this keeps it equal to DataHub's."""
    config = pytest.importorskip("datahub.ingestion.source.odcs.odcs_config")
    assert model.SERVER_TYPES == frozenset(config.SERVER_TYPE_TO_PLATFORM)


GLUE_CATALOG = "https://glue.us-east-1.amazonaws.com/iceberg"
# An Iceberg server (ODCS v3.2) in uat, listed before a Glue server in dev, with these catalog fields.
ICEBERG_CATALOGS = {
    "variable-catalog-url": ("catalogUrl: ${CATALOG}", False),
    "variable-warehouse": (
        f"catalogUrl: {GLUE_CATALOG}\n    warehouse: ${{WH}}",
        False,
    ),
    "other-glue-catalog": (
        f"catalogUrl: {GLUE_CATALOG}\n    warehouse: '123456789012:s3tablescatalog/b'",
        False,
    ),
    "default-glue-catalog": (
        f"catalogUrl: {GLUE_CATALOG}\n    warehouse: '123456789012'",
        True,
    ),
    "other-catalog": ("catalogUrl: https://catalog.example.com/iceberg", True),
}


def _iceberg_first(catalog: str) -> str:
    lake = (
        "  - server: lake\n    type: iceberg\n    environment: uat\n    catalog: c\n"
        f"    {catalog}\n    namespace: ns\n"
    )
    return _first(lake, _on_glue(ORDERS, ("glue-dev", "dev", "a"))).replace(
        "apiVersion: v3.1.0", "apiVersion: v3.2.0"
    )


@pytest.mark.parametrize(
    ("catalog", "linked"), ICEBERG_CATALOGS.values(), ids=ICEBERG_CATALOGS.keys()
)
def test_an_iceberg_server_datahub_refuses_stops_the_search(tmp_path, catalog, linked):
    """DataHub's source refuses an Iceberg server whose catalog it cannot place, and links nothing, so its
    environment holds nothing back. One it accepts is the linked server, and its environment is checked."""
    _repo(tmp_path, ENVS.replace("odcs: 3.1.0", "odcs: 3.2.0"))
    (tmp_path / "contracts" / "orders.yaml").write_text(_iceberg_first(catalog))
    found = [
        f.rule for f in standard.findings(Repo(tmp_path)) if f.rule.startswith("ODC")
    ]
    assert found == (["ODC006"] if linked else [])
    held = ["contract in contracts/orders.yaml (ctx check: ODC006)"] if linked else []
    assert _published(Repo(tmp_path))[1] == held


@pytest.mark.parametrize(
    "contract",
    [
        _on_glue(CONTRACT, ("glue-uat", "uat", "b"), ("glue-dev", "dev", "a")),
        _first(KAFKA, _on_glue(CONTRACT, ("glue-uat", "uat", "b"))),
        _first(VARIABLE, _on_glue(CONTRACT, ("glue-uat", "uat", "b"))),
        *(_iceberg_first(catalog) for catalog, _ in ICEBERG_CATALOGS.values()),
    ],
    ids=["glue", "after-kafka", "variable-type", *ICEBERG_CATALOGS.keys()],
)
def test_ctx_picks_the_server_datahubs_source_links(tmp_path, contract):
    """ctx checks the server DataHub's source links, so the two must pick the same one."""
    mapper = pytest.importorskip("datahub.ingestion.source.odcs.odcs_mapper")
    from datahub.ingestion.source.odcs.odcs_config import ODCSSourceConfig
    from datahub.ingestion.source.odcs.odcs_models import ODCSContract

    doc = model.load(contract)  # as ctx and the source read it
    config = ODCSSourceConfig(path=str(tmp_path))
    resolved, _ = mapper._resolve_server(ODCSContract.model_validate(doc), config)
    ours = model.linked_server(doc)
    assert (ours or {}).get("server") == (resolved.server.server if resolved else None)


@pytest.mark.parametrize(
    ("value", "problem"),
    [
        ({"dev": "DEV", "prod": "prod"}, None),
        (["dev"], "must map each servers[].environment"),
        ({}, "must map each servers[].environment"),
        ({"dev": 1}, "contract_envs.dev: must be a DataHub env"),
        (
            {"dev": "DEVELOPMENT"},
            "contract_envs.dev: 'DEVELOPMENT' is not an env DataHub has",
        ),
    ],
)
def test_contract_envs_is_checked(value, problem):
    if problem and "DataHub has" in problem:
        pytest.importorskip("datahub.emitter.mce_builder")
    got = contract_envs.problems({"contract_envs": value})
    if problem is None:
        assert got == []
    else:
        assert len(got) == 1 and problem in got[0]


def test_contract_envs_keys_that_differ_only_in_case_are_reported():
    """Environments match without regard to case, so `Dev: DEV` and `dev: PROD` would map one environment two ways."""
    got = contract_envs.problems({"contract_envs": {"Dev": "DEV", "dev": "PROD"}})
    assert got == [
        "publish.targets.datahub.contract_envs.dev: the same environment as Dev (case is ignored); keep one"
    ]


@pytest.mark.parametrize("servers", ["5", "true", "{glue: {environment: dev}}"])
def test_servers_that_are_not_a_list_are_odc003_not_a_crash(tmp_path, servers):
    """With contract_envs set, ODC006 reads each contract's servers; a contract whose servers are not a list is
    reported by its schema (ODC003), not a crash of ctx check."""
    _repo(
        tmp_path,
        "  odcs: 3.1.0\npublish:\n  targets:\n    - datahub:\n        contract_envs: {dev: DEV}\n",
    )
    (tmp_path / "contracts" / "orders.yaml").write_text(
        CONTRACT + f"servers: {servers}\n"
    )
    rules = {r for _, r in _odc(Repo(tmp_path))}
    assert "ODC003" in rules and "ODC006" not in rules


def test_an_env_datahub_does_not_have_fails_the_contract_at_deploy(tmp_path):
    """ctx check names it (DPL002) only where acryl-datahub is installed; the deploy, which needs it, refuses the
    contract rather than linking its table under PROD."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    source, _ = _deploy(
        tmp_path,
        {"contracts/orders.yaml": _on_glue(ORDERS, ("glue", "dev", "sales_dev"))},
        {"contract_envs": {"dev": "DEVELOPMENT"}},
    )
    assert _failures(source)["Data contract not published"] == ["contracts/orders.yaml"]


def test_servers_that_share_a_name_link_the_table_under_the_linked_servers_env(
    tmp_path,
):
    """ODCS lets two servers of one contract share a name. Only the server DataHub links gets an env, so the Kafka
    server's prod does not move the dev Glue table it shares a name with under PROD."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    kafka = "  - server: main\n    type: kafka\n    environment: prod\n    host: kafka.example.com\n"
    contract = _first(kafka, _on_glue(ORDERS, ("main", "dev", "sales_dev")))
    source, mcps = _deploy(
        tmp_path,
        {"contracts/orders.yaml": contract},
        {"contract_envs": {"dev": "DEV", "prod": "PROD"}},
    )
    assert not _failures(source)
    assert _linked(mcps) == [
        "urn:li:dataset:(urn:li:dataPlatform:glue,sales_dev.orders,DEV)"
    ]


def test_the_contracts_source_runs_beside_the_pipelines_checkpoint():
    """A deploy to a DataHub (not a file) has a graph and a pipeline name, so DataHub's odcs source would turn on
    its own stateful ingestion and register a second checkpointer, which fails the whole deploy."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    from unittest.mock import MagicMock

    from datahub.ingestion.api.common import PipelineContext
    from datahub.ingestion.graph.client import DataHubGraph
    from datahub.ingestion.source.odcs.odcs_config import ODCSSourceConfig
    from datahub.ingestion.source.odcs.odcs_source import ODCSSource
    from datahub.ingestion.source.state_provider.datahub_ingestion_checkpointing_provider import (
        DatahubIngestionCheckpointingProvider,
    )

    ctx = PipelineContext(
        run_id="deploy",
        pipeline_name="ctx-example-org-analytics",
        graph=MagicMock(spec=DataHubGraph),
    )
    ctx.register_checkpointer(DatahubIngestionCheckpointingProvider.create({}, ctx))
    source = dp.odcs_source(ODCSSource, ODCSSourceConfig, ".", ctx)
    assert getattr(source, "ingestion_checkpointing_state_provider", None) is None
    # It shares the pipeline's DataHub connection, for its table, owner, term and data product lookups.
    assert source.ctx.graph is ctx.graph


def test_ctx_checks_summary_counts_the_contracts_it_read(tmp_path):
    """A repo of contracts alone does not read as empty: the summary counts them as it counts metrics and skills."""
    from click.testing import CliRunner

    from datahub_context.cli import main

    _repo(tmp_path, "  odcs: 3.1.0\n")
    (tmp_path / "contracts" / "orders.yaml").write_text(CONTRACT)
    text = CliRunner().invoke(main, ["check", "-C", str(tmp_path)]).output
    assert "1 data contract," in text
    data = json.loads(
        CliRunner().invoke(main, ["check", "-C", str(tmp_path), "--json"]).output
    )
    assert data["summary"]["contracts"] == 1
    # A run scoped to other files counts none: it checked none.
    (tmp_path / "guide.md").write_text("# Guide\n")
    scoped = (
        CliRunner()
        .invoke(main, ["check", "-C", str(tmp_path), "guide.md", "--json"])
        .output
    )
    assert json.loads(scoped)["summary"]["contracts"] == 0
    scoped = (
        CliRunner()
        .invoke(main, ["check", "-C", str(tmp_path), "contracts/orders.yaml", "--json"])
        .output
    )
    assert json.loads(scoped)["summary"]["contracts"] == 1
    (tmp_path / "ctx.yaml").write_text("profile:\n  okf: '0.2'\n")
    assert (
        "data contract"
        not in CliRunner().invoke(main, ["check", "-C", str(tmp_path)]).output
    )


def _published(repo: Repo) -> tuple[list[str], list[str]]:
    """(the contracts ctx deploy would hand to DataHub's source, what it holds back and why)."""
    unresolved: list[str] = []
    at = ir.Resolve(
        platform="datahub",
        owner_repo="example-org/analytics",
        domains={},
        link=lambda p: [],
        domain=lambda d: None,
        table=lambda fqn: None,
        owners=lambda v: [],
        terms=lambda v: [],
        page_tables=lambda fm: [],
        pages=lambda: [],
        document=lambda page: "",
        owners_written=lambda path, v: None,
        unresolved=unresolved.append,
    )
    nodes = standard.implementation("odcs").nodes(repo, at)
    return sorted({n.fields["path"] for n in nodes}), unresolved


ORDERS_ON_UAT = _on_glue(ORDERS, ("glue-uat", "uat", "b"))
# A rules block runs nothing without `extends` or `select`.
EXTENDS = "rules:\n  extends: recommended-2026.11\n"


def _reported(repo: Repo, rule: str) -> list[str]:
    """The level of each finding of this rule that ctx check reports, after `rules:`."""
    rules, _ = ruleset.resolve_or_default(repo.config())
    return [
        f.level for f in ruleset.apply(standard.findings(repo), rules) if f.rule == rule
    ]


@pytest.mark.parametrize(
    ("rules", "reported", "held"),
    [
        ("", ["error"], ["contract in contracts/orders.yaml (ctx check: ODC006)"]),
        (EXTENDS + "  ignore: [ODC006]\n", [], []),
        (EXTENDS + "  severity: {ODC006: warning}\n", ["warning"], []),
    ],
    ids=["error", "ignored", "warning"],
)
def test_odc006_holds_a_contract_back_only_while_it_runs_as_an_error(
    tmp_path, rules, reported, held
):
    """A team that turns ODC006 off, or down to a warning, has chosen to link the table under PROD."""
    _repo(tmp_path, ENVS + rules)
    (tmp_path / "contracts" / "orders.yaml").write_text(ORDERS_ON_UAT)
    assert _reported(Repo(tmp_path), "ODC006") == reported
    published, unresolved = _published(Repo(tmp_path))
    assert unresolved == held
    assert published == ([] if held else ["contracts/orders.yaml"])


def test_odc007_never_holds_a_contract_back(tmp_path):
    _repo(tmp_path, ENVS)
    (tmp_path / "contracts" / "orders.yaml").write_text(
        _no_environment(_on_glue(ORDERS, ("glue", "dev", "a")))
    )
    assert _published(Repo(tmp_path)) == (["contracts/orders.yaml"], [])


def test_an_ignored_schema_error_still_holds_a_contract_back(tmp_path):
    """DataHub's source refuses a contract that breaks its schema, so ignoring ODC003 cannot publish it."""
    _repo(tmp_path, "  odcs: 3.1.0\n" + EXTENDS + "  ignore: [ODC003]\n")
    (tmp_path / "contracts" / "orders.yaml").write_text(
        ORDERS + "unknownTopLevelKey: 1\n"
    )
    assert _reported(Repo(tmp_path), "ODC003") == []
    assert _published(Repo(tmp_path)) == (
        [],
        ["contract in contracts/orders.yaml (ctx check: ODC003)"],
    )


def test_contract_ids_that_differ_only_in_the_spaces_around_them_are_one_id(tmp_path):
    """DataHub's source matches a contract's server mappings by its id with the spaces around it ignored, so two
    such contracts would share their mappings."""
    _repo(tmp_path, "  odcs: 3.1.0\n")
    (tmp_path / "contracts" / "orders.yaml").write_text(CONTRACT)
    (tmp_path / "contracts" / "spaced.yaml").write_text(
        CONTRACT.replace("id: orders", 'id: " orders "')
    )
    found = [f for f in standard.findings(Repo(tmp_path)) if f.rule == "ODC004"]
    assert [f.path for f in found] == ["contracts/spaced.yaml"]


def test_a_domain_whose_folder_is_named_contracts_is_read_under_it():
    layout = Layout(domains={"contracts": "domains/contracts"})
    assert layout.under("domains/contracts/contracts/x.yaml", "contracts") == (
        True,
        "contracts",
    )
    assert Layout().under("domains/contracts/contracts/x.yaml", "contracts") == (
        True,
        "contracts",
    )
    assert Layout().under("guides/contracts/x.yaml", "contracts") == (False, None)


@pytest.mark.parametrize(
    ("broken", "rule"),
    [
        (
            lambda text: text.replace(
                "apiVersion: v3.1.0", "apiVersion: v3.1.0\nnot_a_field: 1"
            ),
            "ODC003",
        ),
        (
            lambda text: text.replace("apiVersion: v3.1.0", "apiVersion: v9.0.0"),
            "ODC002",
        ),
        (lambda text: "- not a contract\n", "ODC001"),
    ],
)
def test_a_contract_ctx_check_holds_back_keeps_what_earlier_deploys_published(
    tmp_path, broken, rule
):
    """Held back, its logical dataset, assertions and data contract are not written this run, but an earlier deploy's
    state holds them: without a failure, stale removal would soft-delete them. The failure names the contract and
    the rule, and stale removal is skipped, so they stay until the contract passes again."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    repo = _Stateful(tmp_path, {"contracts/orders.yaml": _classified()})
    _, removed = repo.deploy("first")
    assert removed == []
    repo.commit({"contracts/orders.yaml": broken(_classified())})
    source, removed = repo.deploy("second")
    assert _failures(source)["Data contract not published"] == ["contracts/orders.yaml"]
    (failure,) = [
        f for f in source.report.failures if f.title == "Data contract not published"
    ]
    assert f"ctx check holds it back ({rule})" in failure.message
    assert removed == []


def test_a_contract_held_back_before_it_was_ever_published_is_a_failure_too(tmp_path):
    """ctx deploy cannot tell whether an earlier deploy published it, so it keeps whatever might be there."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    source, mcps = _deploy(
        tmp_path,
        {
            "contracts/orders.yaml": ORDERS.replace(
                "apiVersion: v3.1.0", "apiVersion: v9.0.0"
            )
        },
    )
    assert _failures(source)["Data contract not published"] == ["contracts/orders.yaml"]
    assert "urn:li:dataPlatform:odcs" not in mcps


def test_a_published_contract_moved_to_a_folder_ctx_does_not_read_keeps_what_was_published(
    tmp_path,
):
    """Moved into a team folder ctx.yaml does not declare, the file is ODC005: not read, so not in the plan. While
    ODC005 runs as an error it is held, a failure naming it, so stale removal keeps what the contract published."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    repo = _Stateful(tmp_path, {"contracts/orders.yaml": _classified()})
    _, removed = repo.deploy("first")
    assert removed == []
    moved = "domains/ads/teamx/contracts/orders.yaml"
    (repo.root / moved).parent.mkdir(parents=True)
    repo.commit({"contracts/orders.yaml": None, moved: _classified()})
    source, removed = repo.deploy("second")
    assert _failures(source)["Data contract not published"] == [moved]
    (failure,) = [
        f for f in source.report.failures if f.title == "Data contract not published"
    ]
    assert "ctx check holds it back (ODC005)" in failure.message
    assert removed == []


def _contract_urns(mcps: str) -> set[str]:
    return {
        m["entityUrn"]
        for m in json.loads(mcps)
        if m.get("aspectName") == "dataContractProperties"
    }


def _assertion_urns(mcps: str) -> set[str]:
    return {
        m["entityUrn"] for m in json.loads(mcps) if m.get("entityType") == "assertion"
    }


@pytest.mark.parametrize(
    ("value", "problem"),
    [
        (None, False),
        ("repo", False),
        ("id", False),
        (" ID ", False),
        ("ids", True),
        ("plain", True),
        (True, True),
        (["repo"], True),
    ],
)
def test_contract_urns_is_checked(value, problem):
    got = contract_urns.problems({"contract_urns": value})
    assert bool(got) is problem
    if problem:
        assert got[0].startswith("publish.targets.datahub.contract_urns: must be repo")


@pytest.mark.parametrize(
    ("target", "urn"),
    [
        ({}, "urn:li:dataContract:example-org/analytics/orders/orders"),
        (
            {"contract_urns": "repo"},
            "urn:li:dataContract:example-org/analytics/orders/orders",
        ),
        ({"contract_urns": "id"}, "urn:li:dataContract:orders/orders"),
    ],
)
def test_a_data_contracts_urn_is_its_id_and_schema_entry_never_its_dataset(
    tmp_path, target, urn
):
    """So a deprecated contract and its replacement can govern one table; under `repo` the URN also names the repo."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    source, mcps = _deploy(tmp_path, {"contracts/orders.yaml": ORDERS}, target)
    assert not source.report.failures
    assert _contract_urns(mcps) == {urn}


def test_a_contract_id_that_changes_key_is_written_anew_and_its_assertions_keep_their_urns(
    tmp_path,
):
    """A repo deployed before contract_urns (dataset-keyed) or one switching between repo and id: the next deploy
    writes the data contract under its new URN and stale removal soft-deletes the old one, which can be restored.
    The assertions, and so their run history, keep their URNs."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    repo = _Stateful(tmp_path, {"contracts/orders.yaml": _classified()})
    first, removed = repo.deploy("first")
    assert not first.report.failures and removed == []
    second, removed = repo.deploy("second", target={"contract_urns": "id"})
    assert not second.report.failures
    assert removed == ["urn:li:dataContract:example-org/analytics/orders/orders"]
    before = (tmp_path / "first.json").read_text()
    after = (tmp_path / "second.json").read_text()
    assert _contract_urns(after) == {"urn:li:dataContract:orders/orders"}
    assert _assertion_urns(after) and _assertion_urns(after) == _assertion_urns(before)


def test_a_data_contract_the_source_cannot_write_holds_the_contract_back(
    tmp_path, monkeypatch
):
    """Its dataset and assertions are written, its data contract not (a URN over DataHub's limit, an empty part, an
    error building it). Were the deploy to go on, stale removal would soft-delete the data contract an earlier deploy
    wrote. The contract is held back instead, a failure that names it, so what was published stays."""
    odcs_source = pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    repo = _Stateful(tmp_path, {"contracts/orders.yaml": _classified()})
    _, removed = repo.deploy("first")
    assert removed == []

    def cannot_build(self, *args, **kwargs):
        raise RuntimeError("no")
        yield  # pragma: no cover - a generator, as the source's is

    monkeypatch.setattr(odcs_source.ODCSSource, "_emit_data_contract", cannot_build)
    source, removed = repo.deploy("second")
    assert "Could not write an ODCS data contract" in {
        w.title for w in source.report.warnings
    }
    assert _failures(source)["Data contract not published"] == ["contracts/orders.yaml"]
    (failure,) = [
        f for f in source.report.failures if f.title == "Data contract not published"
    ]
    assert "Could not write an ODCS data contract" in failure.message
    assert not [u for u in removed if u.startswith("urn:li:dataContract:")]


def test_the_source_keys_data_contracts_on_the_id_after_the_prefix_ctx_gives():
    config = pytest.importorskip("datahub.ingestion.source.odcs.odcs_config")
    got = dp.odcs_source(
        lambda cfg, ctx: cfg,
        config.ODCSSourceConfig,
        "/nowhere",
        None,
        (),
        "example-org/analytics",
    )
    assert got.data_contract_urn is config.DataContractUrnMode.ID
    assert got.data_contract_urn_prefix == "example-org/analytics"
    plain = dp.odcs_source(
        lambda cfg, ctx: cfg, config.ODCSSourceConfig, "/nowhere", None
    )
    assert plain.data_contract_urn is config.DataContractUrnMode.ID
    assert plain.data_contract_urn_prefix is None


def _entries(*entries: str) -> str:
    return CONTRACT + "schema:\n" + "".join(entries)


@pytest.mark.parametrize(
    ("entries", "says"),
    [
        (["  - name: a\n", "  - name: b\n"], []),
        (["  - name: a\n    id: x\n", "  - name: b\n    id: y\n"], []),
        # DataHub keeps spaces in a dataset's name, so these are two datasets with two data contracts.
        (["  - name: a\n    id: x\n", "  - name: ' a '\n    id: y\n"], []),
        (
            ["  - name: a\n", "  - name: a\n"],
            ["'a' and 'a', which DataHub writes as one dataset"],
        ),
        (
            ["  - name: a\n    id: x\n", "  - name: a\n    id: y\n"],
            ["which DataHub writes as one dataset"],
        ),
        # DataHub percent-encodes `,` in a dataset's name, so `a,b` and `a%2Cb` are one dataset.
        (
            ["  - name: a,b\n    id: x\n", "  - name: a%2Cb\n    id: y\n"],
            ["which DataHub writes as one dataset"],
        ),
        (
            [
                "  - name: ''\n    id: x\n",
                "  - name: ''\n    id: y\n",
                "  - name: anchor\n    id: z\n",
            ],
            ["'' and '', which DataHub writes as one dataset"],
        ),
        (
            ["  - name: a\n    id: x\n", "  - name: b\n    id: x\n"],
            ["data contract key x"],
        ),
        # One entry's id is the other's name: two datasets and one data contract.
        (
            ["  - name: a\n    id: stable\n", "  - name: stable\n"],
            ["data contract key stable"],
        ),
        # Entry 2 shares entry 0's dataset and entry 1's data contract: both are reported.
        (
            [
                "  - name: a\n    id: x\n",
                "  - name: b\n    id: y\n",
                "  - name: a\n    id: y\n",
            ],
            [
                "entries 0 and 2 have the names",
                "entries 1 and 2 both have the data contract key y",
            ],
        ),
    ],
)
def test_schema_entries_datahub_would_write_as_one_are_odc008(tmp_path, entries, says):
    _repo(tmp_path, "  odcs: 3.1.0\n")
    (tmp_path / "contracts" / "orders.yaml").write_text(_entries(*entries))
    found = standard.findings(Repo(tmp_path))
    assert not [f for f in found if f.rule == "ODC003"]
    got = [f for f in found if f.rule == "ODC008"]
    assert all(f.level == "error" for f in got)
    assert len(got) == len(says) and all(
        want in f.message for want, f in zip(says, got, strict=True)
    )


@pytest.mark.parametrize(
    "rules", ["", "rules:\n  extends: recommended-2026.11\n  ignore: [ODC008]\n"]
)
def test_a_contract_with_odc008_is_never_published(tmp_path, rules):
    """Held back whatever `rules:` says, as ODC004 is: one entry's data contract would replace the other's."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    text = _entries(
        "  - name: a\n    id: stable\n    properties:\n      - name: x\n        logicalType: string\n",
        "  - name: stable\n    properties:\n      - name: y\n        logicalType: string\n",
    )
    source, mcps = _deploy(tmp_path, {"contracts/orders.yaml": text}, ctx_yaml=rules)
    assert "urn:li:dataPlatform:odcs" not in mcps and not _contract_urns(mcps)
    assert _failures(source)["Data contract not published"] == ["contracts/orders.yaml"]


def test_a_published_contract_that_gains_an_odc008_entry_keeps_what_it_published(
    tmp_path,
):
    """An entry added whose data contract key repeats another's: the contract is held back, a failure naming ODC008,
    so stale removal keeps the dataset, assertions and data contract the earlier deploy wrote."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    entry = "  - name: a\n    id: stable\n    properties:\n      - name: x\n        logicalType: string\n"
    repo = _Stateful(tmp_path, {"contracts/orders.yaml": _entries(entry)})
    first, removed = repo.deploy("first")
    assert not first.report.failures and removed == []
    assert _contract_urns((tmp_path / "first.json").read_text())
    colliding = "  - name: stable\n    properties:\n      - name: y\n        logicalType: string\n"
    repo.commit({"contracts/orders.yaml": _entries(entry, colliding)})
    source, removed = repo.deploy("second")
    (failure,) = [
        f for f in source.report.failures if f.title == "Data contract not published"
    ]
    assert "ctx check holds it back (ODC008)" in failure.message
    assert removed == []


def test_a_repo_deployed_with_dataset_keyed_data_contracts_is_renamed_on_its_next_deploy(
    tmp_path, monkeypatch
):
    """Before contract_urns, ctx deploy left the source's default: data contracts named after the logical dataset.
    The next deploy writes them under the id and stale removal soft-deletes the old ones; assertions keep their URNs."""
    pytest.importorskip("datahub.ingestion.source.odcs.odcs_source")
    real = dp.odcs_source

    def as_before(
        source_cls, config_cls, path, ctx, server_overrides=(), contract_urn_prefix=None
    ):
        return source_cls(
            config_cls(
                path=path,
                strict_validation=True,
                stateful_ingestion={"enabled": False},
                server_overrides=list(server_overrides),
            ),
            ctx,
        )

    repo = _Stateful(tmp_path, {"contracts/orders.yaml": _classified()})
    monkeypatch.setattr(dp, "odcs_source", as_before)
    _, removed = repo.deploy("first")
    assert removed == []
    (old,) = _contract_urns((tmp_path / "first.json").read_text())
    assert "/" not in old.removeprefix("urn:li:dataContract:")
    monkeypatch.setattr(dp, "odcs_source", real)
    source, removed = repo.deploy("second")
    assert not source.report.failures
    assert removed == [old]
    after = (tmp_path / "second.json").read_text()
    assert _contract_urns(after) == {
        "urn:li:dataContract:example-org/analytics/orders/orders"
    }
    assert _assertion_urns(after) == _assertion_urns(
        (tmp_path / "first.json").read_text()
    )
