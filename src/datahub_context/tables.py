# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""A warehouse table's name as written in a repo, to the dataset URN DataHub holds for it.

Every path that builds a table's link (page links, Ossie sources, eval criteria, the reverse mapping) goes through
here. Import's existence lookup asks DataHub instead (`DataHub.existing_tables`).
The static resolver needs no DataHub: it mints the URN the platform's connector mints by default, and says which
rule it used, so a wrong guess shows. A repo whose connector is set otherwise says so in `sync.table_case`.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Any

# Characters that end a URN part (as `ir.URN_RESERVED`); kept here so this module imports nothing of ctx's.
_RESERVED = frozenset({",", "(", ")", "␟"})

# How each connector cases a table name in its dataset URNs by default (DataHub master, 2026-12-03):
#   lower      Snowflake: `convert_urns_to_lowercase` defaults on.
#   keep       BigQuery, DB2: DataHub's PLATFORMS_WITH_CASE_SENSITIVE_TABLES. SQL Server, MySQL, MariaDB: the
#              flag (`convert_urns_to_lowercase`) defaults off, so the name keeps the case the database returns.
#   fold       Postgres: the catalog's case, which is the database's own rule; an unquoted name folds to lower case,
#              a quoted one keeps its case.
#   oracle     Oracle folds an unquoted name to upper case, and the connector lower-cases an all-upper name
#              (`normalize_db_name`); a quoted mixed-case name keeps its case.
# Any other platform: DataHub's SQL-lineage fallback, lower case (`schema_resolver`, sql_parsing_common).
_DEFAULTS = {
    "snowflake": "lower",
    "bigquery": "keep",
    "db2": "keep",
    "mssql": "keep",
    "mysql": "keep",
    "mariadb": "keep",
    "postgres": "fold",
    "oracle": "oracle",
}
_WHY = {
    "lower": "lower-cased, as {p}'s connector does by default",
    "keep": "as written, as {p}'s connector does by default",
    "fold": "unquoted parts lower-cased, quoted parts as written, as {p} stores them",
    "oracle": "unquoted and all-upper parts lower-cased, as {p}'s connector does",
    "fallback": "lower-cased, DataHub's rule for a platform ctx has no default for",
    "as-written": "as written: ctx does not know how {p} names its tables",
    "override-lower": "lower-cased (sync.table_case: lower)",
    "override-keep": "as written (sync.table_case: keep)",
}
CASES = ("lower", "keep")

# How many parts a table's name has in each platform's dataset URNs, where ctx knows it. More parts than that, and the
# ones in front are the platform instance, which a connector that takes one puts before the name as its recipe spells it
# (it cases only the name). A name on another platform is taken in however many parts it has; one ctx cannot read as
# parts is linked as written. Oracle is neither: its connector names `<schema>.<table>` unless
# `add_database_name_to_urn` adds the database.
_TWO_PART = frozenset({"mysql", "mariadb", "hive", "glue", "athena"})
_THREE_PART = frozenset(
    {
        "snowflake",
        "bigquery",
        "db2",
        "mssql",
        "postgres",
        "redshift",
        "databricks",
        "trino",
        "presto",
    }
)

_PART = r'(?:"([^"]+)"|`([^`]+)`|([\w$-]+))'
_PLATFORM = re.compile(r"urn:li:dataPlatform:([^,()]+)")


@dataclass(frozen=True)
class Part:
    text: str
    quoted: bool


@dataclass(frozen=True)
class Resolved:
    """A table name's dataset URN and the rule that made it; or, with no URN, why there is none."""

    urn: str | None
    fqn: str | None = None
    rule: str = ""
    why_not: str | None = None


def name_parts(platform: str | None) -> int | None:
    """How many parts a table's name has on `platform`, without a platform instance; None where ctx does not know."""
    p = (platform or "").lower()
    return 2 if p in _TWO_PART else 3 if p in _THREE_PART else None


def parts(name: str) -> list[Part] | None:
    """`name` as parts, each bare (hyphens allowed, as in BigQuery project ids), "quoted" or `quoted`; a name quoted
    whole (`` `proj.ds.table` ``, as BigQuery allows) is read inside its quotes. None when it is not."""
    text = name.strip()
    if len(text) > 1 and text[0] == text[-1] == "`" and text.count("`") == 2:
        text = text[1:-1]
    if not re.fullmatch(rf"{_PART}(?:\.{_PART})*", text):
        return None
    out = []
    for q2, q1, bare in (m.groups() for m in re.finditer(_PART, text)):
        value = q2 or q1 or bare
        # A dot inside a quoted part would read as another part of the name.
        if "." in value:
            return None
        out.append(Part(value, bare is None))
    return out


