"""Forward row correspondence over captured storage, never external source queries."""

from sqlglot import exp

from .expansion_sql import trace_columns
from .materialize import outer_aggregates, to_physical
from .projection import dataset_projection, expanding, generated_source, lineage_source
from .reshape import dedup_window, filtering_join, reshape_input, set_inputs
from .reshape_columns import UnpivotColumns, UnsupportedReshape, resolve_layout
from .sql_groups import mask_bit, parse_query
from .sql_operations import set_operation
from .sqlast import explained, has_expanding_macro, has_filtering_join, is_volatile, nested_reads, sql
from .trace import Coverage
from .trace import builders as b
from .trace.coverage import OutsideCellLineage
from .trace.describe import Display
from .trace.filtering_join import FilteringJoin, verdict
from .trace.nested import nested_proof
from .trace.normalize import parse, qualify_columns
from .trace.rejection import cell_refs, cells, combine, exists, join_failures, page_reason
from .trace.rejection import reason as rejection_reason
from .trace.set_operation import Pairing, aligned_names, equal_tuple
from .trace.step import captured_keys, check_supported, group_storage
from .util import clean, qi, uid


def conjuncts(predicate):
    predicate = predicate.unnest()
    if isinstance(predicate, exp.And):
        yield from conjuncts(predicate.this)
        yield from conjuncts(predicate.expression)
    else:
        yield predicate


