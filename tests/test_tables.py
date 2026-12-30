# Copyright 2026 Acryl Data, Inc.
# SPDX-License-Identifier: Apache-2.0
"""The static table resolver mints the dataset URN each platform's DataHub connector mints by default. Cases follow
DataHub's connector code and golden files (master, 2026-12-03)."""

import pytest

from datahub_context import tables
from datahub_context.datahub import table_of
from datahub_context.importer import keeps_table_case


def _t(platform: str) -> str:
    return f"urn:li:dataset:(urn:li:dataPlatform:{platform},{{fqn}},PROD)"


@pytest.mark.parametrize(
    "platform, written, fqn",
    [
        # Snowflake golden: qualifiedName TEST_DB.TEST_SCHEMA.TABLE_1, URN test_db.test_schema.table_1.
        ("snowflake", "TEST_DB.TEST_SCHEMA.TABLE_1", "test_db.test_schema.table_1"),
        ("snowflake", '"ANALYTICS"."PUBLIC"."Orders"', "analytics.public.orders"),
        # BigQuery keeps case; a project id has hyphens.
        ("bigquery", "my-proj.Sales.Orders", "my-proj.Sales.Orders"),
        ("bigquery", "`my-proj.Sales.Orders`", "my-proj.Sales.Orders"),
        # SQL Server golden: DemoData.Foo.Items (convert_urns_to_lowercase defaults off).
        ("mssql", "DemoData.Foo.Items", "DemoData.Foo.Items"),
        # Postgres stores an unquoted name folded to lower case, a quoted one as written.
        ("postgres", "Shop.Public.Orders", "shop.public.orders"),
        ("postgres", 'shop.public."MyTable"', "shop.public.MyTable"),
        # Oracle stores unquoted names upper-cased; the connector lower-cases all-upper names.
        ("oracle", "ORCL.HR.EMPLOYEES", "orcl.hr.employees"),
        ("oracle", 'ORCL.HR."JobHistory"', "orcl.hr.JobHistory"),
        ("oracle", 'ORCL.HR."REGIONS"', "orcl.hr.regions"),
        # Oracle's connector names <schema>.<table> by default (add_database_name_to_urn is off).
        ("oracle", "HR.EMPLOYEES", "hr.employees"),
        ("db2", "DB.S.Accounts", "DB.S.Accounts"),
        # A platform with no checked default: DataHub's SQL-lineage rule, lower case.
        ("redshift", "Dev.Public.Users", "dev.public.users"),
        # A platform whose name shape ctx does not know: however many parts the name has.
        ("clickhouse", "Analytics.Events", "analytics.events"),
        # Two-tier platforms name <database>.<table>.
        # MySQL keeps the case the database returns (convert_urns_to_lowercase defaults off).
        ("mysql", "Shop.Orders", "Shop.Orders"),
        ("mariadb", "shop.orders", "shop.orders"),
    ],
)
def test_each_platform_mints_as_its_connector_does(platform, written, fqn):
    r = tables.StaticResolver(_t(platform)).resolve(written)
    assert r.fqn == fqn
    assert r.urn == _t(platform).replace("{fqn}", fqn)
    assert r.rule


def test_the_rule_is_named():
    assert "snowflake" in tables.StaticResolver(_t("snowflake")).resolve("a.b.c").rule
    assert "no default" in tables.StaticResolver(_t("trino")).resolve("a.b.c").rule


@pytest.mark.parametrize(
    "case, fqn", [("keep", "DB.S.Accounts"), ("lower", "db.s.accounts")]
)
def test_the_repo_overrides_the_default(case, fqn):
    r = tables.StaticResolver(_t("snowflake"), case).resolve("DB.S.Accounts")
    assert r.fqn == fqn and "sync.table_case" in r.rule


def test_an_unknown_override_is_reported_and_ignored():
    cfg = {"sync": {"table_dataset_urn": _t("snowflake"), "table_case": "upper"}}
    assert tables.config_errors(cfg) == ["sync.table_case: lower or keep, not 'upper'"]
    assert tables.StaticResolver.of(cfg).resolve("A.B.C").fqn == "a.b.c"


@pytest.mark.parametrize(
    "written",
    ["s.orders", '"my.db"."s"."t"', "a b.c.d", 'eu."my.db"."s"."t"', "a..b.c"],
)
def test_a_name_not_in_the_platforms_shape_is_unresolved(written):
    r = tables.StaticResolver(_t("snowflake")).resolve(written)
    assert r.urn is None and "<database>.<schema>.<table>" in (r.why_not or "")


@pytest.mark.parametrize(
    "platform, case, written, fqn",
    [
        ("snowflake", None, "eu.db.s.orders", "eu.db.s.orders"),
        # A connector puts the instance before the name as its recipe spells it, and lower-cases only the name.
        ("snowflake", None, "EU_Prod.DB.S.ORDERS", "EU_Prod.db.s.orders"),
        ("snowflake", "lower", "EU.DB.S.ORDERS", "EU.db.s.orders"),
        ("snowflake", "keep", "EU.DB.S.ORDERS", "EU.DB.S.ORDERS"),
        ("postgres", None, 'EU.Shop.Public."MyTable"', "EU.shop.public.MyTable"),
        # BigQuery's own connector takes no instance; a dataset another source wrote can have one.
        ("bigquery", None, "`Inst.my-proj.Sales.Orders`", "Inst.my-proj.Sales.Orders"),
        # Two-tier platforms name <database>.<table>.
        ("hive", None, "EU.Sales.Orders", "EU.sales.orders"),
        # An instance may have a dot of its own.
        ("snowflake", None, "Acct.US.DB.S.T", "Acct.US.db.s.t"),
    ],
)
def test_parts_in_front_of_the_name_are_a_platform_instance(
    platform, case, written, fqn
):
    r = tables.StaticResolver(_t(platform), case).resolve(written)
    assert r.urn == _t(platform).replace("{fqn}", fqn)
    assert "platform instance" in r.rule


