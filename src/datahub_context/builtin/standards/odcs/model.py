# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""An ODCS contract as DataHub's `odcs` ingestion source reads it, so a contract `ctx check` passes is one
`ctx deploy` publishes: the same YAML reading, the same supported versions, the same JSON Schema for each.

The schemas in `schemas/` are the ODCS v3 JSON Schemas from the Bitol project
(github.com/bitol-io/open-data-contract-standard, Apache 2.0), as DataHub's source ships them."""

import json
import re
from functools import cache
from importlib import resources
from typing import Any
from urllib.parse import urlparse

import yaml
from jsonschema import Draft202012Validator

from datahub_context.standard import ODCS

# Each supported apiVersion and the schema it validates against; v3.2 is an additive superset, so a version with
# no schema of its own uses it (as DataHub's source does).
SCHEMA_OF = {
    "3.0.0": "odcs-v3.0.2.json",
    "3.0.1": "odcs-v3.0.2.json",
    "3.0.2": "odcs-v3.0.2.json",
    "3.1.0": "odcs-v3.1.0.json",
    "3.2.0": "odcs-v3.2.0.json",
}


class _Loader(yaml.SafeLoader):
    """YAML whose implicit integers are plain decimals and whose dates stay strings, as DataHub's source reads a
    contract: an unquoted `0777` or `12:30` (a database name, an account id) stays what was written, and the schema
    types dates as strings."""


_Loader.yaml_implicit_resolvers = {
    first: [
        (tag, rx)
        for tag, rx in resolvers
        if tag not in ("tag:yaml.org,2002:int", "tag:yaml.org,2002:timestamp")
    ]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:int",
    re.compile(r"^[-+]?(?:0|[1-9][0-9]*)$"),
    list("-+0123456789"),
)


def load(text: str) -> Any:
    return yaml.load(text, Loader=_Loader)  # noqa: S506 - a SafeLoader subclass


def api_version(doc: dict[str, Any]) -> str:
    """The contract's ODCS version, without the `v` it is written with."""
    return str(doc.get("apiVersion") or "").lstrip("v")


# The `servers[].type` values DataHub's source maps to a platform (its `SERVER_TYPE_TO_PLATFORM`; a test keeps
# the two equal). A server of any other type (kafka, s3, api) is never linked to a table.
SERVER_TYPES = frozenset(
    {
        "bigquery",
        "databricks",
        "glue",
        "iceberg",
        "mysql",
        "oracle",
        "postgres",
        "postgresql",
        "redshift",
        "snowflake",
        "sqlserver",
        "trino",
    }
)


# How DataHub's source reads an Iceberg server's REST catalog: an AWS Glue endpoint, and a `warehouse` that is an
# account id, the account's default catalog (its `_GLUE_ENDPOINT_HOST` and `_AWS_ACCOUNT_ID`).
_GLUE_ENDPOINT_HOST = re.compile(r"^glue(-fips)?\.[a-z0-9-]+\.amazonaws\.com(\.cn)?$")
_AWS_ACCOUNT_ID = re.compile(r"^\d{12}$")


def _server_text(server: dict[str, Any], key: str) -> str:
    """A server field as the source reads it: YAML reads an unquoted account id as a number, which it takes as text."""
    value = server.get(key)
    return (
        str(value)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool)
        else ""
    )


def _url_host(url: str) -> str:
    try:
        return urlparse(url if "://" in url else f"//{url}").hostname or ""
    except ValueError:
        return ""  # a malformed URL is an unknown host, as in the source


def _refused(server: dict[str, Any], kind: str) -> bool:
    """Whether DataHub's source refuses the server, which stops its search: it cannot know the platform. That is a
    `${VAR}` in the type, or an Iceberg server whose catalog URL has one, or whose Glue catalog's `warehouse` has one
    or names a catalog other than the account's default."""
    if "${" in kind:
        return True
    if kind != "iceberg":
        return False
    catalog_url = _server_text(server, "catalogUrl")
    if "${" in catalog_url:
        return True
    if not _GLUE_ENDPOINT_HOST.match(_url_host(catalog_url)):
        return False
    warehouse = _server_text(server, "warehouse").strip()
    return "${" in warehouse or bool(warehouse and not _AWS_ACCOUNT_ID.match(warehouse))


def linked_server(doc: dict[str, Any]) -> dict[str, Any] | None:
    """The server whose table DataHub's source links the contract to: the first whose `type` it maps, or None.
    A server the source refuses (`_refused`) stops the search, as it does in the source, and nothing is linked."""
    listed = doc.get("servers")
    for server in listed if isinstance(listed, list) else []:
        if not isinstance(server, dict):
            continue
        kind = _server_text(server, "type").strip().lower()
        if _refused(server, kind):
            return None
        if kind in SERVER_TYPES:
            return server
    return None


@cache
def validator(version: str) -> Draft202012Validator:
    """The validator for a supported version (or for the newest, when the contract names none). A version
    without a schema here is a KeyError, never another version's schema."""
    name = SCHEMA_OF[version or ODCS.version]
    path = resources.files("datahub_context").joinpath(
        "builtin", "standards", "odcs", "schemas", name
    )
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))