class Matcher:
    def __init__(self, context, cursor, data, parent, row, *, stage=False):
        self.cursor, self.data, self.parent, self.row = cursor, data, parent, row
        if data.opaque_python:
            raise OutsideCellLineage("Python does not provide an input-row mapping.")
        if lineage_source(data):
            raise Coverage("This output reads external data and has no captured input-row mapping.")
        if data.partition or data.partition_context or data.origins or data.disk:
            raise Coverage("Downstream row tracing across partitions is not yet supported.")
        # Restrict qualification to this generation's captured dependencies. Table functions,
        # external relations and newer generations can never be substituted here.
        dependencies = {name: context.datasets[identity] for name, identity in data.dependencies.items()}
        tree = parse(data)
        self.composed = data.set_query is not None and not stage
        self.stage = stage
        self.filtering = None
        self.nested = None
        if any(w.get("nested") for w in data.witnesses.values()):
            self.tree = qualify_columns(tree, dependencies)
            self.sources = to_physical(self.tree, dependencies)
            self.nested = nested_proof(self.tree, data, self.sources)
            self.aliases = [alias for alias, source in self.sources.items() if source.id == parent.id]
            return
        if self.composed:
            self.tree = tree
            self.context = context
            return
        try:
            tree = trace_columns(tree, dependencies, data)
        except UnsupportedReshape as error:
            raise Coverage(str(error)) from error
        if expanding(tree):
            try:
                layout = dataset_projection(tree, dependencies, data.columns)
            except UnsupportedReshape as error:
                raise Coverage(str(error)) from error
            if dependencies.get(layout.table) is not parent or not any(
                w["dataset"] == parent.id for w in data.witnesses.values()
            ):
                raise OutsideCellLineage(
                    "This expansion has no captured input row for the selected occurrence."
                )
            self.tree = tree
            return
        if shape := reshape_input(tree):
            self.context, self.tree = context, tree
            self.reshape_source, self.reshape = self.layout(shape)
            if self.reshape_source.id != parent.id:
                raise Coverage("The reshape uses a different input generation.")
            return
        if isinstance(tree, exp.SetOperation):
            inputs = set_inputs(tree, dependencies)
            if not inputs:
                raise Coverage("Forward set-operation lineage requires two complete materialized inputs.")
            self.inputs = inputs
            self.sides = [side for side, source in inputs.items() if source.id == parent.id]
            if not self.sides:
                raise Coverage("This set operation does not read the selected input generation.")
            if (
                isinstance(tree, exp.Union)
                and tree.args.get("distinct") is False
                and not data.witnesses
                and data.append_boundary is None
            ):
                raise OutsideCellLineage("This UNION ALL generation has no captured append boundary.")
            self.tree = tree
            return
        if dedup_window(tree) is not None:
            if not any(w["dataset"] == parent.id for w in data.witnesses.values()):
                raise OutsideCellLineage("This deduplicated result has no captured winning row identity.")
        else:
            check_supported(tree, data.witnesses)
        if tree.args.get("with_") or tree.find(exp.Subquery) or nested_reads(tree, exp.Exists):
            raise Coverage("This composed SQL step has no captured forward row mapping.")
        tree = qualify_columns(tree, dependencies)
        self.sources = to_physical(tree, dependencies)
        self.tree = tree
        if data.volatile_values and not all(
            data.witnesses.get(alias, {}).get("dataset") == source.id
            for alias, source in self.sources.items()
        ):
            raise OutsideCellLineage("This volatile projection has no captured input row for every relation.")
        if join := filtering_join(tree):
            self.filtering = FilteringJoin(tree, join, data, self.sources)
        self.aliases = [alias for alias, source in self.sources.items() if source.id == parent.id]
        if not self.aliases:
            raise Coverage("This output does not capture the selected input generation.")
        self.member = exp.or_(*(b.same(b.rowid(a), b.value(row)) for a in self.aliases))
        self.base = b.without(tree, "group", "having", "order", "limit", "offset", "distinct", "qualify")
        self.base.set("expressions", [exp.Star()])

    def layout(self, shape):
        try:
            return resolve_layout(shape, self.context.datasets)
        except (UnsupportedReshape, KeyError) as error:
            raise Coverage(str(error)) from error

    def reshape_rows(self, data, source, spec, rows):
        if isinstance(spec, UnpivotColumns):
            witness = data.witnesses.get("input")
            if not witness or witness["dataset"] != source.id:
                raise OutsideCellLineage("This UNPIVOT generation has no captured input rows.")
            return f"SELECT rowid FROM {qi(data.relation)} WHERE {qi(witness['column'])} IN ({rows})"
        keys = (
            " AND ".join(
                f"o.{qi(data.stored(data.columns[i]['name']))} IS NOT DISTINCT FROM d.{qi(source.stored(n))}"
                for i, n in enumerate(spec.groups)
            )
            or "TRUE"
        )
        return (
            f"SELECT o.rowid FROM {qi(data.relation)} o WHERE EXISTS "
            f"(SELECT 1 FROM {qi(source.relation)} d WHERE d.rowid IN ({rows}) AND {keys})"
        )

    @staticmethod
    def original_column(data, name):
        return next((key for key, value in data.column_map.items() if value == name), name)

    def display(self, expression):
        return explained(Display(self, self.tree)(expression))

    def count(self, query):
        return self.cursor.execute(f"SELECT count(*) FROM ({sql(query)}) counted").fetchone()[0]

    def predicate(self, predicate, query, kind, *, evidence=False):
        # Read the original typed operands (including aggregates) from captured storage.
        operands = []
        for item in predicate.walk(prune=lambda e: isinstance(e, exp.AggFunc)):
            if isinstance(item, (exp.Column, exp.AggFunc)) and item not in operands:
                operands.append(item)
        fields = [o for o in operands if isinstance(o, exp.Column)] if evidence else []
        aliases = list(dict.fromkeys(c.table for c in fields if c.table in self.sources))
        projected = b.project(
            query, [predicate.copy(), *(o.copy() for o in operands), *(b.rowid(a) for a in aliases)]
        )
        record = self.cursor.execute(sql(projected.limit(1))).fetchone()
        if record is None:
            return None
        values = {sql(o): b.value(v) for o, v in zip(operands, record[1 : 1 + len(operands)], strict=True)}
        evaluated = predicate.transform(lambda e: values[sql(e)].copy() if sql(e) in values else e)
        return {
            "kind": kind,
            "condition": self.display(predicate),
            "evaluated": explained(evaluated),
            "result": record[0],
            **(
                {
                    "cells": cell_refs(
                        self, fields, dict(zip(aliases, record[1 + len(operands) :], strict=True))
                    )
                }
                if evidence
                else {}
            ),
        }

    def filtering_rejection(self, join):
        left, right = join.left.alias_or_name, join.right.alias_or_name
        details = []
        if left in self.aliases:
            selected = b.rowid(left).eq(b.value(self.row))
            pairs = join.matches(exp.Literal.number(1), selected)
            matched = self.cursor.execute(sql(pairs.limit(1))).fetchone()
            if bool(matched) == (join.kind == "SEMI"):
                before = exp.select("*").from_(join.left).where(selected)
                where = self.tree.args.get("where")
                if where and not self.count(before.where(where.this)):
                    reason = self.predicate(where.this, before, "where")
                    if right not in self.aliases:
                        return reason
                    details.append(f"The left row fails WHERE {reason['evaluated']}")
                else:
                    details.append("The left row is outside the returned page of rows")
            else:
                details.append(
                    "The left row has no matching comparison row"
                    if join.kind == "SEMI"
                    else "A matching comparison row excludes the left row"
                )
        if right in self.aliases:
            pairs = join.matches(exp.Literal.number(1), b.rowid(right).eq(b.value(self.row)))
            matched = self.cursor.execute(sql(pairs.limit(1))).fetchone()
            if not matched:
                details.append("The comparison row matches no left row")
            elif join.kind == "ANTI":
                details.append("The comparison row excludes its matching left rows")
            else:
                details.append("No matching left row survives the remaining selection")
        return {
            "kind": "filtering_join",
            "condition": f"{join.kind} JOIN ON {self.display(join.on)}",
            "evaluated": ". ".join(details),
            "result": False,
        }

    def rejection(self):
        if self.nested:
            return self.nested.rejection(self)
        if expanding(self.tree):
            condition = "The input occurrence produces a retained row of the projection"
            return {"kind": "expansion", "condition": condition, "evaluated": condition, "result": False}
        if self.filtering:
            return self.filtering_rejection(self.filtering)
        if reshape_input(self.tree) or (self.composed and parse_query(self.data.query).find(exp.Pivot)):
            condition = "The input row reaches a retained reshape output"
            return {"kind": "reshape", "condition": condition, "evaluated": condition, "result": False}
        if self.composed and not parse_query(self.data.query).find(exp.SetOperation):
            # A single projection CTE can discard the occurrence before its final SELECT.
            stages = [
                self.context.datasets[key]
                for key in self.data.dependencies.values()
                if key.startswith("set_stage_")
            ]
            if (
                len(stages) == 1
                and self.parent.id in stages[0].dependencies.values()
                and self.parent.id not in self.data.dependencies.values()
            ):
                inner = Matcher(self.context, self.cursor, stages[0], self.parent, self.row, stage=True)
                probe, params, meta = inner.match()
                if not self.cursor.execute(probe + " LIMIT 1", params).fetchone():
                    return meta.get("reason") or inner.rejection()
            condition = "The input occurrence reaches a retained row of the nested query"
            return {"kind": "selection", "condition": condition, "evaluated": condition, "result": False}
        if self.composed or (
            isinstance(self.tree, exp.SetOperation)
            and any(self.tree.args.get(k) for k in ("limit", "offset"))
        ):
            return {
                "kind": "set",
                "condition": "Set membership",
                "evaluated": "An occurrence from this input reaches the final set result",
                "result": False,
            }
        if isinstance(self.tree, exp.Union):
            raise Coverage("The stored union has no matching output for this input occurrence.")
        if isinstance(self.tree, (exp.Intersect, exp.Except)):
            if isinstance(self.tree, exp.Intersect):
                condition = (
                    "This input occurrence has a partner in the other input"
                    if self.tree.args.get("distinct") is False
                    else "The tuple occurs in both inputs"
                )
            elif "left" in self.sides:
                condition = (
                    "This left occurrence survives exclusion"
                    if self.tree.args.get("distinct") is False
                    else "The left tuple is absent from the right input"
                )
            else:
                condition = "The row comes from the left input of EXCEPT"
            operator = set_operation(self.tree)
            return {
                "kind": operator,
                "condition": operator.upper(),
                "evaluated": condition,
                "result": False,
            }
        sample = self.tree.find(exp.TableSample)
        page = self.tree.args.get("limit") or self.tree.args.get("offset")
        if (
            sample
            and self.data.witnesses
            and len(self.sources) == 1
            and not any(self.tree.args.get(k) for k in ("where", "joins", "qualify"))
            # An empty expansion drops the row before the page or the sample.
            and not has_expanding_macro(self.tree)
        ):
            # Like every selection reason, a statement that is false for the followed row.
            reason = "The input row belongs to the retained " + (
                "sample" if sample and not page else "output rows"
            )
            return {"kind": "selection", "condition": reason, "evaluated": reason, "result": False}
        if sample:
            raise Coverage("The sample and its other conditions have no separate rejection witnesses.")
        if len(self.aliases) == 1:
            return self.clause_rejection(self.aliases[0], self.member, page)
        reasons = []
        for alias in self.aliases:
            item = self.clause_rejection(alias, b.rowid(alias).eq(self.row), page)
            detail = f"{alias}: {item['evaluated']}"
            reasons.append(rejection_reason(item["condition"], detail, item.get("cells", [])))
        return combine(reasons)

    def clause_rejection(self, alias, member, page):
        before = b.without(self.base, "where").where(member)
        joins = self.tree.args.get("joins") or []
        # Absent witnesses already prove that no joined occurrence survived.
        # In particular, replaying an ASOF join could pick a different tied peer.
        join_only = joins and not any(
            self.tree.args.get(k) for k in ("where", "having", "qualify", "distinct", "limit", "offset")
        )
        if join_only or not exists(self, before):
            failures = join_failures(self, alias) if joins else []
            if len(joins) == 1 and len(self.sources) == 2 and len(self.aliases) == 1 and len(failures) == 1:
                join = joins[0]
                predicate = join.args.get("on")
                if isinstance(predicate, (exp.EQ, exp.NullSafeEQ)) and not join.args.get("side"):
                    other = next(data for key, data in self.sources.items() if key != alias)
                    columns = [c for c in predicate.find_all(exp.Column) if c.table == alias]
                    values = self.cursor.execute(
                        sql(
                            b.project(
                                exp.select()
                                .from_(b.table(self.parent.relation, alias))
                                .where(b.rowid(alias).eq(self.row)),
                                columns,
                            )
                        )
                    ).fetchone()
                    literals = {sql(c): b.value(v) for c, v in zip(columns, values, strict=True)}
                    return {
                        "kind": "join",
                        "condition": self.display(predicate),
                        "evaluated": self.display(predicate.transform(lambda e: literals.get(sql(e), e))),
                        "missing_node": other.node,
                        "missing_port": other.port,
                        "result": False,
                        "cells": failures[0]["cells"],
                    }
            return combine(failures)
        where = self.tree.args.get("where")
        if where and is_volatile(where):
            for term in conjuncts(where.this):
                if not is_volatile(term):
                    verdict = self.predicate(term, before, "where", evidence=True)
                    if verdict and verdict["result"] is not True:
                        return verdict
            return rejection_reason(
                self.display(where.this),
                "The occurrence failed the volatile WHERE predicate during execution.",
                cells(self, before, [where.this]),
            )
        selected = self.base.where(member)
        if where and not exists(self, selected):
            return self.predicate(where.this, before, "where", evidence=True)
        if has_expanding_macro(self.tree):
            generators = [
                m for m in self.tree.find_all(exp.Anonymous) if m.name.lower() == "generate_subscripts"
            ]
            if len(generators) == 1 and not page and not self.tree.args.get("qualify"):
                generator = generators[0]
                if not exists(
                    self, exp.select("*").from_(b.project(selected, [generator.copy()]).subquery())
                ):
                    return rejection_reason(
                        self.display(generator),
                        "The list produces no subscripts.",
                        cells(self, selected, [generator]),
                    )
        if (
            page
            and (self.data.witnesses or self.data.groups)
            and not self.tree.args.get("qualify")
            and not self.tree.args.get("distinct")
            and not has_expanding_macro(self.tree)
        ):
            if self.tree.args.get("order"):
                reason = page_reason(self, selected)
                if where and joins:
                    failed = before.where(exp.not_(exp.Is(this=where.this.copy(), expression=exp.true())))
                    predicate = self.predicate(where.this, failed, "where", evidence=True)
                    if predicate:
                        condition = f"WHERE {predicate['condition']}"
                        detail = f"{predicate['evaluated']} yields {predicate['result']} for a joined row."
                        return combine([rejection_reason(condition, detail, predicate["cells"]), reason])
                return reason
            clause = " ".join(
                self.display(self.tree.args[k]) for k in ("limit", "offset") if self.tree.args.get(k)
            )
            return {
                "kind": "selection",
                "condition": clause,
                "evaluated": f"This eligible occurrence belongs to the rows retained by {clause}",
                "result": False,
            }
        distinct = self.tree.args.get("distinct")
        if distinct and distinct.args.get("on") and self.data.witnesses:
            reason = "The input occurrence survives DISTINCT ON and the output selection"
            return {"kind": "selection", "condition": reason, "evaluated": reason, "result": False}
        if qualify := self.tree.args.get("qualify"):
            if self.tree.args.get("limit") or self.tree.args.get("offset"):
                raise Coverage("QUALIFY with LIMIT or OFFSET has no captured rejection reason.")
            condition = self.display(qualify.this)
            return {"kind": "qualify", "condition": condition, "evaluated": condition, "result": False}
        raise Coverage("No captured output row matches; this SQL selection is not yet covered.")

    def match(self):
        if self.nested:
            return self.nested.output_rows(dict.fromkeys(self.aliases, f"SELECT {int(self.row)}")), [], {}
        if self.composed:
            self.stages = {}
            query = self.stage_rows(self.data)
            if not query:
                return "SELECT NULL::BIGINT AS rowid WHERE FALSE", [], {}
            # Each stage is evaluated once and read by name: a recursive CTE chains
            # every iteration to the previous one, and inlining would repeat the chain.
            ctes = ", ".join(
                f"{name} AS MATERIALIZED ({rows})" for name, rows in self.stages.values() if rows
            )
            return (f"WITH {ctes} {query}" if ctes else query), [], {}
        if reshape_input(self.tree):
            query = self.reshape_rows(self.data, self.reshape_source, self.reshape, f"SELECT {int(self.row)}")
            return query, [], {"grouped": not isinstance(self.reshape, UnpivotColumns)}
        if isinstance(self.tree, exp.SetOperation):
            return self.set_operation()
        if self.filtering:
            inputs = dict.fromkeys(self.aliases, f"SELECT {int(self.row)}")
            return self.filtering.output_rows(self.data, inputs), [], {}
        witnesses = [
            w
            for w in self.data.witnesses.values()
            if w["dataset"] == self.parent.id and not w.get("selector")
        ]
        if witnesses:
            where = " OR ".join(f"{qi(w['column'])}=?" for w in witnesses)
            query = f"SELECT rowid FROM {qi(self.data.relation)} WHERE {where}"
            return query, [self.row] * len(witnesses), {}
        if self.tree.args.get("group") or outer_aggregates(self.tree):
            return self.grouped()
        if self.tree.args.get("distinct") and not self.tree.find(exp.Window):
            if self.tree.args.get("limit") or self.tree.args.get("offset"):
                raise Coverage("DISTINCT with LIMIT or OFFSET has no exact forward row mapping.")
            # DISTINCT ON keeps one row for each key: equal values do not tell which one.
            if self.tree.args["distinct"].args.get("on"):
                raise Coverage("DISTINCT ON has no exact forward row mapping.")
            # DISTINCT identifies a value tuple, including NULL, rather than an occurrence.
            values = b.project(self.base.where(self.member), self.tree.expressions)
            if len(values.expressions) != len(self.data.columns):
                raise Coverage("Expanding projections have no exact forward row mapping.")
            for index, expression in enumerate(values.expressions):
                expression = expression.this if isinstance(expression, exp.Alias) else expression
                values.expressions[index] = expression.copy().as_(f"v{index}")
            condition = " AND ".join(
                f"o.{qi(self.data.stored(c['name']))} IS NOT DISTINCT FROM v.v{i}"
                for i, c in enumerate(self.data.columns)
            )
            return (
                f"SELECT o.rowid FROM {qi(self.data.relation)} o WHERE EXISTS "
                f"(SELECT 1 FROM ({sql(values)}) v WHERE {condition})",
                [],
                {},
            )
        raise Coverage("This SQL step has no captured forward row witnesses.")

    def stage_rows(self, data):
        """Compose row-id relations through the stages executed for this generation."""
        if data.id == self.parent.id or not data.id.startswith("set_stage_"):
            return self.composed_rows(data)
        if data.id not in self.stages:
            # Inputs are composed first, so that each definition only reads earlier ones.
            rows = self.composed_rows(data)
            self.stages[data.id] = (f"_dp_stage_{len(self.stages)}", rows)
        name, rows = self.stages[data.id]
        return f"SELECT rowid FROM {name}" if rows else None

    def composed_rows(self, data):
        if data.id == self.parent.id:
            return f"SELECT {int(self.row)}::BIGINT AS rowid"
        if data is not self.data and not data.id.startswith("set_stage_"):
            return None
        tree = parse(data)
        if shape := reshape_input(tree):
            source, spec = self.layout(shape)
            rows = self.stage_rows(source)
            return self.reshape_rows(data, source, spec, rows) if rows else None
        if any(w.get("nested") for w in data.witnesses.values()):
            tree = qualify_columns(tree, self.context.datasets)
            sources = to_physical(tree, self.context.datasets)
            rows = {alias: self.stage_rows(source) for alias, source in sources.items()}
            return nested_proof(tree, data, sources).output_rows(rows) if any(rows.values()) else None
        if filtering_join(tree):
            tree = qualify_columns(tree, self.context.datasets)
            sources = to_physical(tree, self.context.datasets)
            join = FilteringJoin(tree, tree.args["joins"][0], data, sources)
            rows = {alias: self.stage_rows(source) for alias, source in sources.items()}
            return join.output_rows(data, rows) if any(rows.values()) else None
        if has_filtering_join(tree) and isinstance(tree, exp.Select):
            check_supported(tree, data.witnesses)
        inputs = set_inputs(tree, self.context.datasets)
        predicates = []
        if appended := self.appended_view(data, tree, inputs):
            return appended
        if data.witnesses and not any(w.get("selector") for w in data.witnesses.values()):
            for witness in data.witnesses.values():
                rows = self.stage_rows(self.context.datasets[witness["dataset"]])
                if rows:
                    predicates.append(f"o.{qi(witness['column'])} IN ({rows})")
        elif inputs:
            for side, source in inputs.items():
                if isinstance(tree, exp.Except) and side == "right":
                    continue
                rows = self.stage_rows(source)
                if not rows:
                    continue
                if data.append_boundary is not None:
                    offset = data.append_boundary if side == "right" else 0
                    predicates.append(f"o.rowid IN (SELECT rowid + {offset} FROM ({rows}) matched)")
                elif tree.args.get("distinct") is False:
                    if isinstance(tree, exp.Union):
                        raise OutsideCellLineage("This set stage has no captured append boundary.")
                    predicates.append(f"o.rowid IN ({Pairing(tree, data, inputs).output_rows(side, rows)})")
                else:
                    names = aligned_names(source, data, tree.args.get("by_name"))
                    equal = sql(equal_tuple(source, data, names))
                    predicates.append(
                        f"EXISTS (SELECT 1 FROM {qi(source.relation)} d WHERE {equal} AND d.rowid IN ({rows}))"
                    )
        elif tree.args.get("group") or tree.args.get("distinct") or outer_aggregates(tree):
            for name in dict.fromkeys(t.name for t in tree.find_all(exp.Table)):
                source = self.context.datasets[name]
                rows = self.stage_rows(source)
                if rows:
                    stage = Matcher(self.context, self.cursor, data, source, self.row, stage=True)
                    probe = exp.maybe_parse(rows, dialect="duckdb")
                    stage.member = exp.or_(*(b.rowid(alias).isin(query=probe) for alias in stage.aliases))
                    matched, _, _ = stage.match()
                    predicates.append(f"o.rowid IN ({matched})")
        elif generated_source(tree) or not tree.find(exp.Table):
            return None
        else:
            raise Coverage("This nested query has no captured row mapping.")
        if predicates:
            return f"SELECT o.rowid FROM {qi(data.relation)} o WHERE " + " OR ".join(predicates)
        return None

    def appended_view(self, data, tree, inputs):
        """Rows of a UNION ALL view, offset from each operand's rows as the view numbers them.

        The view computes each identity from its operand's row ID. Reading it would
        evaluate every operand, such as each iteration of a recursive CTE.
        """
        if (
            data.row_span is None
            or not inputs
            or not isinstance(tree, exp.Union)
            or tree.args.get("distinct") is not False
            or set(data.witnesses) != set(inputs)
        ):
            return None
        parts, offset = [], 0
        for source in inputs.values():
            rows = self.stage_rows(source)
            if rows:
                parts.append(f"SELECT rowid + {offset} AS rowid FROM ({rows}) operand")
            offset += source.count if source.row_span is None else source.row_span
        if offset != data.row_span:
            raise Coverage("The union view numbers its rows differently from its operands.")
        return " UNION ALL ".join(parts) or None

    def set_operation(self):
        bag = self.tree.args.get("distinct") is False
        if self.data.witnesses:
            witnesses = [self.data.witnesses[s] for s in self.sides if s in self.data.witnesses]
            where = " OR ".join(f"{qi(w['column'])}=?" for w in witnesses) or "FALSE"
            return (
                f"SELECT rowid FROM {qi(self.data.relation)} WHERE {where}",
                [self.row] * len(witnesses),
                {},
            )
        if bag and isinstance(self.tree, exp.Union):
            rows = [
                self.row if side == "left" else self.data.append_boundary + self.row for side in self.sides
            ]
            places = ", ".join("?" for _ in rows)
            return f"SELECT rowid FROM {qi(self.data.relation)} WHERE rowid IN ({places})", rows, {}
        if isinstance(self.tree, exp.Except) and "left" not in self.sides:
            # Right-hand rows only decide which left-hand tuples to exclude.
            return "SELECT NULL::BIGINT AS rowid WHERE FALSE", [], {}
        if bag:
            # INTERSECT ALL and EXCEPT ALL pair equal occurrences when traced.
            pairing = Pairing(self.tree, self.data, self.inputs)
            sides = [s for s in self.sides if s == "left" or isinstance(self.tree, exp.Intersect)]
            query = " UNION ".join(pairing.output_rows(side, str(int(self.row))) for side in sides)
            rows = [r[0] for r in self.cursor.execute(query).fetchall()]
            if not rows:
                return "SELECT NULL::BIGINT AS rowid WHERE FALSE", [], {}
            places = ", ".join("?" for _ in rows)
            return f"SELECT rowid FROM {qi(self.data.relation)} WHERE rowid IN ({places})", rows, {}
        names = aligned_names(self.parent, self.data, self.tree.args.get("by_name"))
        condition = equal_tuple(self.parent, self.data, names)
        query = (
            exp.select(b.rowid("o"))
            .from_(b.table(self.data.relation, "o"))
            .join(b.table(self.parent.relation, "d"), on=condition)
            .where(b.rowid("d").eq(b.value(self.row)))
        )
        return sql(query), [], {}

    def grouped(self):
        group = self.tree.args.get("group")
        keys, mask = group_storage(group, self.data.groups)
        # Keep key values in DuckDB, including collations and nested types. A joined
        # input occurrence may supply several key tuples or no tuple at all.
        selected = self.base.where(self.member)
        output_alias, probe_alias = uid("_dp_output_"), uid("_dp_probe_")
        output = exp.select(b.rowid(output_alias)).from_(b.table(self.data.relation, output_alias))
        if keys:
            # The followed occurrence reaches few distinct key tuples: hash them and probe
            # the output once. For grouping sets, each tuple is expanded to every stored
            # mask with its rolled-up keys nulled, as DuckDB stores them, so the match
            # stays an equi-join instead of comparing every output row to every tuple.
            names = [f"_dp_key_{i}" for i in range(len(keys))]
            probe = b.project(
                selected, [k.copy().as_(n, quoted=True) for (k, _), n in zip(keys, names, strict=True)]
            )
            equal = []
            if mask:
                masks = exp.select(b.column(mask)).from_(b.table(self.data.relation)).distinct()
                expanded = [b.column(mask, "_dp_masks").as_("_dp_mask", quoted=True)]
                for i, name in enumerate(names):
                    bit = exp.BitwiseAnd(
                        this=b.column(mask, "_dp_masks"), expression=b.value(mask_bit(len(keys), i))
                    )
                    rolled = exp.Case(
                        ifs=[exp.If(this=bit.neq(0), true=exp.Null())], default=b.column(name, "_dp_tuples")
                    )
                    expanded.append(rolled.as_(name, quoted=True))
                probe = (
                    exp.select(*expanded)
                    .from_(probe.subquery("_dp_tuples", copy=False))
                    .join(masks.subquery("_dp_masks", copy=False), join_type="cross")
                )
                equal.append(b.column(mask, output_alias).eq(b.column("_dp_mask", probe_alias)))
            equal.extend(
                b.same(b.column(column, output_alias), b.column(name, probe_alias))
                for (_, column), name in zip(keys, names, strict=True)
            )
            output = output.join(
                probe.distinct().subquery(probe_alias, copy=False), on=b.every(equal), join_type="semi"
            )
        else:
            output = output.where(b.exists(b.project(selected, [b.value(1)])))
        query = sql(output)
        metadata = {"grouped": True}
        having = self.tree.args.get("having")
        if having and not self.stage and not self.cursor.execute(query).fetchone():
            groups = self.cursor.execute(
                sql(b.project(selected, [k for k, _ in keys] or [b.value(1)]).distinct().limit(2))
            ).fetchall()
            if groups:
                if len(groups) > 1 or mask:
                    raise Coverage(
                        "This row enters several rejected groups; their rejection reasons are not yet covered."
                    )
                condition = b.every(
                    b.same(k.copy(), exp.convert(v)) for (k, _), v in zip(keys, groups[0], strict=False)
                )
                evaluation = b.without(self.tree, "having", "qualify", "order", "limit", "offset").where(
                    condition
                )
                reason = self.predicate(having.this, evaluation, "having")
                if reason and reason["result"] is not True:
                    metadata["reason"] = reason
        return query, [], metadata

    def group_details(self, row):
        if reshape_input(self.tree):
            spec, source = self.reshape, self.reshape_source
            group = []
            predicates = []
            for i, name in enumerate(spec.groups):
                column = qi(self.data.stored(self.data.columns[i]["name"]))
                recorded = f"SELECT {column} FROM {qi(self.data.relation)} WHERE rowid={int(row)}"
                predicates.append(f"{qi(source.stored(name))} IS NOT DISTINCT FROM ({recorded})")
                group.append(
                    {"expression": name, "value": clean(self.cursor.execute(recorded).fetchone()[0])}
                )
            count = self.cursor.execute(
                f"SELECT count(*) FROM {qi(source.relation)} WHERE " + (" AND ".join(predicates) or "TRUE")
            ).fetchone()[0]
            return {"group": group, "other_rows": max(0, count - 1)}
        group = self.tree.args.get("group")
        columns = list(self.data.groups.values())
        record = (
            self.cursor.execute(
                f"SELECT {', '.join(qi(c) for c in columns)} FROM {qi(self.data.relation)} WHERE rowid=?",
                [row],
            ).fetchone()
            if columns
            else []
        )
        stored = dict(zip(columns, record, strict=True))
        active = [
            (key, name)
            for key, name, omitted in captured_keys(group, self.data.groups, stored.__getitem__)
            if not omitted
        ]
        output = exp.select().from_(b.table(self.data.relation)).where(b.rowid().eq(row))
        selected = self.base.where(
            b.every(b.same(k.copy(), b.project(output, [b.column(name)]).subquery()) for k, name in active)
        )
        return {
            "other_rows": max(0, self.count(selected) - 1),
            "group": [{"expression": self.display(k), "value": clean(stored[name])} for k, name in active],
        }

    def join_details(self, row):
        if self.nested:
            return {}
        if self.composed:
            return {}
        if join := self.filtering:
            return {
                "conditions": [
                    {
                        "kind": "filtering_join",
                        "condition": f"{join.kind} JOIN ON {self.display(join.on)}",
                        "evaluated": verdict(join.kind),
                        "result": True,
                    }
                ]
            }
        conditions = []
        for join in self.tree.args.get("joins") or []:
            predicate = join.args.get("on")
            # A comma join with a table function is stored as `ON TRUE`.
            if predicate is not None and predicate != exp.true():
                conditions.append(sql(predicate))
        if not conditions:
            return {}
        values = {}
        for alias, witness in self.data.witnesses.items():
            identity = self.cursor.execute(
                f"SELECT {qi(witness['column'])} FROM {qi(self.data.relation)} WHERE rowid=?", [row]
            ).fetchone()[0]
            values[alias] = identity
        # DISTINCT captures no witness: the conditions are evaluated on the followed row itself.
        selected = b.without(self.base, "where").where(
            b.every(b.same(b.rowid(alias), b.value(identity)) for alias, identity in values.items())
            if values
            else self.member
        )
        return {
            "conditions": [
                self.predicate(j.args["on"], selected, "join")
                for j in self.tree.args.get("joins", [])
                if j.args.get("on") is not None
            ]
        }
