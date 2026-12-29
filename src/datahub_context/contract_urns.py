# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""`contract_urns` on the datahub target in ctx.yaml: how widely a data contract's `id` is unique, which sets the URN
of the data contract DataHub keeps for each `schema[]` entry (SPEC.md 4.6). The URN comes from the contract's `id`
and the entry, never from the table, so a deprecated contract and its replacement can govern one table:

    publish:
      targets:
        - datahub:
            contract_urns: repo   # the default: urn:li:dataContract:<owner>/<repo>/<id>/<entry>
            # or id:                          urn:li:dataContract:<id>/<entry>

Under `repo` two repos' data contracts never share a URN; `id` is for an org that names its contracts by id across
repos. Either way the contract's logical datasets and assertions are named `<id>.<schema name>` whatever the repo, so
ids stay unique across the repos that publish to one DataHub; ctx checks them within the repo only (ODC004).
"""

from typing import Any

KEY = "contract_urns"
REPO = "repo"
ID = "id"
MODES = (REPO, ID)


def _value(target: dict[str, Any] | None) -> Any:
    return (target or {}).get(KEY)


def problems(target: dict[str, Any] | None) -> list[str]:
    """An invalid `contract_urns` setting on the datahub target, as `<where>: <what>`."""
    value = _value(target)
    if value is None or (isinstance(value, str) and value.strip().lower() in MODES):
        return []
    return [
        f"publish.targets.datahub.{KEY}: must be {REPO} (URNs start with the repo's owner/name, the default) or "
        f"{ID} (URNs are the id alone), not {value!r}"
    ]


def mode(target: dict[str, Any] | None) -> str:
    """`repo` or `id`; absent is `repo`. ctx deploy refuses an invalid value before it reads this."""
    value = _value(target)
    if isinstance(value, str) and value.strip().lower() == ID:
        return ID
    return REPO


def prefix(urn_mode: str, owner_repo: str) -> str | None:
    """What DataHub's odcs source puts before a contract's `id` in its data contract URN: the repo's owner/name,
    as its documents are named, or nothing under `id`."""
    return None if urn_mode == ID else owner_repo
