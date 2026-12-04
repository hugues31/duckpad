import {
  ArrowRight,
  ArrowUpRight,
  Boxes,
  Database,
  FileOutput,
  Filter,
  SquareFunction,
} from "lucide-react";
import { Fragment, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router";
import { api, withQuery } from "./api";
import { formatValue } from "./graph";
import { countLabel, useT } from "./i18n";
import {
  cellId,
  coverageMessage,
  evaluatedSelection,
  type Cell,
  type ContributingRows,
  type Entry,
  type Explanation,
  type Input,
  type LineageGraph,
  type Operand,
  type Query,
  type TableLineage,
} from "./lineageGraph";
import { nodeLocation } from "./nodeCode";
import { worktreeUrl } from "./navigation";
import { displayNodeName } from "./nodeNames";
import type { PartitionPage } from "./partitions";
import { useLoadedWorktree } from "./worktree";

export type LineageMap = Record<
  string,
  {
    value?: unknown;
    state?:
      | "kept"
      | "discarded"
      | "grouped"
      | "duplicated"
      | "written"
      | "unreached"
      | "unknown";
  }
>;
// Formulas stay SQL: a fixed decimal point, and small numbers keep their digits.
const ROUNDED = new Intl.NumberFormat("en", {
  maximumFractionDigits: 6,
  useGrouping: false,
});
export const roundedValue = (value: unknown) =>
  typeof value !== "number" || !Number.isFinite(value)
    ? formatValue(value)
    : value !== 0 && Math.abs(value) < 1e-4
      ? value.toPrecision(3)
      : ROUNDED.format(value);
const roundedExpression = (expression: string) =>
  expression
    .split(/('(?:[^']|'')*')/)
    .map((part, index) =>
      index % 2
        ? part
        : part.replace(/-?\b\d+\.\d{7,}(?:e[+-]?\d+)?/gi, (number) =>
            roundedValue(Number(number)),
          ),
    )
    .join("");
export function Value({ value }: { value: unknown }) {
  return <span title={formatValue(value)}>{roundedValue(value)}</span>;
}
const anchor = (id: string) => `lineage-${encodeURIComponent(id)}`;

/** The mark of a step on the rail: a calculation, a source, or a node that only carries. */
export function StepDot({ kind }: { kind: "computed" | "carried" | "source" }) {
  return (
    <span className="lineage-dot" aria-hidden="true">
      {kind === "computed" ? (
        <SquareFunction />
      ) : kind === "source" ? (
        <Database />
      ) : null}
    </span>
  );
}

export const componentPaths = (node: string) => {
  const path = node.split("::").slice(0, -1);
  return path.map((_, index) => path.slice(0, index + 1).join("::"));
};
export function ComponentHeading({
  node,
  onOpen,
}: {
  node: string;
  onOpen: (node: string) => void;
}) {
  const t = useT();
  const { snapshot } = useLoadedWorktree();
  const location = snapshot.bundle && nodeLocation(snapshot.bundle, node);
  const definition =
    snapshot.bundle?.components[location?.node.component || ""];
  return (
    <div className="lineage-component">
      <Boxes size={14} />
      <strong>
        {displayNodeName(snapshot.node_names?.[node]?.slice(-1), node, t)}
      </strong>
      <small>{definition?.name}</small>
      <button className="text-button" onClick={() => onOpen(node)}>
        {t("lineageOpenCanvas")} ↗
      </button>
    </div>
  );
}

/** Nested forks of a table path shown open, and the nodes an open branch may hold. */
const OPEN_FORKS = 2;
const OPEN_NODES = 6;

export function TableSteps({
  tables,
  direction,
  onMap,
  onHover,
  onOpen,
}: {
  tables: TableLineage;
  direction: "origin" | "impact";
  onMap: (map: LineageMap | null) => void;
  onHover: (node: string | null) => void;
  onOpen: (node: string) => void;
}) {
  const t = useT();
  const { snapshot, statuses } = useLoadedWorktree();
  const name = (node: string) =>
    displayNodeName(snapshot.node_names?.[node]?.slice(-1), node, t);
  useEffect(() => {
    onMap(Object.fromEntries(Object.keys(tables.nodes).map((id) => [id, {}])));
    return () => onMap(null);
  }, [tables, onMap]);
  const adjacent = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const e of tables.edges) {
      const [from, to] =
        direction === "origin" ? [e.target, e.source] : [e.source, e.target];
      map.set(from, [...(map.get(from) ?? []), to]);
    }
    return map;
  }, [tables, direction]);
  const seen = new Set<string>();
  const next = (id: string) => adjacent.get(id) ?? [];
  /** The nodes a branch would add, and the ones it ends on. */
  const reach = (id: string, found = new Set<string>()) => {
    if (seen.has(id) || found.has(id)) return found;
    found.add(id);
    for (const child of next(id)) reach(child, found);
    return found;
  };
  const reference = (id: string) => (
    <a key={id} className="lineage-reference" href={`#${anchor(id)}`}>
      {name(id)} ↗
    </a>
  );
  // The first input continues the path; each other one forks beside it, like a branch of a
  // Git graph. A node reached twice is shown on the path and referenced from the branch.
  const tree = (
    id: string,
    previous: string[] = [],
    depth = 0,
  ): React.ReactNode => {
    if (seen.has(id)) return reference(id);
    seen.add(id);
    const components = componentPaths(id);
    const item = tables.nodes[id];
    const [trunk, ...branches] = next(id);
    const rest = trunk === undefined ? null : tree(trunk, components, depth);
    return (
      <Fragment key={id}>
        {components
          .filter((c) => !previous.includes(c))
          .map((component) => (
            <ComponentHeading
              key={component}
              node={component}
              onOpen={onOpen}
            />
          ))}
        <div
          className={`lineage-table-step ${item?.source ? "is-source" : ""} ${components.length ? "in-component" : ""}`}
          id={anchor(id)}
          onMouseEnter={() => onHover(id)}
          onMouseLeave={() => onHover(null)}
        >
          <button
            className="text-button"
            onFocus={() => onHover(id)}
            onBlur={() => onHover(null)}
            onClick={() => onOpen(id)}
          >
            {name(id)}
          </button>
          {item?.error && <p className="notice warning">{item.error}</p>}
          {!!item?.variables.length && (
            <p className="muted small">
              {t("variables")}:{" "}
              {item.variables
                .map((v) => `${v.name}${v.node ? ` ← ${name(v.node)}` : ""}`)
                .join(", ")}
            </p>
          )}
          {branches.map((child) => {
            if (seen.has(child)) return reference(child);
            const added = [...reach(child)];
            const ends = added.filter((node) => !next(node).length);
            // A large project stays readable: forks open on two levels, and a long
            // branch waits folded, naming how much it holds and where it ends.
            if (
              added.length === 1 ||
              (depth < OPEN_FORKS && added.length <= OPEN_NODES)
            )
              return (
                <div key={child} className="lineage-branch">
                  {tree(child, components, depth + 1)}
                </div>
              );
            return (
              <details key={child} className="lineage-branch">
                <summary>
                  <span>
                    {countLabel(
                      t,
                      added.length,
                      "impactNodeOne",
                      "impactNodeMany",
                    )}
                  </span>
                  {!!ends.length && (
                    <span className="muted">
                      {direction === "origin" ? "←" : "→"}{" "}
                      {ends.slice(0, 3).map(name).join(", ")}
                      {ends.length > 3 && "…"}
                    </span>
                  )}
                </summary>
                {tree(child, components, depth + 1)}
              </details>
            );
          })}
        </div>
        {rest}
      </Fragment>
    );
  };
  const endpoints = Object.values(tables.nodes).filter((n) =>
    direction === "origin" ? n.source : n.export,
  );
  return (
    <>
      <h3>{t(direction === "origin" ? "lineageSources" : "lineageExports")}</h3>
      <div className="lineage-sources">
        {endpoints.map((item) => {
          const count = Object.values(
            statuses.nodes?.[item.id]?.outputs || {},
          )[0]?.count;
          return (
            <div
              key={item.id}
              onMouseEnter={() => onHover(item.id)}
              onMouseLeave={() => onHover(null)}
            >
              {direction === "origin" ? (
                <Database size={14} />
              ) : (
                <FileOutput size={14} />
              )}
              <strong>{name(item.id)}</strong>
              <Resource node={item.id} tables={tables} />
              {count !== undefined && (
                <small>
                  {count} {t("rows")}
                </small>
              )}
            </div>
          );
        })}
        {!endpoints.length && (
          <p className="muted">{t("lineageNoEndpoints")}</p>
        )}
      </div>
      <h3>
        {t(direction === "origin" ? "lineageUpstream" : "lineageDownstream")}
      </h3>
      <div className="lineage-table-path">
        {tables.seeds.map((seed) => (seen.has(seed) ? null : tree(seed)))}
      </div>
    </>
  );
}

