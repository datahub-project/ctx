# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""Ossie's files as nodes: each semantic model under `semantic/` is a Semantic Model with its metrics, and each
page's inline `metric:` block is a Metric in its domain's model of page metrics. What DataHub needs beyond Ossie
comes from the DATAHUB extension, else from the page. A metric defined twice is read where it is first found."""

from typing import Any

from datahub_context.builtin.standards.ossie import model as ossie
from datahub_context.ir import (
    Node,
    Origin,
    Resolve,
    as_list,
    metric_urn,
    model_urn,
)
from datahub_context.pages import Repo
from datahub_context.standard import OSSIE
from datahub_context.tables import StaticResolver


def nodes(repo: Repo, at: Resolve) -> list[Node]:
    models: dict[str, Node] = {}
    metrics: dict[str, Node] = {}  # by ctx id

    def add_metric(
        mid: str,
        origin: Origin,
        model: str,
        m: dict[str, Any],
        upstream: list[str],
        owners: list[str],
        terms: list[str],
        description: str,
        title: str = "",
    ) -> None:
        if mid in metrics:
            return
        ext = ossie.extension(m, "metric")[0]
        if "owners" in ext:
            at.owners_written(origin.path, ext["owners"])
        path = origin.domain or "shared"
        fields = {
            "platform": at.platform,
            "path": path,
            "id": str(m["name"]),
            "semantic_model": model,
            # Ossie's name is an identifier; an inline metric shows as its page's title.
            "name": title or str(ext.get("display_name") or m["name"]),
            "description": str(m.get("description") or description),
            "expressions": [
                list(x) for x in ossie.expressions(m.get("expression") or {})
            ],
            "ai_context": ossie.ai_context(m.get("ai_context")),
            "upstream_datasets": sorted(
                set(as_list(ext.get("upstream_datasets")) or upstream)
            ),
            "owners": at.owners(ext["owners"]) if "owners" in ext else owners,
            "terms": at.terms(ext["glossary_terms"])
            if "glossary_terms" in ext
            else terms,
            "links": at.link(origin.path),
            "domain": models[model].fields.get("domain"),
        }
        metrics[mid] = Node(
            "metric", metric_urn(at.platform, path, str(m["name"])), mid, fields, origin
        )

    # Sources resolve to datasets through the dataset's DATAHUB extension (urn, or platform and env), else the
    # target's table template.
    for model in ossie.models(repo.files(), repo.read, repo.layout()):
        doc, path = model.doc, model.domain or "shared"
        if not doc.get("name") or ossie.extension(doc, "model")[1]:
            continue
        newer = ossie.newer_than_supported(doc)
        if newer:
            # Read with an older layout, a newer model could deploy with parts missing and no word of it.
            at.unresolved(
                f"semantic model {doc['name']} in {model.path}: declares Ossie {newer}, newer than this ctx knows"
                f" ({OSSIE.supported[-1]}); not deployed (upgrade datahub-context)"
            )
            continue
        mext = ossie.extension(doc, "model")[0]
        at.owners_written(model.path, mext.get("owners"))
        origin = Origin(OSSIE.name, model.path, model.domain)
        murn = model_urn(at.platform, path, str(doc["name"]))
        models[murn] = Node(
            "semanticModel",
            murn,
            _model_id(model.domain, str(doc["name"])),
            {
                "platform": at.platform,
                "path": path,
                "id": str(doc["name"]),
                "name": str(doc["name"]),
                "description": str(
                    doc.get("description")
                    or f"Semantic model in {at.owner_repo}/{model.path}"
                ),
                "definition": model.text,
                "links": at.link(model.path),
                "owners": at.owners(mext.get("owners")),
                "terms": at.terms(mext.get("glossary_terms")),
                "domain": at.domain(model.domain),
            },
            origin,
        )
        datasets = [d for d in doc.get("datasets") or [] if isinstance(d, dict)]
        urns: dict[str, str] = {}
        for d in datasets:
            dext = ossie.extension(d, "dataset")[0]
            source = str(d.get("source") or "")
            if dext.get("urn"):
                urns[str(d.get("name"))] = str(dext["urn"])
            elif dext.get("platform") and source:
                # The dataset's own platform, cased as that platform's connector does (or as ctx.yaml says, on the
                # repo's own warehouse).
                base = at.tables or StaticResolver(None)
                r = base.for_platform(
                    str(dext["platform"]), str(dext.get("env") or "PROD")
                ).resolve(source)
                if r.urn:
                    urns[str(d.get("name"))] = r.urn
                else:
                    at.unresolved(
                        f"dataset {d.get('name')} in {model.path}: source {r.why_not} (give the dataset's DATAHUB"
                        " extension a urn)"
                    )
            elif source:
                # The repo's warehouse (`sync.table_dataset_urn`); a name it cannot read says why, and which model
                # names it.
                r = at.tables.resolve(source) if at.tables else None
                if r and not r.urn and at.tables.template:
                    at.unresolved(
                        f"dataset {d.get('name')} in {model.path}: source {r.why_not} (give the dataset's"
                        " DATAHUB extension a urn, or a platform)"
                    )
                elif u := at.table(source):
                    urns[str(d.get("name"))] = u
        for m, scope in ossie.metrics_of(doc):
            if m.get("name") and ossie.unwritten(m):
                at.unresolved(
                    f"{ossie.metric_id(model.domain, str(m['name']))} (its expression is still "
                    f"{ossie.EXPRESSION_PLACEHOLDER}; ctx check: NEW001)"
                )
            elif m.get("name") and m.get("expression"):
                used = [scope] if scope else ossie.used_datasets(m, datasets)
                add_metric(
                    ossie.metric_id(model.domain, str(m["name"])),
                    origin,
                    murn,
                    m,
                    [
                        urns[str(d.get("name"))]
                        for d in used
                        if str(d.get("name")) in urns
                    ],
                    models[murn].fields["owners"],
                    models[murn].fields["terms"],
                    "",
                )

    # Inline metrics: the page's `metric:` block is one Ossie Metric; owners, terms and tables default to the page's.
    for page in at.pages():
        block = page.fm.get("metric")
        if not isinstance(block, dict):
            continue
        if (
            list(ossie.metric_validator(ossie.pinned(repo.config())).iter_errors(block))
            or ossie.extension(block, "metric")[1]
        ):
            at.unresolved(f"metric in {page.path} (ctx check: OSS003, OSS004)")
            continue
        if ossie.unwritten(block):
            at.unresolved(
                f"{ossie.metric_id(page.domain, str(block['name']))} (its expression is still "
                f"{ossie.EXPRESSION_PLACEHOLDER}; ctx check: NEW001)"
            )
            continue
        path = page.domain or "shared"
        # Its own id, so it never shares a URN with an Ossie model named for the domain.
        murn = model_urn(at.platform, path, f"{path}_pages")
        info = at.domains.get(path) or {}
        if murn not in models:
            models[murn] = Node(
                "semanticModel",
                murn,
                _model_id(page.domain, f"{path}_pages"),
                {
                    "platform": at.platform,
                    "path": path,
                    "id": f"{path}_pages",
                    "name": f"{info.get('name') or path} (defined on pages)",
                    "description": f"Metrics defined on pages in {at.owner_repo}"
                    + (
                        f", domain {info.get('name') or path}."
                        if path != "shared"
                        else "."
                    ),
                    "definition": None,
                    "links": [],
                    "owners": [],
                    "terms": [],
                    "domain": at.domain(page.domain),
                },
                Origin(OSSIE.name, page.path, page.domain),
            )
        add_metric(
            ossie.metric_id(page.domain, str(block["name"])),
            Origin(OSSIE.name, page.path, page.domain),
            murn,
            block,
            at.page_tables(page.fm),
            at.owners(page.fm.get("owners")),
            at.terms(page.fm.get("glossary_terms")),
            page.body.strip(),
            str(page.fm.get("title") or ""),
        )
    return [*models.values(), *metrics.values()]


def _model_id(domain: str | None, name: str) -> str:
    """A semantic model's id in the repo, shaped as a metric's (`ossie.metric_id`)."""
    return f"model:{domain}.{name}" if domain else f"model:{name}"
