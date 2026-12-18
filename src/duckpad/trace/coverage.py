from sqlglot import exp


class Coverage(Exception):
    """The SQL family has no exact rule for this operation yet."""

    category = "not_covered"


class Ambiguous(Coverage):
    """DuckDB made a choice between occurrences that the result cannot distinguish."""

    category = "ambiguous"


class OutsideCellLineage(Coverage):
    """There is no source cell, or this generation lacks required execution evidence."""

    category = "outside_cell_lineage"


# Duckpad failed while tracing: unlike the categories above, this is not a SQL limitation.
INTERNAL_ERROR = "internal_error"


def metadata_rows(tree):
    source = tree.args.get("from_")
    return (
        isinstance(tree, exp.Select)
        and source
        and isinstance(source.this.unnest(), exp.Describe)
        and not tree.args.get("joins")
    )


def limitation(category):
    return {
        "coverage_category": category,
        "coverage_message": {
            "not_covered": "Exact lineage is not yet supported for this operation.",
            "ambiguous": "DuckDB could choose between several occurrences. The result does not identify its choice.",
            "outside_cell_lineage": "This result has no source-cell mapping for this execution.",
            INTERNAL_ERROR: "Duckpad failed while tracing this lineage. This is an error in Duckpad, not a limitation of the SQL.",
        }[category],
    }