def test_a_name_in_the_platforms_shape_has_no_instance():
    r = tables.StaticResolver(_t("snowflake")).resolve("DB.S.T")
    assert r.fqn == "db.s.t" and "platform instance" not in r.rule


def test_a_reserved_character_is_encoded():
    r = tables.StaticResolver(_t("bigquery")).resolve('p.d."orders(v2)"')
    assert r.fqn == "p.d.orders%28v2%29"


def test_no_template_says_so():
    assert "sync.table_dataset_urn" in (
        tables.StaticResolver(None).resolve("a.b.c").why_not or ""
    )


def test_the_reverse_mapping_keeps_case_where_the_platform_does():
    assert (
        table_of(_t("mssql").replace("{fqn}", "DemoData.Foo.Items"))
        == "table:DemoData.Foo.Items"
    )
    assert table_of(_t("snowflake").replace("{fqn}", "DB.S.T")) == "table:db.s.t"
    cfg = {"sync": {"table_dataset_urn": _t("snowflake"), "table_case": "keep"}}
    assert keeps_table_case(cfg) and not keeps_table_case(
        {"sync": {"table_dataset_urn": _t("snowflake")}}
    )


def test_a_name_ctx_cannot_read_on_an_unknown_platform_is_linked_as_written():
    r = tables.StaticResolver(_t("s3")).resolve("bucket/raw/orders.parquet")
    assert r.fqn == "bucket/raw/orders.parquet" and "as written" in r.rule


def test_the_override_holds_on_the_repos_platform_only():
    repo = tables.StaticResolver(_t("snowflake"), "keep")
    assert repo.for_platform("snowflake").resolve("DB.S.T").fqn == "DB.S.T"
    assert repo.for_platform("postgres").resolve("DB.S.T").fqn == "db.s.t"
    assert repo.keeps_case("snowflake") and not repo.keeps_case("postgres")


@pytest.mark.parametrize(
    "platform, case, fqn, table",
    [
        ("snowflake", "keep", "DB.S.T", "table:DB.S.T"),
        ("bigquery", "lower", "p.D.T", "table:p.d.t"),
        ("bigquery", None, "p.D.T", "table:p.D.T"),
        # A platform instance stays as the URN spells it, whatever the name's case rule.
        ("snowflake", None, "EU_Prod.DB.S.T", "table:EU_Prod.db.s.t"),
        ("hive", None, "EU.Sales.Orders", "table:EU.sales.orders"),
    ],
)
def test_the_reverse_mapping_follows_the_override(platform, case, fqn, table):
    resolver = tables.StaticResolver(_t(platform), case)
    assert table_of(_t(platform).replace("{fqn}", fqn), resolver) == table


@pytest.mark.parametrize(
    "platform, case, fqn, uses",
    [
        # The id round-trips to the same URN: the criterion names the table.
        ("snowflake", "keep", "DB.S.T", True),
        ("bigquery", None, "p.D.T", True),
        ("snowflake", None, "EU_Prod.db.s.t", True),
        # It would not (deploy lower-cases it): the criterion keeps the URN.
        ("bigquery", "lower", "p.D.T", False),
    ],
)
def test_an_imported_criterion_names_a_table_only_when_deploy_links_it_back(
    platform, case, fqn, uses
):
    from datahub_context.importer import _criteria

    urn = _t(platform).replace("{fqn}", fqn)
    cond = [{"type": "ASSET_REFERENCE", "assetReference": {"mustReference": [urn]}}]
    criteria, _ = _criteria(cond, tables.StaticResolver(_t(platform), case))
    assert ("uses" in criteria[0]) is uses


def test_a_criterion_names_a_table_with_a_platform_instance():
    from datahub_context.deploy_evals import _assets

    resolver = tables.StaticResolver(_t("snowflake"))
    assert _assets({"uses": "table:EU.db.s.orders"}, resolver) == [
        ("mustReference", _t("snowflake").replace("{fqn}", "EU.db.s.orders"), None)
    ]


def test_a_prefixed_template_takes_the_rest_of_the_name_in_any_shape():
    # sync.table_dataset_urn with a project or platform instance before {fqn}: ids name what follows it.
    bq = "urn:li:dataset:(urn:li:dataPlatform:bigquery,proj.{fqn},DEV)"
    assert tables.StaticResolver(bq).resolve("Sales.Orders").urn == bq.replace(
        "{fqn}", "Sales.Orders"
    )
    sf = "urn:li:dataset:(urn:li:dataPlatform:snowflake,prod_us.{fqn},PROD)"
    assert tables.StaticResolver(sf).resolve("DB.S.T").urn == sf.replace(
        "{fqn}", "db.s.t"
    )
