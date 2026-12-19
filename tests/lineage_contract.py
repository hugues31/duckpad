"""Validate every lineage and impact response the tests produce against its declared model.

`install` runs from conftest before test modules import the producers, so tests that
import `trace` or `describe` by name also call the validating version. A field added to
a response without its model, or a value outside a closed vocabulary, fails the test
that produced it.
"""

import functools
import json

from fastapi.encoders import jsonable_encoder

from duckpad import column_impact, column_lineage, lineage, row_impact, schema_impact, table_lineage
from duckpad import lineage_models as models


def validated(model, function, response=lambda result: result):
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        result = function(*args, **kwargs)
        # Validate the JSON a client receives, as `Encoded` serializes it.
        model.model_validate(json.loads(json.dumps(response(result), default=jsonable_encoder)))
        return result

    return wrapper


def install():
    lineage.Lineage.explain = validated(models.CellExplanation, lineage.Lineage.explain)
    lineage.Lineage.contributing_rows = validated(models.ContributingRows, lineage.Lineage.contributing_rows)
    row_impact.trace = validated(models.RowImpactResult, row_impact.trace)
    column_lineage.ColumnLineage.describe = validated(
        models.ColumnLineage, column_lineage.ColumnLineage.describe
    )
    table_lineage.describe = validated(models.TableLineage, table_lineage.describe)
    column_impact.inspect = validated(models.ColumnImpact, column_impact.inspect, lambda result: result[0])
    schema_impact.inspect = column_impact.inspect
    schema_impact.simulate = validated(models.TypeChangeImpact, schema_impact.simulate)
    schema_impact.review_impact = validated(models.SchemaImpact, schema_impact.review_impact)
