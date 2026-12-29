# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""The ODCS check, in a repo whose `profile` names `odcs`. Every YAML file under `contracts/` or
`domains/<d>/contracts/` is one ODCS v3 contract (ODC001) in a version DataHub reads (ODC002) that validates against
that version's schema (ODC003), no two contracts share an id (ODC004), and no two of a contract's `schema[]` entries
share a name or a data contract key (ODC008). A YAML file in any other `contracts/`
folder is reported rather than skipped (ODC005). Where ctx.yaml sets `contract_envs`, the server DataHub links has
an environment (ODC007) that it maps (ODC006)."""

from collections.abc import Mapping
from typing import Any

import yaml

from datahub_context import contract_envs
from datahub_context.builtin.standards.odcs import model
from datahub_context.builtin.standards.odcs import nodes as odcs_nodes
from datahub_context.ir import Node, Resolve
from datahub_context.lint import Finding
from datahub_context.pages import Layout, Repo
from datahub_context.standard import ODCS, Standard, applies, bundle_files


class Odcs(Standard):
    manifest = ODCS

    def check(
        self, repo: Repo, files: Mapping[str, str] | None = None
    ) -> list[Finding]:
        return [f for _, _, found in self.contracts(repo) for f in found] + self.unread(
            repo
        )

    def files(self, repo: Repo) -> list[str]:
        """As `Standard.files`, but a domain whose own folder has a `contracts` segment (`domains/contracts/`)
        still has its `contracts/` folder read: every `contracts` segment of the path is tried, not the first."""
        if not applies(self.manifest, repo):
            return []
        layout = repo.layout()
        return [
            p
            for p in bundle_files(repo)
            if p.endswith(self.manifest.suffixes)
            and any(_is_read_folder(layout, h) for h in _contract_heads(p))
        ]

    def unread(self, repo: Repo) -> list[Finding]:
        """A YAML file in a `contracts/` folder ctx does not read (ODC005): without the finding it would be neither
        checked nor published, and nothing would say so."""
        if not applies(self.manifest, repo):
            return []
        read = set(self.files(repo))
        candidates = [
            p
            for p in bundle_files(repo)
            if p.endswith(self.manifest.suffixes)
            and _contract_heads(p)
            and p not in read
        ]
        if not candidates:
            return []
        # A file ctx reads as something else (an eval under a `contracts/` folder) is not a stray contract.
        kind = repo.change_kind()
        layout = repo.layout()
        out = []
        for p in candidates:
            if kind(p) is not None:
                continue
            domain = layout.domain_at(p)
            home = layout.path_of(domain) if domain else ""
            # The `contracts/` folder's parent inside the domain's folder: the folder to move from or declare.
            folder = next(
                (h for h in _contract_heads(p) if home and h.startswith(home + "/")),
                None,
            )
            fix = (
                f"{folder} is not a domain in ctx.yaml. Move the file to {home}/contracts/, "
                f"or declare {folder} as a domain"
                if folder
                else "Move the file to contracts/ or a domain's contracts/ folder"
            ) + ("; if it is not a contract, add it to `exclude` in ctx.yaml")
            out.append(
                Finding(
                    p,
                    "error",
                    f"not read as a contract: ctx reads contracts/ and each domain's contracts/ folder. {fix}",
                    rule="ODC005",
                )
            )
        return out

    def nodes(self, repo: Repo, at: Resolve) -> list[Node]:
        return odcs_nodes.nodes(repo, at, self.contracts(repo), self.unread(repo))

    def contracts(
        self, repo: Repo
    ) -> list[tuple[str, dict[str, Any] | None, list[Finding]]]:
        """Each contract file: (path, the contract, or None when it does not parse, its findings)."""
        out: list[tuple[str, dict[str, Any] | None, list[Finding]]] = []
        homes: dict[str, str] = {}
        envs = contract_envs.mapping(contract_envs.datahub_target(repo.config()))
        for path in self.files(repo):
            found: list[Finding] = []
            out.append((path, None, found))
            try:
                doc = model.load(repo.read(path) or "")
            except yaml.YAMLError as e:
                found.append(
                    Finding(path, "error", f"not valid YAML: {e}", rule="ODC001")
                )
                continue
            if not isinstance(doc, dict):
                found.append(
                    Finding(
                        path,
                        "error",
                        "not an ODCS contract: the file is not a YAML mapping",
                        rule="ODC001",
                    )
                )
                continue
            out[-1] = (path, doc, found)
            version = model.api_version(doc)
            if version and version not in ODCS.supported:
                found.append(
                    Finding(
                        path,
                        "error",
                        f"apiVersion {doc.get('apiVersion')}: ctx and DataHub read ODCS "
                        f"{', '.join('v' + v for v in ODCS.supported)}",
                        rule="ODC002",
                    )
                )
                continue
            checked = version or ODCS.version
            for err in sorted(
                model.validator(version).iter_errors(doc),
                key=lambda x: [str(p) for p in x.absolute_path],
            ):
                where = "/".join(str(x) for x in err.absolute_path)
                found.append(
                    Finding(
                        path,
                        "error",
                        f"ODCS v{checked}: {where + ': ' if where else ''}{err.message}",
                        rule="ODC003",
                    )
                )
            # As DataHub's source matches a contract's server mappings: by its id, spaces around it ignored.
            cid = str(doc.get("id") or "").strip()
            if cid and cid in homes:
                found.append(
                    Finding(
                        path,
                        "error",
                        f"contract id {cid} is also {homes[cid]}'s; each contract needs its own",
                        rule="ODC004",
                    )
                )
            elif cid:
                homes[cid] = path
            found.extend(_shared_entries(path, doc))
            if envs is not None:
                found.extend(_linked_server_env(path, doc, envs))
        return out


def _shared_entries(path: str, doc: dict[str, Any]) -> list[Finding]:
    """Two `schema[]` entries DataHub's source would write as one (ODC008): one name, as DataHub encodes it in the
    dataset's URN, is one logical dataset (`<id>.<name>`), and one key (the entry's `id`, spaces around it ignored,
    else its `name`) one data contract. An entry whose `id` is another's `name` shares its key. A later entry is
    reported against the first entry it shares a dataset with, and the first it shares a key with when that is
    another entry; an entry whose name is not a string is ODC003's. Names are compared as DataHub writes them by
    default: a server that lowercases dataset URNs (DATAHUB_DATASET_URN_TO_LOWER) is not modelled."""
    schema = doc.get("schema")
    entries = (
        [e for e in schema if isinstance(e, dict)] if isinstance(schema, list) else []
    )
    out: list[Finding] = []
    datasets: dict[str, int] = {}
    keys: dict[str, int] = {}
    for n, entry in enumerate(entries):
        name = entry.get("name")
        if not isinstance(name, str):
            continue
        dataset = odcs_nodes.dataset_urn("", name)
        raw_id = entry.get("id")
        key = (raw_id.strip() if isinstance(raw_id, str) else "") or name.strip()
        twin = datasets.setdefault(dataset, n)
        if twin != n:
            out.append(
                Finding(
                    path,
                    "error",
                    f"schema entries {twin} and {n} have the names {entries[twin]['name']!r} and {name!r}, which "
                    "DataHub writes as one dataset; rename one",
                    rule="ODC008",
                )
            )
        # An empty key writes no data contract (DataHub's source warns and ctx deploy holds the contract back).
        other = keys.setdefault(key, n) if key else n
        if other not in (n, twin):
            out.append(
                Finding(
                    path,
                    "error",
                    f"schema entries {other} and {n} both have the data contract key {key} (an entry's id, else "
                    "its name), so DataHub would write their data contracts as one; give each entry its own id",
                    rule="ODC008",
                )
            )
    return out


def _linked_server_env(
    path: str, doc: dict[str, Any], envs: dict[str, str]
) -> list[Finding]:
    """With `contract_envs` set: the environment of the one server DataHub links. Its other servers are never
    linked, so their environments do not matter."""
    server = model.linked_server(doc)
    if server is None:
        return []
    name = server.get("server")
    environment = str(server.get("environment") or "").strip()
    if not environment:
        return [
            Finding(
                path,
                "warning",
                f"server {name}: DataHub links this server's table, and with no environment it links it under "
                "PROD; set `environment` so contract_envs maps it, or ignore ODC007 if PROD is right",
                rule="ODC007",
            )
        ]
    if environment.lower() in envs:
        return []
    return [
        Finding(
            path,
            "error",
            f"server {name}: environment {environment} is not in contract_envs in ctx.yaml, so "
            f"DataHub would link its table under PROD; add `{environment}: <DataHub env>` there",
            rule="ODC006",
        )
    ]


def _contract_heads(path: str) -> list[str]:
    """The folder above each `contracts` folder in `path`, outermost first ("" for the context root's)."""
    parts = path.split("/")[:-1]
    return ["/".join(parts[:i]) for i, part in enumerate(parts) if part == "contracts"]


def _is_read_folder(layout: Layout, head: str) -> bool:
    """Whether `<head>/contracts/` is a folder ctx reads contracts from: the context root's, or a domain's (one
    ctx.yaml declares, or `domains/<d>`, as `Layout.under` reads it)."""
    return (
        head == ""
        or head in layout.domains.values()
        or (head.startswith("domains/") and head.count("/") == 1)
    )
