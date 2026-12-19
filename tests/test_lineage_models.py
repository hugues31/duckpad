"""The closed vocabularies of lineage responses, and the resource of a node."""

from typing import get_args

import duckdb
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlglot import exp

from duckpad import column_impact, column_lineage, lineage, row_impact, schema_impact, table_lineage
from duckpad import lineage_models as models
from duckpad.app import create_app
from duckpad.builtin_templates import BUILTINS
from duckpad.sql_groups import parse_query
from duckpad.sql_operations import (
    AGGREGATES,
    NATIVE_AGGREGATES,
    UNNAMED_AGGREGATE,
    aggregate_function,
    aggregate_operation,
)
from duckpad.templates import parse_template, resource_parameters

# Aggregates that SQLGlot reads as plain functions: lineage does not name them.
UNRECOGNIZED = {"combine_aggr", "count_star", "mean", "sem", "sum_no_overflow", "variant_group_object"}


def operation(call):
    return aggregate_operation(parse_query(f"SELECT {call} FROM t").expressions[0])


def test_operation_vocabulary_is_pinned():
    named = set(AGGREGATES.values()) | set(NATIVE_AGGREGATES.values())
    assert set(get_args(models.Operation)) == named | {
        "column",
        "literal",
        "expression",
        "count_distinct",
        UNNAMED_AGGREGATE,
    }
    assert len(get_args(models.Operation)) == 66


@pytest.mark.parametrize(
    ("call", "name"),
    [
        ("product(v)", "product"),
        ("entropy(v)", "entropy"),
        ("bool_and(v)", "bool_and"),
        ("bool_or(v)", "bool_or"),
        ("string_agg(v, ',')", "string_agg"),
        ("group_concat(v)", "string_agg"),
        ("listagg(v)", "string_agg"),
        ("list(v ORDER BY w)", "list"),
        ("array_agg(v)", "list"),
        ("sum(v)", "sum"),
        ("sum(v) FILTER (WHERE w > 0)", "sum"),
        ("count(*)", "count"),
        ("count(DISTINCT v)", "count_distinct"),
        ("any_value(v)", "any_value"),
        ("first(v IGNORE NULLS)", "first"),
        ("arbitrary(v)", "first"),
        ("max_by(v, w)", "arg_max"),
        ("quantile(v, 0.5)", "quantile_disc"),
        ("percentile_cont(0.5) WITHIN GROUP (ORDER BY v)", "quantile_cont"),
        ("mode() WITHIN GROUP (ORDER BY v)", "mode"),
        ("stddev(v)", "stddev_samp"),
        ("fsum(v)", "kahan_sum"),
        ("wavg(v, w)", "weighted_avg"),
        # The listed contributions are not the terms of these calculations.
        ("sum(v * 2)", None),
        ("sum(DISTINCT v)", None),
        ("v + 1", None),
        ("mean(v)", None),
    ],
)
def test_aggregates_report_the_duckdb_function_name(call, name):
    assert operation(call) == name


def test_every_duckdb_aggregate_reports_its_canonical_name():
    """A SQLGlot upgrade that renames, splits or re-parses an aggregate class fails here."""
    with duckdb.connect() as db:
        functions = db.execute(
            "SELECT function_name, any_value(alias_of), min(len(parameters)) FROM duckdb_functions() "
            "WHERE function_type = 'aggregate' GROUP BY ALL"
        ).fetchall()
    assert len(functions) > 60
    for name, alias, arity in functions:
        arguments = ", ".join(["v", "w", "0.5"][: max(1, min(arity or 1, 3))])
        expected = None if name in UNRECOGNIZED else alias or name
        assert operation(f"{name}({arguments})") == expected, name


def test_an_aggregate_without_a_stable_name_reports_the_fallback():
    # The lineage parser keeps CORR native: SQLGlot's own class has no stable name.
    call = exp.Corr(this=exp.column("v"), expression=exp.column("w"))
    assert exp.Corr not in AGGREGATES
    assert aggregate_function(call) == aggregate_operation(call) == UNNAMED_AGGREGATE
    assert aggregate_function(exp.AnonymousAggFunc(this="new_aggregate")) == UNNAMED_AGGREGATE


def test_models_refuse_undeclared_fields_and_values_outside_a_vocabulary():
    reason = {"kind": "where", "condition": "x > 1", "evaluated": "0 > 1", "result": False}
    models.Reason.model_validate(reason)
    with pytest.raises(ValidationError):
        models.Reason.model_validate({**reason, "kind": "logicaland"})
    with pytest.raises(ValidationError):
        models.Reason.model_validate({**reason, "params": {}})


def test_every_lineage_response_of_the_suite_is_validated():
    """tests/lineage_contract.py wraps each producer; this guards against losing a wrapper."""
    producers = [
        lineage.Lineage.explain,
        lineage.Lineage.contributing_rows,
        row_impact.trace,
        column_lineage.ColumnLineage.describe,
        table_lineage.describe,
        column_impact.inspect,
        schema_impact.inspect,
        schema_impact.simulate,
        schema_impact.review_impact,
    ]
    assert all(hasattr(producer, "__wrapped__") for producer in producers)


def test_lineage_routes_declare_their_response_models(tmp_path):
    routes = {
        ("post", "/lineage"): "CellExplanation",
        ("post", "/lineage/rows"): "ContributingRows",
        ("post", "/lineage/row-impact"): "RowImpactResult",
        ("get", "/lineage/columns"): "ColumnLineage",
        ("get", "/lineage/tables"): "TableLineage",
        ("get", "/lineage/impact"): "ColumnImpact",
        ("post", "/lineage/simulate-type"): "TypeChangeImpact",
        ("post", "/git/reviews/{review}/schema-impact"): "SchemaImpact",
    }
    app = create_app(tmp_path / "instance", watch=False)
    # The shutdown closes the instance database: Python 3.13 reports a connection left to GC.
    with TestClient(app):
        schema = app.openapi()
    for (method, path), model in routes.items():
        response = schema["paths"]["/api/worktrees/{worktree}" + path][method]["responses"]["200"]
        assert response["content"]["application/json"]["schema"] == {"$ref": f"#/components/schemas/{model}"}
    kind = schema["components"]["schemas"]["Reason"]["properties"]["kind"]
    assert kind["enum"] == list(get_args(models.ReasonKind))


def test_resource_fields_follow_parameter_types():
    postgres = parse_template(BUILTINS["load_table"])
    assert resource_parameters(postgres, {"connection": "warehouse", "table": "orders"}) == {
        "connection": "warehouse",
        "schema": "public",
        "table": "orders",
    }
    custom = parse_template(
        '-- @param source: connection = ""\n'
        '-- @param input: file(source) = ""\n'
        '-- @param other: connection = "ignored"\n'
        '-- @param delimiter: text = ","\n'
        "-- @output result\n"
        "SELECT * FROM read_csv({{ input }}, delim={{ delimiter }})\n"
    )
    assert resource_parameters(custom, {"source": "lake", "input": "sales.csv"}) == {
        "connection": "lake",
        "file": "sales.csv",
    }
    export = parse_template(BUILTINS["export_csv"])
    assert resource_parameters(export, {"connection": "drive"}) == {
        "connection": "drive",
        "destination": "export.csv",
    }
    # A secret is a credential, and an Oracle table is plain text.
    oracle = parse_template(BUILTINS["export_oracle"])
    assert resource_parameters(oracle, {"connection": "erp", "secret": "key", "table": "S.T"}) == {
        "connection": "erp"
    }