function useResource(node: string, tables: TableLineage) {
  const { snapshot } = useLoadedWorktree();
  return Object.entries(tables.nodes[node]?.resource || {})
    .map(([key, value]) => {
      if (value === null || value === undefined || value === "") return null;
      if (key === "connection")
        return (
          snapshot.connections.find((c) => c.id === value)?.name ||
          String(value)
        );
      return typeof value === "object" ? JSON.stringify(value) : String(value);
    })
    .filter(Boolean)
    .join(" · ");
}

export function Resource({
  node,
  tables,
}: {
  node: string;
  tables: TableLineage;
}) {
  return <span className="muted small">{useResource(node, tables)}</span>;
}

export function LineageSteps({
  graph,
  tables,
  read,
  pending,
  onChoose,
  onExpand,
  onHover,
  onOpen,
  onRows,
  onParent,
}: {
  graph: LineageGraph;
  tables: TableLineage;
  read: (query: Query) => Promise<Explanation>;
  pending: boolean;
  onChoose: (id: string, input: Input) => void;
  onExpand: (id: string) => void;
  onHover: (node: string | null) => void;
  onOpen: (node: string) => void;
  onRows: (rows: ContributingRows) => void;
  onParent: (cell: Cell) => void;
}) {
  const t = useT();
  const { snapshot } = useLoadedWorktree();
  const entries = new Map(graph.entries.map((entry) => [entry.id, entry]));
  const seen = new Set<string>();
  const anchors = new Map<string, string>();
  const sources = (node: string) => {
    const pending = [node],
      visited = new Set<string>(),
      names: string[] = [];
    while (pending.length) {
      const id = pending.pop()!;
      if (visited.has(id)) continue;
      visited.add(id);
      if (tables.nodes[id]?.source)
        names.push(
          displayNodeName(snapshot.node_names?.[id]?.slice(-1), id, t),
        );
      else
        pending.push(
          ...tables.edges
            .filter((e) => e.target === id && !e.variable)
            .map((e) => e.source),
        );
    }
    return names.join(", ");
  };
  const render = (id: string, previous: string[] = []): React.ReactNode => {
    const entry = entries.get(id);
    if (!entry) return null;
    const node = entry.result.node || "";
    const name = displayNodeName(
      snapshot.node_names?.[node]?.slice(-1),
      node,
      t,
    );
    if (seen.has(id))
      return (
        <a
          className="lineage-reference"
          href={`#${anchor(anchors.get(id) || id)}`}
        >
          {name} · {entry.result.column} ↗
        </a>
      );
    const sameNode = graph.entries.filter(
      (other) => other.result.node === entry.result.node,
    );
    sameNode.forEach((other) => {
      seen.add(other.id);
      anchors.set(other.id, id);
    });
    // Steps inside the same node (CTEs) are shown above, not as inputs.
    const children = [
      ...new Map(
        sameNode
          .flatMap((other) => other.children)
          // An input still being read is already known by the node it comes from.
          .filter(
            (child) =>
              (entries.get(child.id)?.result.node ?? child.input.node) !== node,
          )
          .map((child) => [child.id, child]),
      ).values(),
    ];
    const components = componentPaths(node);
    return (
      <div key={id} className="lineage-chain">
        {components
          .filter((c) => !previous.includes(c))
          .map((component) => (
            <ComponentHeading
              key={component}
              node={component}
              onOpen={onOpen}
            />
          ))}
        <article
          id={anchor(id)}
          className={`lineage-step ${entry.result.kind === "source" ? "is-source" : "calculation"} ${entry.result.calculation?.passthrough ? "unchanged" : ""} ${components.length ? "in-component" : ""} ${id === graph.root ? "root" : ""}`}
          onMouseEnter={() => onHover(node)}
          onMouseLeave={() => onHover(null)}
        >
          <StepDot
            kind={
              entry.result.kind === "source"
                ? "source"
                : entry.result.calculation?.passthrough
                  ? "carried"
                  : "computed"
            }
          />
          <header>
            <button
              className="text-button"
              onFocus={() => onHover(node)}
              onBlur={() => onHover(null)}
              onClick={() => onOpen(node)}
            >
              {name}
            </button>
            {entry.result.calculation?.passthrough && (
              <span className="lineage-unchanged-label">
                {t("lineageUnchanged")}
              </span>
            )}
          </header>
          {sameNode.map((part) => (
            <StepDetails
              key={part.id}
              entry={part}
              tables={tables}
              read={read}
              pending={pending}
              onChoose={(input) => onChoose(part.id, input)}
              onRows={onRows}
              onParent={onParent}
            />
          ))}
        </article>
        {children.slice(1).map((child) => (
          <details
            className="lineage-branch"
            key={child.id}
            open={!child.deferred}
            onToggle={(event) => {
              if (event.currentTarget.open && child.deferred)
                onExpand(child.id);
            }}
          >
            <summary>
              <strong>
                {child.input.column} = <Value value={child.input.value} />
              </strong>
              <span className="muted">
                {displayNodeName(
                  snapshot.node_names?.[child.input.node || ""]?.slice(-1),
                  child.input.node || "",
                  t,
                )}
                {child.deferred && ` ← ${sources(child.input.node || "")}`}
              </span>
            </summary>
            {!child.deferred && render(child.id, components)}
          </details>
        ))}
        {children.length > 1 && (
          <p className="lineage-continues">
            <strong>
              {children[0].input.column} ={" "}
              <Value value={children[0].input.value} />
            </strong>
            {t("lineageContinues")}
          </p>
        )}
        {children[0] && render(children[0].id, components)}
      </div>
    );
  };
  return <div className="lineage-path">{render(graph.root)}</div>;
}

