# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""`contract_envs` on the datahub target in ctx.yaml: the DataHub env of the table each data contract server names
(SPEC.md 4.6). DataHub's `odcs` source names that table with env PROD; a team whose dev tables are ingested under
DEV maps each `servers[].environment` its contracts use to the env DataHub has it under:

    publish:
      targets:
        - datahub:
            contract_envs:
              dev: DEV
              prod: PROD

ODCS leaves `environment` free text, so ctx reads no env from it without this mapping. DataHub links only one
server's table (the first whose type it maps), so ctx check looks at that server alone: an environment the mapping
leaves out (ODC006) or no environment (ODC007) would link its table under PROD. ctx deploy gives DataHub's source
one `server_overrides` entry per contract, for that server: an entry per server would let two servers of one
contract with the same name (ODCS allows it) give the linked one the other's env.
"""

from typing import Any

from datahub_context.builtin.standards.odcs import model

KEY = "contract_envs"


def datahub_target(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """The datahub target's settings in ctx.yaml, when they are a mapping (lint reads every setting through it)."""
    for t in ((config or {}).get("publish") or {}).get("targets") or []:
        if isinstance(t, dict) and isinstance(t.get("datahub"), dict):
            return t["datahub"]
    return None


def _env_types() -> frozenset[str] | None:
    """The envs DataHub accepts, or None without acryl-datahub (the deploy then checks them)."""
    try:
        # acryl-datahub is the optional deploy extra; imported here so ctx check loads it only for this setting.
        from datahub.emitter.mce_builder import ALL_ENV_TYPES
    except ImportError:
        return None
    return frozenset(ALL_ENV_TYPES)


def problems(target: dict[str, Any] | None) -> list[str]:
    """An invalid `contract_envs` setting on the datahub target, as `<where>: <what>`."""
    if not target or target.get(KEY) is None:
        return []
    where = f"publish.targets.datahub.{KEY}"
    value = target[KEY]
    if not isinstance(value, dict) or not value:
        return [
            f"{where}: must map each servers[].environment to a DataHub env, e.g. `dev: DEV`"
        ]
    envs = _env_types()
    out = []
    # Environments match without regard to case, so `Dev` and `dev` would map one environment two ways.
    seen: dict[str, object] = {}
    for name, env in value.items():
        key = str(name).strip().lower()
        if key in seen:
            out.append(
                f"{where}.{name}: the same environment as {seen[key]} (case is ignored); keep one"
            )
            continue
        seen[key] = name
        if not isinstance(env, str) or not env.strip():
            out.append(f"{where}.{name}: must be a DataHub env, e.g. DEV")
        elif envs is not None and env.strip().upper() not in envs:
            out.append(
                f"{where}.{name}: {env!r} is not an env DataHub has; use one of {', '.join(sorted(envs))}"
            )
    return out


def mapping(target: dict[str, Any] | None) -> dict[str, str] | None:
    """`servers[].environment` (lower case) to its DataHub env; None when the setting is absent or not a mapping."""
    value = (target or {}).get(KEY)
    if not isinstance(value, dict):
        return None
    return {
        str(k).strip().lower(): str(v).strip().upper()
        for k, v in value.items()
        if isinstance(v, str)
    }


def override(doc: dict[str, Any], envs: dict[str, str]) -> tuple[str, str, str] | None:
    """(contract id, server, env) for DataHub's `server_overrides`: the server DataHub links, when `envs` maps its
    environment. None when no server is linked, its environment is unmapped (ODC006) or unset (ODC007), or the
    contract has no id (the schema requires one)."""
    server = model.linked_server(doc)
    contract_id = str(doc.get("id") or "").strip()
    if server is None or not contract_id:
        return None
    env = envs.get(str(server.get("environment") or "").strip().lower())
    name = model.server_text(server, "server")
    return (contract_id, name, env) if env and name else None