def platform_of(template: str | None) -> str | None:
    m = _PLATFORM.search(str(template or ""))
    return m.group(1).strip().lower() if m else None


def case_rule(platform: str | None, override: str | None = None) -> str:
    """The rule a table name's case follows: the repo's `sync.table_case`, else the platform's default."""
    if override in CASES:
        return f"override-{override}"
    return _DEFAULTS.get((platform or "").lower(), "fallback")


def keeps_case(platform: str | None, override: str | None = None) -> bool:
    """Whether names on `platform` keep the case they are written in, so `table:` ids keep it too."""
    return case_rule(platform, override) in ("keep", "override-keep")


def lowered(fqn: str, platform: str | None) -> str:
    """A dataset URN's name in lower case, but for a platform instance in front, which stays as the URN spells it."""
    names = fqn.split(".")
    count = name_parts(platform)
    extra = max(len(names) - count, 0) if count else 0
    return ".".join([*names[:extra], *(n.lower() for n in names[extra:])])


def _cased(p: Part, rule: str) -> str:
    if rule in ("keep", "override-keep"):
        return p.text
    if rule == "fold":
        return p.text if p.quoted else p.text.lower()
    if rule == "oracle":
        return p.text if p.quoted and not p.text.isupper() else p.text.lower()
    return p.text.lower()


def _encode(text: str) -> str:
    return "".join(urllib.parse.quote(c) if c in _RESERVED else c for c in text)


class StaticResolver:
    """Resolves table names from a `sync.table_dataset_urn` template (`{fqn}` in it) with no DataHub calls."""

    def __init__(self, template: str | None, case: str | None = None) -> None:
        self.template = str(template) if template else None
        self.platform = platform_of(self.template)
        self.override = case if case in CASES else None
        self.rule = case_rule(self.platform, self.override)

    @classmethod
    def of(cls, cfg: Any) -> StaticResolver:  # noqa: ANN401
        """The resolver ctx.yaml's `sync` block sets up."""
        sync = (cfg.get("sync") if isinstance(cfg, dict) else None) or {}
        sync = sync if isinstance(sync, dict) else {}
        return cls(sync.get("table_dataset_urn"), sync.get("table_case"))

    def why(self, rule: str | None = None) -> str:
        return _WHY[rule or self.rule].format(p=self.platform)

    def for_platform(self, platform: str, env: str = "PROD") -> StaticResolver:
        """A resolver for another platform's datasets; the repo's `sync.table_case` holds on its own platform."""
        own = platform.strip().lower() == (self.platform or "")
        return StaticResolver(
            f"urn:li:dataset:(urn:li:dataPlatform:{platform},{{fqn}},{env})",
            self.override if own else None,
        )

    def keeps_case(self, platform: str | None) -> bool:
        """Whether `platform`'s names keep their case here: the override on the repo's platform, else its default."""
        own = (platform or "").strip().lower() == (self.platform or "")
        return keeps_case(platform, self.override if own else None)

    def resolve(self, name: str) -> Resolved:
        if not self.template:
            return Resolved(None, why_not="ctx.yaml has no sync.table_dataset_urn")
        # A template with text around `{fqn}` (a platform instance, a BigQuery project) names part of the dataset
        # itself, so the name's shape is not the platform's: take it in however many parts it has.
        prefixed = not re.search(r",\{fqn\},", self.template)
        count = None if prefixed else name_parts(self.platform)
        ps = parts(name)
        if ps is None and count is None and name.strip():
            fqn = _encode(name.strip())
            return Resolved(
                self.template.replace("{fqn}", fqn), fqn, self.why("as-written")
            )
        if ps is None or (count and len(ps) < count):
            shape = (
                "<database>.<table>" if count == 2 else "<database>.<schema>.<table>"
            )
            return Resolved(None, why_not=f"{name!r} is not {shape}")
        extra = len(ps) - count if count else 0
        instance = ".".join(_encode(p.text) for p in ps[:extra])
        fqn = ".".join(_encode(_cased(p, self.rule)) for p in ps[extra:])
        rule = self.why()
        if instance:
            fqn = f"{instance}.{fqn}"
            rule += (
                f"; {instance} in front is read as the platform instance, as written"
            )
        return Resolved(self.template.replace("{fqn}", fqn), fqn, rule)


def config_errors(cfg: Any) -> list[str]:  # noqa: ANN401
    """What is wrong with `sync.table_case` in ctx.yaml."""
    sync = (cfg.get("sync") if isinstance(cfg, dict) else None) or {}
    value = sync.get("table_case") if isinstance(sync, dict) else None
    if value is None or value in CASES:
        return []
    return [f"sync.table_case: lower or keep, not {value!r}"]