function StepDetails({
  entry,
  tables,
  read,
  pending,
  onChoose,
  onRows,
  onParent,
}: {
  entry: Entry;
  tables: TableLineage;
  read: (query: Query) => Promise<Explanation>;
  pending: boolean;
  onChoose: (input: Input) => void;
  onRows: (rows: ContributingRows) => void;
  onParent: (cell: Cell) => void;
}) {
  const t = useT();
  const worktree = useLoadedWorktree();
  const navigate = useNavigate();
  const { result } = entry;
  const resource = useResource(result.node || "", tables);
  const [page, setPage] = useState(result);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const listed =
    !result.operands &&
    result.complete &&
    (result.kind === "aggregate" ||
      result.kind === "window" ||
      result.kind === "pivot" ||
      (["union", "intersect", "except"].includes(result.kind ?? "") &&
        result.total > 1) ||
      !!result.groups);
  // A plain sum reads as one equation: its values, then its total.
  const summed =
    listed &&
    !result.groups &&
    result.calculation?.operation === "sum" &&
    !result.calculation.evaluated;
  const replay = async () => {
    if (!result.replay) return;
    setBusy(true);
    try {
      const value = result.replay,
        key = value.partitions.keys![0];
      let cursor: string | undefined;
      do {
        const page = await api<PartitionPage>(
          withQuery(`/worktrees/${worktree.id}/partitions`, {
            environment: worktree.environment,
            node: value.node,
            search: String(key.value),
            cursor,
          }),
        );
        const found = page.entries.find(
          (e) => e.key.type === key.type && e.key.value === key.value,
        );
        if (found) {
          worktree.selectPartition(found);
          // The run interrupts this exploration: show the node it recomputes.
          navigate(
            worktreeUrl(worktree.id, "flow", worktree.environment, {
              node: value.node,
            }),
          );
          await worktree.run(value.node, { partitions: value.partitions });
          return;
        }
        cursor = page.next_cursor || undefined;
      } while (cursor);
      throw new Error(t("partitionReplayMissing"));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      {result.kind === "python" && <p>{t("pythonOpaque")}</p>}
      <div className="lineage-formula">
        <strong>{result.column}</strong>
        {result.calculation && !result.calculation.passthrough ? (
          <>
            {" "}
            <span className="equals">=</span>{" "}
            <code>{result.calculation.formula}</code>
          </>
        ) : (
          <>
            {" "}
            <span className="equals">=</span>{" "}
            <strong>
              <Value value={result.value} />
              {result.value_length !== undefined && "…"}
            </strong>
          </>
        )}
      </div>
      {result.calculation?.operation === "column" &&
        entry.children.map(({ id, input }) => {
          const node = input.node || "";
          const source = [
            displayNodeName(worktree.snapshot.node_names?.[node], node, t),
            input.port,
            input.column,
          ]
            .filter(Boolean)
            .join(" · ");
          return (
            <p key={id} className="lineage-source-location muted small">
              {result.calculation?.passthrough
                ? t("lineageCarriedFrom").replace("{source}", source)
                : source}
            </p>
          );
        })}
      {result.calculation && !result.calculation.passthrough && !summed && (
        <div
          className="lineage-equation"
          title={`${result.calculation.evaluated || result.calculation.formula} = ${formatValue(result.value)}`}
        >
          <code>
            {roundedExpression(
              result.calculation.evaluated || result.calculation.formula,
            )}
          </code>{" "}
          ={" "}
          <strong>
            <Value value={result.value} />
            {result.value_length !== undefined && "…"}
          </strong>
        </div>
      )}
      {!!result.calculation?.selection?.length && (
        <p className="lineage-selection">
          <Filter size={11} aria-hidden="true" />
          <span>{result.calculation.selection.join(" · ")}</span>
          {!!evaluatedSelection(t, result.calculation).length && (
            <span className="evaluated">
              <ArrowRight size={10} aria-hidden="true" />
              {evaluatedSelection(t, result.calculation).join(" · ")}
            </span>
          )}
        </p>
      )}
      {(result.kind === "semi" ||
        result.kind === "anti" ||
        result.calculation?.context_role) &&
        !!result.context_total && (
          <details className="lineage-comparison">
            <summary>
              {t(
                result.calculation?.context_role === "draws"
                  ? "lineageContributingRows"
                  : "lineageRowsDependOn",
              )}{" "}
              ({result.context_total})
            </summary>
            {((page.offset || 0) === 0
              ? result.context
              : page.contributions
            )?.map((input) => (
              <div key={cellId(input)}>
                <button
                  className="text-button"
                  disabled={pending || busy}
                  onClick={() => onParent(input)}
                >
                  {displayNodeName(
                    worktree.snapshot.node_names?.[input.node || ""],
                    input.node || "",
                    t,
                  )}
                  {" · "}
                  {input.column}
                  {" · "}
                  {t("lineageRow")} {input.row + 1} ={" "}
                  <Value value={input.value} />
                </button>
              </div>
            ))}
            {(["previous", "next"] as const).map((direction) => {
              const offset =
                (page.offset || 0) +
                (direction === "next" ? 1 : -1) * page.page_size;
              if (offset < 0 || offset >= result.context_total) return null;
              return (
                <button
                  className="text-button"
                  key={direction}
                  disabled={pending || busy}
                  onClick={() => {
                    setBusy(true);
                    void read({ ...entry.query, context: true, offset })
                      .then(setPage)
                      .catch((e) => setError(e.message))
                      .finally(() => setBusy(false));
                  }}
                >
                  {t(direction)}
                </button>
              );
            })}
          </details>
        )}
      {result.kind === "source" && (
        <p className="lineage-source-location muted small">
          {[resource, `${t("lineageRow")} ${result.row + 1}`]
            .filter(Boolean)
            .join(" · ")}
        </p>
      )}
      {!result.complete && (
        <div className="notice warning">
          <strong>
            {t(
              result.coverage_category
                ? coverageMessage[result.coverage_category]
                : "partial",
            )}
          </strong>
          {result.warnings.map((w) => (
            <p key={w}>{w}</p>
          ))}
        </div>
      )}
      {result.operands?.map(
        (operand) =>
          operand.aggregate && (
            <Contributions
              key={operand.id}
              query={{ ...entry.query, operand: operand.id }}
              initial={operand}
              label={operand.formula}
              read={read}
              onChoose={onChoose}
              onRows={onRows}
              disabled={pending}
              followed={entry.children[0]?.input}
            />
          ),
      )}
      {listed &&
        (result.total > 0 || result.calculation?.context_role !== "draws") && (
          <Contributions
            query={entry.query}
            initial={result}
            read={read}
            onChoose={onChoose}
            onRows={onRows}
            disabled={pending}
            followed={entry.children[0]?.input}
          />
        )}
      {!!result.parents?.length && (
        <div className="lineage-parents">
          <p>{t("pythonCapturedParents")}</p>
          <p>{t("pythonParentHint")}</p>
          {page.parents?.map((parent) => (
            <details key={parent.dataset} open>
              <summary>
                {displayNodeName(
                  worktree.snapshot.node_names?.[parent.node],
                  parent.node,
                  t,
                )}{" "}
                · {parent.port}
              </summary>
              <table>
                <thead>
                  <tr>
                    {parent.columns.map((c) => (
                      <th key={c.name}>{c.name}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {parent.rows.map((row) => (
                    <tr key={row.row}>
                      {row.values.map((value, index) => (
                        <td key={index}>
                          <button
                            className="text-button"
                            aria-label={t("pythonParentCell")
                              .replace("{column}", parent.columns[index].name)
                              .replace("{row}", String(row.row + 1))}
                            onClick={() =>
                              onParent({
                                dataset: parent.dataset,
                                node: parent.node,
                                port: parent.port,
                                row: row.row,
                                column: parent.columns[index].name,
                              })
                            }
                          >
                            <Value value={value} />
                          </button>
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </details>
          ))}
          {Math.max(...(page.parents || []).map((p) => p.count), 0) >
            (page.offset || 0) + page.page_size && (
            <button
              className="text-button"
              disabled={busy}
              onClick={() => {
                setBusy(true);
                void read({
                  ...entry.query,
                  offset: (page.offset || 0) + page.page_size,
                })
                  .then(setPage)
                  .catch((e) => setError(e.message))
                  .finally(() => setBusy(false));
              }}
            >
              {t("next")}
            </button>
          )}
        </div>
      )}
      {result.origin && (
        <p>
          {t("partitionOrigin")}: {String(result.origin.partition.key.value)} ·{" "}
          {t("partitionProducingRun")}: {result.origin.run}
        </p>
      )}
      {!!result.partition_groups?.length && (
        <p>
          {t("partitionContributors")}:{" "}
          {result.partition_groups
            .map((g) => `${String(g.partition.key.value)} (${g.rows})`)
            .join(", ")}
        </p>
      )}
      {result.replay && (
        <div>
          <p>
            {t("partitionOriginUnavailable").replace(
              "{key}",
              String(result.origin?.partition.key.value),
            )}
          </p>
          {worktree.canEdit && (
            <button
              className="text-button"
              disabled={busy || !!worktree.statuses.active || worktree.starting}
              onClick={() => void replay()}
            >
              {t("partitionRunToExplain")}
            </button>
          )}
          <p>{t("partitionReplayHint")}</p>
        </div>
      )}
      {error && (
        <div className="notice error" role="alert">
          {error}
        </div>
      )}
    </>
  );
}

function Contributions({
  query,
  initial,
  label,
  read,
  onChoose,
  onRows,
  disabled,
  followed,
}: {
  followed?: Input;
  query: Query;
  initial: Explanation | Operand;
  label?: string;
  read: (query: Query) => Promise<Explanation>;
  onChoose: (input: Input) => void;
  onRows: (rows: ContributingRows) => void;
  disabled: boolean;
}) {
  const t = useT();
  const { snapshot } = useLoadedWorktree();
  const [page, setPage] = useState(initial);
  const [items, setItems] = useState(initial.contributions);
  const [expanded, setExpanded] = useState(false);
  const [group, setGroup] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const load = async (offset: number, nextGroup = group) => {
    setBusy(true);
    setError("");
    try {
      const result = await read({
        ...query,
        offset,
        page_size: 100,
        group: nextGroup,
      });
      setPage(result);
      setItems((current) =>
        offset ? [...current, ...result.contributions] : result.contributions,
      );
      setGroup(nextGroup);
      setExpanded(true);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const groups = "groups" in page ? page.groups : undefined;
  const operation =
    "operation" in initial ? initial.operation : initial.calculation?.operation;
  const rowInputs =
    group === undefined && "first_inputs" in initial && initial.first_inputs
      ? initial.first_inputs
      : items;
  const datasets = new Map(rowInputs.map((item) => [item.dataset, item]));
  return (
    <div className={`lineage-contributions ${label ? "operand" : ""}`}>
      {label && (
        <div className="lineage-operand">
          <code>{label}</code> ={" "}
          <strong>
            <Value value={initial.value} />
          </strong>
        </div>
      )}
      {group !== undefined && (
        <button
          className="text-button"
          disabled={busy || disabled}
          onClick={() => {
            setGroup(undefined);
            setPage(initial);
            setItems(initial.contributions);
            setExpanded(false);
          }}
        >
          {t("lineageAllGroups")}
        </button>
      )}
      {groups ? (
        <>
          <div className="lineage-values groups">
            {groups.map((g) => (
              <button
                key={g.key}
                className="lineage-value"
                aria-label={`${t("lineageShowRows")}: ${formatValue(g.value)} (${g.rows})`}
                title={t("lineageShowRows")}
                disabled={busy || disabled}
                onClick={() => void load(0, g.key)}
              >
                <Value value={g.value} /> <small>× {g.rows}</small>
              </button>
            ))}
          </div>
          <div className="lineage-actions">
            {groups.length < page.total && (
              <button
                className="text-button"
                disabled={busy || disabled}
                onClick={() =>
                  void load(
                    ("offset" in page ? Number(page.offset) : 0) +
                      groups.length,
                  )
                }
              >
                {t("next")}
              </button>
            )}
            <span className="muted">{t("lineageShowRows")}</span>
          </div>
        </>
      ) : (
        <>
          <div className={`lineage-values ${label ? "" : "lineage-equation"}`}>
            {/* Counted rows are listed by one of their columns: name it. */}
            {operation !== "sum" &&
              new Set(items.map((item) => item.column)).size === 1 && (
                <span className="lineage-values-label">{items[0].column}</span>
              )}
            {items.slice(0, expanded ? undefined : 5).map((input, index) => (
              <Fragment key={cellId(input)}>
                {index > 0 && operation === "sum" && <span>+</span>}
                <button
                  className="lineage-value"
                  aria-pressed={
                    !!followed && cellId(followed) === cellId(input)
                  }
                  title={`${input.column}: ${formatValue(input.value)}`}
                  disabled={disabled}
                  onClick={() => onChoose(input)}
                >
                  <Value value={input.value} />
                </button>
              </Fragment>
            ))}
            {!expanded && page.total > 5 && (
              <span className="muted">
                {t("lineageMore").replace("{count}", String(page.total - 5))}
              </span>
            )}
            {operation === "sum" && (
              <strong>
                = <Value value={initial.value} />
              </strong>
            )}
          </div>
          <div className="lineage-actions">
            {page.total > 5 && (
              <button
                className="text-button"
                disabled={busy || disabled}
                onClick={() => {
                  if (expanded) setExpanded(false);
                  else if (items.length > 5 || items.length >= page.total)
                    setExpanded(true);
                  else void load(items.length);
                }}
              >
                {t(
                  expanded ? "lineageHideValues" : "lineageShowValues",
                ).replace("{count}", String(page.total))}
              </button>
            )}
            {expanded && items.length < page.total && (
              <button
                className="text-button"
                disabled={busy || disabled}
                onClick={() => void load(items.length)}
              >
                {t("next")} · {items.length} / {page.total}
              </button>
            )}
            {[...datasets.values()].map((input) => (
              <button
                className="text-button"
                key={input.dataset}
                disabled={disabled}
                onClick={() => onRows({ query: { ...query, group }, input })}
              >
                {datasets.size === 1
                  ? countLabel(
                      t,
                      page.total,
                      "lineageOpenRow",
                      "lineageOpenRows",
                    )
                  : [
                      t("lineageShowRows"),
                      displayNodeName(
                        snapshot.node_names?.[input.node || ""],
                        input.node || "",
                        t,
                      ),
                      input.port,
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                <ArrowUpRight size={12} />
              </button>
            ))}
            {page.total > 1 && (
              <span className="muted">{t("lineageChooseValue")}</span>
            )}
          </div>
        </>
      )}
      {error && (
        <div className="notice error" role="alert">
          {error}
        </div>
      )}
    </div>
  );
}
