"""Describe the captured calculation without inferring operations from equal values."""

from sqlglot import exp

from ..reshape import filtering_join
from ..sqlast import explained, is_volatile, sql, volatile_call
from ..util import Problem, qi
from ..volatile import draw_comparison
from . import builders as b
from .filtering_join import verdict
from .step import captured_keys

OPERATIONS = (exp.Sum, exp.Avg, exp.Min, exp.Max, exp.Count)


def describe(tracer, response):
    step = tracer.step
    if step is None:
        calculation = {"operation": tracer.kind, "formula": tracer.expression, "passthrough": False}
        calculation.update(tracer.calculation)
        if calculation["operation"] == "column":
            calculation.update(carried_column(tracer, response))
        return calculation
    display = Display(tracer, step.tree)
    calculation = {
        "operation": "expression",
        "formula": explained(display(step.target)),
        "passthrough": isinstance(step.target, exp.Column)
        and tracer.kind in {"projection", "filter", "join", "semi", "anti"}
        and response["total"] == 1,
    }
    if step.branch_predicates or ((where := step.tree.args.get("where")) and is_volatile(where)):
        calculation["context_role"] = "selection"
    elif draw_comparison(step.target) or (
        isinstance(step.target, exp.Sum) and isinstance(step.target.this, exp.Rand)
    ):
        calculation["context_role"] = "draws"
    join = filtering_join(step.tree)
    selection = [
        f"{join.kind} JOIN ON {explained(display(p))}"
        if join and p is join.args["on"]
        else explained(display(p))
        for p in step.predicates()
    ]
    selection.extend(group_selection(tracer, step, display))
    if selection:
        calculation["selection"] = selection
        evaluated_selection = []
        for predicate in step.predicates():
            if join and predicate is join.args["on"]:
                evaluated_selection.append(verdict(join.kind))
                continue
            if predicate.find(exp.Window) or is_volatile(predicate):
                continue
            operands = {
                (c.table, c.name): captured_operand(tracer, c, response.get("context", []))
                for c in predicate.find_all(exp.Column)
            }
            if any(value is None for value in operands.values()):
                continue
            evaluated_selection.append(
                explained(
                    predicate.transform(
                        lambda node, captured=operands: (
                            captured[(node.table, node.name)].copy() if isinstance(node, exp.Column) else node
                        )
                    )
                )
            )
        if evaluated_selection:
            calculation["selection_evaluated"] = evaluated_selection
    operation = aggregate_operation(step.target)
    if operation:
        calculation["operation"] = operation
    evaluated = evaluate(tracer, step, response)
    if evaluated is not None:
        calculation["evaluated"] = explained(evaluated)
    return calculation


def carried_column(tracer, response):
    """Describe only the input columns that supplied this cell, including alignment casts."""
    inputs = response.get("first_inputs", response["contributions"])
    if not inputs:
        return {"operation": "literal", "formula": "NULL"}  # Missing UNION BY NAME column.
    sources = {data.id: {c["name"]: c["type"] for c in data.columns} for data in tracer.sources.values()}
    output_type = next(c["type"] for c in tracer.dataset.columns if c["name"] == response["column"])
    formulas = []
    unchanged = True
    for item in inputs:
        column = b.column(item["column"])
        if sources[item["dataset"]][item["column"]] != output_type:
            column = exp.cast(column, output_type, dialect="duckdb")
            unchanged = False
        formula = sql(column)
        if formula not in formulas:
            formulas.append(formula)
    formula = (
        formulas[0]
        if len(formulas) == 1
        else f" {tracer.kind.upper()} ".join(f"SELECT {f}" for f in formulas)
    )
    return {"formula": formula, "passthrough": unchanged}


class Display:
    """Show expressions with public column names, qualified only when a name is ambiguous."""

    def __init__(self, tracer, tree):
        self.tracer = tracer
        self.aliases = {}
        for column in tree.find_all(exp.Column):
            if column.table:
                self.aliases.setdefault(column.name, set()).add(column.table)

    def __call__(self, expression):
        return expression.transform(self.column)

    def column(self, node):
        if not isinstance(node, exp.Column):
            return node
        data = self.tracer.sources.get(node.table)
        return exp.column(
            self.tracer.original_column(data, node.name) if data else node.name,
            table=node.table if len(self.aliases.get(node.name, set())) > 1 else None,
        )

    def nested(self, expression):
        """Readable SQL: input node names instead of storage relations and generation IDs."""
        relations = {data.relation: data for data in self.tracer.sources.values()}

        def public(node):
            if isinstance(node, exp.Table) and (data := relations.get(node.name)):
                node.set("this", exp.to_identifier(data.node))
            elif (
                isinstance(node, exp.Column)
                and (data := self.tracer.sources.get(node.table))
                and node.table == data.table
            ):
                node.set("table", exp.to_identifier(data.node))
            return node

        return explained(self(expression).transform(public, copy=False))


