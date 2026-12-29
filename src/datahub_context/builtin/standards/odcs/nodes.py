# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""ODCS contracts as nodes: each `schema[]` entry of a contract is a logical Dataset on DataHub's `odcs` platform,
named `<contract id>.<schema name>` (the name DataHub's `odcs` source gives it). Its fields are the contract's file:
the DataHub target hands each contract to that source, which builds the logical dataset, its schema, assertions and
data contract, so DataHub keeps the one ODCS mapping. A contract `ctx check` reports an error on is not published:
always for ODC001-ODC004 and ODC008 (DataHub could not read it, or two contracts or schema entries would write one
dataset or data contract), and for any other
rule only while the repo's `rules:` runs it as an error."""

from typing import Any

from datahub_context import ruleset
from datahub_context.ir import Node, Origin, Resolve
from datahub_context.lint import Finding
from datahub_context.pages import Repo
from datahub_context.standard import ODCS

PLATFORM = "odcs"
# The rules whose error holds a contract back whatever `rules:` says: DataHub's source would skip the contract, or
# two contracts or schema entries would write over one dataset or data contract.
ALWAYS_HELD = frozenset({"ODC001", "ODC002", "ODC003", "ODC004", "ODC008"})


# The characters DataHub percent-encodes in a dataset's name (its `UrnEncoder.RESERVED_CHARS`); a test keeps the
# two equal.
URN_RESERVED = {",": "%2C", "(": "%28", ")": "%29", "\u241f": "%E2%90%9F"}


def dataset_urn(contract_id: str, schema: str) -> str:
    """As DataHub's `odcs` source names it with its default template and env."""
    name = "".join(URN_RESERVED.get(c, c) for c in f"{contract_id}.{schema}")
    return f"urn:li:dataset:(urn:li:dataPlatform:{PLATFORM},{name},PROD)"


def nodes(
    repo: Repo,
    at: Resolve,
    contracts: list[tuple[str, dict[str, Any] | None, list[Finding]]],
    unread: list[Finding] | None = None,
) -> list[Node]:
    """The logical datasets of each contract ctx check passes. A contract it holds back is noted unresolved and
    held (`at.held`), and so is a file in a `contracts/` folder ctx does not read (`unread`, ODC005) while that
    rule runs as an error: an earlier deploy may have published it from a folder ctx reads, before it moved."""
    out = []
    layout = repo.layout()
    rules, _ = ruleset.resolve_or_default(repo.config())
    for f in ruleset.apply(list(unread or []), rules):
        if f.level == "error":
            at.unresolved(f"contract in {f.path} (ctx check: {f.rule})")
            if at.held is not None:
                at.held(repo.prefix + f.path, [f.rule])
    for path, doc, found in contracts:
        errors = sorted(
            {f.rule for f in found if f.level == "error" and f.rule in ALWAYS_HELD}
            | {f.rule for f in ruleset.apply(found, rules) if f.level == "error"}
        )
        if doc is None or errors:
            at.unresolved(
                f"contract in {path} (ctx check: {', '.join(errors) or 'ODC001'})"
            )
            if at.held is not None:
                at.held(repo.prefix + path, errors or ["ODC001"])
            continue
        cid = str(doc.get("id") or "")
        domain = layout.domain_at(path)
        for entry in doc.get("schema") or []:
            if not isinstance(entry, dict) or not entry.get("name"):
                continue
            out.append(
                Node(
                    "dataset",
                    dataset_urn(cid, str(entry["name"])),
                    f"contract:{cid}",
                    # The file, from the git repo root, and the schema entry this dataset is.
                    {"path": repo.prefix + path, "schema": str(entry["name"])},
                    Origin(ODCS.name, path, domain),
                )
            )
    return out