def group_selection(tracer, step, display):
    """The group key values of the explained row, read from its captured group columns."""
    group = step.tree.args.get("group")
    if not group or not tracer.dataset.groups:
        return []
    selection = []

    def lookup(name):
        return tracer.lookup(tracer.dataset.relation, name, tracer.row)

    for expression, stored, omitted in captured_keys(group, tracer.dataset.groups, lookup):
        if omitted:
            selection.append(f"GROUPING({sql(display(expression))}) = 1")
            continue
        value = lookup(stored)
        selection.extend(selected_value(display(expression), value))
    return selection


def selected_value(expression, value):
    try:
        right = b.value(value)
    except (Problem, ValueError):
        return []
    comparison = exp.Is if value is None else exp.EQ
    return [sql(comparison(this=expression, expression=right))]


def aggregate_operation(target):
    aggregate = target.this if isinstance(target, exp.Filter) else target
    if not isinstance(aggregate, OPERATIONS):
        return None
    argument = aggregate.this
    if isinstance(argument, (exp.Column, exp.Star)):
        return aggregate.key
    if isinstance(aggregate, exp.Count) and isinstance(argument, exp.Distinct):
        return "count_distinct"
    return None


def evaluate(tracer, step, response):
    """The target expression with its operands replaced by their captured values.

    Only uniquely identified operands of a scalar expression are substituted. Aggregates,
    windows, paginated operands and ambiguous self-joins keep their formula.
    """
    # Removing a CASE arm can also remove its implicit cast from the equation.
    # The predicate outcomes and original formula describe the branch safely.
    if step.selected is not None:
        return None
    target = step.target
    if tracer.operands:
        replacements = {
            expression: b.value(tracer.operand_values[key]) for key, expression, _ in tracer.operands
        }
        return target.transform(lambda node: replacements[node].copy() if node in replacements else node)
    if (
        target.find(exp.AggFunc, exp.Window)
        or response["offset"]
        or (response["total"] != len(response["contributions"]) and not tracer.dataset.witnesses)
    ):
        return None
    if tracer.dataset.volatile_values and is_volatile(target):
        index = next(i for i, expr in enumerate(step.expressions) if expr is step.target)
        names = tracer.dataset.volatile_values[index]
        if not names:
            return None
        target = target.copy()
        for call, name in zip(filter(volatile_call, list(target.dfs())), names, strict=True):
            stored = name or tracer.dataset.stored(response["column"])
            value = b.value(tracer.lookup(tracer.dataset.relation, stored, tracer.row))
            if call is target:
                return value
            if not isinstance(call, exp.Rand):
                # The worker transports clocks and UUIDs as text. Restore the
                # native type in a compound equation such as now() + INTERVAL.
                relation = qi(tracer.dataset.relation)
                kind = tracer.cursor.execute(
                    f"SELECT typeof({qi(stored)}) FROM {relation} WHERE rowid=?", [tracer.row]
                ).fetchone()[0]
                value = exp.cast(value, kind, dialect="duckdb")
            call.replace(value)
    operands = {}
    for column in target.find_all(exp.Column):
        operand = captured_operand(tracer, column, response["contributions"])
        if operand is None:
            return None
        operands[(column.table, column.name)] = operand
    return target.transform(
        lambda node: operands[(node.table, node.name)].copy() if isinstance(node, exp.Column) else node
    )


def captured_operand(tracer, column, contributions):
    """The single input value a column of the explained row read, or None when it is ambiguous."""
    data = tracer.sources.get(column.table)
    if data is None:
        return None
    original = tracer.original_column(data, column.name)
    inputs = [item for item in contributions if item["dataset"] == data.id and item["column"] == original]
    witness = tracer.dataset.witnesses.get(column.table)
    if witness:
        witnessed_row = tracer.lookup(tracer.dataset.relation, witness["column"], tracer.row)
        if witnessed_row is None:
            return exp.Null()
        # A captured witness also identifies predicate operands absent from the value page.
        value = tracer.lookup(data.relation, column.name, witnessed_row)
        try:
            return b.value(value)
        except (Problem, ValueError):
            return None
    if len(inputs) != 1:
        return None
    value = tracer.lookup(data.relation, column.name, inputs[0]["row"])
    # Presentation metadata must not downgrade an otherwise valid explanation.
    try:
        return b.value(value)
    except (Problem, ValueError):
        return None
