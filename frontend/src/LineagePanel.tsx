import {
  ArrowLeft,
  ChevronDown,
  ChevronRight,
  Columns3,
  Copy,
  GitBranch,
  Hash,
  Loader2,
  Table2,
  X,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useEffectEvent,
  useMemo,
  useRef,
  useState,
} from "react";
import { api, send, withQuery } from "./api";
import { formatValue } from "./graph";
import { useT } from "./i18n";
import {
  buildLineageGraph,
  cellId,
  evaluatedSelection,
  requestId,
  type ContributingRows,
  type Explanation,
  type Input,
  type LineageGraph,
  type LineageTarget,
  type Query,
  type TableLineage,
} from "./lineageGraph";
import { displayNodeName } from "./nodeNames";
import { useApiResource } from "./useApiResource";
import { isFinal, usePolling } from "./usePolling";
import { useLoadedWorktree } from "./worktree";
import {
  LineageSteps,
  TableSteps,
  roundedValue,
  type LineageMap,
} from "./LineageSteps";
import { ColumnLineage, ColumnList, ColumnMenu } from "./ColumnLineage";
import { ColumnImpact } from "./ColumnImpact";
import { RowImpact } from "./RowImpact";

export default function LineagePanel({
  target,
  onChange,
  onClose,
  onMap,
  onHover,
  onOpen,
  onRows,
  onLocate,
}: {
  target: LineageTarget;
  onChange: (target: LineageTarget) => void;
  onClose: () => void;
  /** Bring the explained value back in the Data grid. */
  onLocate: () => void;
  onMap: (map: LineageMap | null) => void;
  onHover: (node: string | null) => void;
  onOpen: (node: string) => void;
  onRows: (rows: ContributingRows) => void;
}) {
  const t = useT();
  const panel = useRef<HTMLElement>(null);
  // Opening from the inspector's actions unmounts the focused button.
  useEffect(() => {
    if (document.activeElement === document.body)
      panel.current?.querySelector<HTMLElement>("h2")?.focus();
  }, []);
  const { id: worktree, snapshot, environment } = useLoadedWorktree();
  const { data: tables, error } = useApiResource<TableLineage>(
    withQuery(`/worktrees/${worktree}/lineage/tables`, {
      node: target.node,
      port: target.port,
      direction: target.direction,
      environment,
    }),
    { refresh: snapshot.revision },
  );
  // Python parent cells followed from this panel; another cell hides the way back.
  const [parents, setParents] = useState<
    { from: LineageTarget; to: LineageTarget }[]
  >([]);
  const parent = parents.at(-1);
  const back =
    parent?.to.cell &&
    target.cell &&
    cellId(parent.to.cell) === cellId(target.cell)
      ? parent.from
      : undefined;
  const followCell = (next: LineageTarget) => {
    setParents((current) => [
      ...(back ? current : []),
      { from: target, to: next },
    ]);
    onChange(next);
  };
  // The explained value, once its trace is read: the last level names it.
  const [explained, setExplained] = useState<{
    cell: string;
    value: unknown;
    truncated: boolean;
  } | null>(null);
  const current =
    target.cell && explained?.cell === cellId(target.cell)
      ? explained
      : undefined;
  const value = current?.value;
  // The column level lists the columns of the output until a value is explained.
  const [choosing, setChoosing] = useState(false);
  const chooser = useRef<HTMLButtonElement>(null);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 2000);
    return () => clearTimeout(timer);
  }, [copied]);
  const explanation = useRef("");
  const name = displayNodeName(
    snapshot.node_names?.[target.node],
    target.node,
    t,
  );
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(explanation.current);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };
  return (
    <aside
      ref={panel}
      className="inspector lineage-panel"
      id="node-inspector"
      aria-label={t("lineage")}
      onKeyDown={(event) => {
        if (event.key === "Escape" && !event.defaultPrevented) {
          event.preventDefault();
          event.stopPropagation();
          onClose();
        }
      }}
    >
      <header className="lineage-header">
        {back && (
          <button
            className="icon"
            title={t("lineageBackToPython")}
            aria-label={t("lineageBackToPython")}
            onClick={() => {
              onChange(back);
              setParents((current) => current.slice(0, -1));
            }}
          >
            <ArrowLeft size={16} />
          </button>
        )}
        <h2 tabIndex={-1}>
          <span className="kind-icon">
            <GitBranch size={16} />
          </span>
          {t("lineage")}
        </h2>
        <div
          className="lineage-direction"
          role="group"
          aria-label={t("lineageDirection")}
        >
          {(["origin", "impact"] as const).map((direction) => (
            <button
              key={direction}
              className={target.direction === direction ? "active" : ""}
              aria-pressed={target.direction === direction}
              onClick={() => onChange({ ...target, direction })}
            >
              {t(direction === "origin" ? "lineageOrigin" : "lineageImpact")}
            </button>
          ))}
        </div>
        {target.cell && (
          <button
            className="icon"
            title={t(copied ? "lineageCopied" : "lineageCopy")}
            aria-label={t(copied ? "lineageCopied" : "lineageCopy")}
            onClick={() => void copy()}
          >
            <Copy size={15} />
          </button>
        )}
        <button
          className="icon"
          title={t("close")}
          aria-label={t("close")}
          onClick={onClose}
        >
          <X size={18} />
        </button>
      </header>
      <nav className="lineage-breadcrumb" aria-label={t("lineageLevels")}>
        <button
          className="lineage-crumb"
          aria-current={!target.cell && !target.column ? "page" : undefined}
          onClick={() =>
            onChange({ ...target, cell: undefined, column: undefined })
          }
        >
          <Table2 size={13} />
          {name}
          {target.port ? ` · ${target.port}` : ""}
        </button>
        <ChevronRight size={13} aria-hidden="true" />
        <button
          ref={chooser}
          className={`lineage-crumb ${target.cell ? "" : "chooser"}`}
          aria-current={target.column && !target.cell ? "page" : undefined}
          aria-haspopup={target.cell ? undefined : "menu"}
          aria-expanded={target.cell ? undefined : choosing}
          title={
            target.column && !target.cell ? t("lineageChooseColumn") : undefined
          }
          onClick={() =>
            target.cell
              ? onChange({
                  ...target,
                  cell: undefined,
                  column: target.cell.column,
                  direction: "origin",
                })
              : setChoosing((open) => !open)
          }
        >
          <Columns3 size={13} />
          {target.cell?.column || target.column || t("lineageChooseColumn")}
          {!target.cell && <ChevronDown size={12} aria-hidden="true" />}
        </button>
        {choosing && !target.cell && (
          <ColumnMenu
            target={target}
            anchor={chooser}
            onChoose={(port, column) => {
              setChoosing(false);
              onChange({
                node: target.node,
                port,
                column,
                direction: target.direction,
              });
            }}
            onClose={() => setChoosing(false)}
          />
        )}
        <ChevronRight size={13} aria-hidden="true" />
        {target.cell ? (
          <button
            className="lineage-crumb"
            aria-current="page"
            title={t("lineageShowValue")}
            onClick={onLocate}
          >
            <Hash size={12} />
            {`${t("lineageRow")} ${target.cell.row + 1}${value === undefined ? "" : ` = ${roundedValue(value)}${current?.truncated ? "…" : ""}`}`}
          </button>
        ) : (
          <span className="lineage-crumb placeholder">
            <Hash size={12} />
            {t("lineagePickValue")}
          </span>
        )}
      </nav>
      <div className="lineage-body">
        {error && (
          <div className="notice error" role="alert">
            {error}
          </div>
        )}
        {!tables && !error && (
          <div role="status">
            <Loader2 className="spin" size={18} />
            {t("loading")}
          </div>
        )}
        {tables &&
          (target.cell && target.direction === "impact" ? (
            <RowImpact
              key={JSON.stringify([worktree, environment, cellId(target.cell)])}
              target={target}
              onMap={onMap}
              onHover={onHover}
              onOpen={onOpen}
              onCell={(cell) =>
                followCell({
                  cell,
                  node: cell.node,
                  port: cell.port,
                  direction: "origin",
                })
              }
              onText={(text) => {
                explanation.current = text;
              }}
            />
          ) : target.cell ? (
            <ValueLineage
              key={JSON.stringify([worktree, environment, cellId(target.cell)])}
              target={target}
              tables={tables}
              onMap={onMap}
              onHover={onHover}
              onOpen={onOpen}
              onRows={onRows}
              onChange={followCell}
              onText={(text) => {
                explanation.current = text;
              }}
              onValue={(value, truncated) =>
                setExplained({ cell: cellId(target.cell!), value, truncated })
              }
              onImpact={() => onChange({ ...target, direction: "impact" })}
            />
          ) : target.column &&
            target.direction === "impact" &&
            tables.nodes[target.node]?.export ? (
            // An export is the end of a column: there is no use to list after it.
            <p className="lineage-column-summary">
              {t("lineageWrittenColumn")
                .replace("{node}", name)
                .replace("{column}", target.column)}
            </p>
          ) : target.column && target.direction === "impact" ? (
            <ColumnImpact
              key={JSON.stringify([
                worktree,
                environment,
                target.node,
                target.port,
                target.column,
              ])}
              target={target}
              onMap={onMap}
              onHover={onHover}
              onOpen={onOpen}
              onChange={onChange}
            />
          ) : target.column ? (
            <ColumnLineage
              target={target}
              tables={tables}
              onMap={onMap}
              onHover={onHover}
              onOpen={onOpen}
            />
          ) : (
            <>
              <TableSteps
                tables={tables}
                direction={target.direction}
                onMap={onMap}
                onHover={onHover}
                onOpen={onOpen}
              />
              <ColumnList target={target} onChange={onChange} />
            </>
          ))}
      </div>
    </aside>
  );
}

/** A long aggregate value arrives as a prefix: mark it as cut wherever it is shown. */
const shownValue = (result: Explanation) =>
  formatValue(result.value) + (result.value_length === undefined ? "" : "…");

function ValueLineage({
  target,
  tables,
  onMap,
  onHover,
  onOpen,
  onRows,
  onChange,
  onText,
  onValue,
  onImpact,
}: {
  target: LineageTarget;
  tables: TableLineage;
  onMap: (map: LineageMap | null) => void;
  onHover: (node: string | null) => void;
  onOpen: (node: string) => void;
  onRows: (rows: ContributingRows) => void;
  onChange: (target: LineageTarget) => void;
  onText: (text: string) => void;
  onValue: (value: unknown, truncated: boolean) => void;
  onImpact: () => void;
}) {
  const t = useT();
  const {
    id: worktree,
    environment,
    snapshot,
    statuses,
    starting,
  } = useLoadedWorktree();
  const cell = target.cell!;
  const cache = useRef(new Map<string, Explanation>());
  const stopped = useRef(false);
  const controller = useRef<AbortController | null>(null);
  const [graph, setGraph] = useState<LineageGraph | null>(null);
  const [choices, setChoices] = useState<Record<string, Input>>({});
  const [opened, setOpened] = useState(new Set<string>());
  const [revision, setRevision] = useState(0);
  const [pending, setPending] = useState(true);
  const [error, setError] = useState("");
  const [interrupted, setInterrupted] = useState(false);
  const interrupt = useCallback(() => {
    stopped.current = true;
    controller.current?.abort();
    setInterrupted(true);
    setPending(false);
    onMap(null);
  }, [onMap]);
  useEffect(() => {
    // The run is external state: cancel requests before any stale response can render.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (statuses.active || starting) interrupt();
  }, [statuses.active, starting, interrupt]);
  usePolling(
    useCallback(
      async (signal: AbortSignal) => {
        try {
          const result = await api<{ valid: boolean }>(
            withQuery(`/worktrees/${worktree}/generations/${cell.dataset}`, {
              environment,
            }),
            { signal },
          );
          if (!signal.aborted && !result.valid) {
            interrupt();
            return false;
          }
        } catch (e) {
          if (!signal.aborted && isFinal(e)) setError((e as Error).message);
          throw e;
        }
      },
      [worktree, environment, cell.dataset, interrupt],
    ),
    { interval: 2000, enabled: !error && !interrupted },
  );
  const read = useCallback(
    async (query: Query, signal?: AbortSignal) => {
      const key = requestId(query),
        cached = cache.current.get(key);
      if (cached) return cached;
      const result = await api<Explanation>(`/worktrees/${worktree}/lineage`, {
        ...send({ ...query, environment }),
        signal,
      });
      if (signal?.aborted || stopped.current)
        throw new DOMException("Aborted", "AbortError");
      cache.current.set(key, result);
      return result;
    },
    [worktree, environment],
  );
  useEffect(() => {
    if (stopped.current) return;
    const abort = new AbortController();
    controller.current = abort;
    setPending(true);
    setError("");
    void buildLineageGraph(
      cell,
      choices,
      opened,
      (query) => read(query, abort.signal),
      tables,
      // The first trace shows each step as it arrives; a later change replaces a whole trace.
      (partial) => {
        if (!abort.signal.aborted)
          setGraph((current) => (current?.complete ? current : partial));
      },
    )
      .then((result) => {
        if (!abort.signal.aborted) setGraph(result);
      })
      .catch((e) => {
        if (!abort.signal.aborted) {
          setGraph(null);
          setError(e.message);
        }
      })
      .finally(() => {
        if (!abort.signal.aborted) setPending(false);
      });
    return () => abort.abort();
  }, [cell, tables, choices, opened, revision, read]);
  const map = useMemo(() => {
    const result: LineageMap = {};
    for (const entry of graph?.entries || []) {
      const node = entry.result.node;
      if (node) result[node] ??= { value: entry.result.value };
      for (const child of entry.children) {
        if (child.input.node)
          result[child.input.node] ??= { value: child.input.value };
        if (child.deferred && child.input.node) {
          const pending = [child.input.node],
            visited = new Set<string>();
          while (pending.length) {
            const node = pending.pop()!;
            if (visited.has(node)) continue;
            visited.add(node);
            result[node] ??= {};
            pending.push(
              ...tables.edges
                .filter((e) => e.target === node && !e.variable)
                .map((e) => e.source),
            );
          }
        }
      }
    }
    return result;
  }, [graph, tables]);
  useEffect(() => {
    onMap(interrupted || error ? null : map);
    return () => onMap(null);
  }, [map, interrupted, error, onMap]);
  const text = graph
    ? [
        `Run: ${graph.original.execution || ""}\nCommit: ${graph.original.commit || ""}\nEnvironment: ${environment}`,
        ...graph.entries.map(({ result }) =>
          [
            displayNodeName(
              snapshot.node_names?.[result.node || ""],
              result.node || "",
              t,
            ),
            `${result.column} = ${result.calculation?.formula || result.expression || shownValue(result)}`,
            `${result.calculation?.evaluated || ""} = ${shownValue(result)}`,
            ...(result.operands || []).map(
              (p) =>
                `${p.formula} = ${formatValue(p.value)} (${p.group_total ?? p.total})`,
            ),
            ...(result.calculation?.selection || []),
            ...evaluatedSelection(t, result.calculation),
            ...result.warnings,
          ].join("\n"),
        ),
      ].join("\n\n")
    : "";
  useEffect(() => {
    onText(text);
  }, [text, onText]);
  const original = graph?.original;
  const announce = useEffectEvent(onValue);
  useEffect(() => {
    if (original) announce(original.value, original.value_length !== undefined);
  }, [original]);
  if (interrupted)
    return (
      <div className="notice warning" role="alert">
        {t("lineageInterrupted")}
      </div>
    );
  const loading = (
    <div className="lineage-loading" role="status">
      <Loader2 className="spin" size={16} />
      {t("lineageLoading")}
    </div>
  );
  return (
    <>
      {error && (
        <div className="notice error" role="alert">
          {error}
          <button
            className="text-button"
            onClick={() => {
              setError("");
              setRevision((v) => v + 1);
            }}
          >
            {t("retry")}
          </button>
        </div>
      )}
      {pending && graph?.complete && loading}
      {graph && !error && (
        <LineageSteps
          graph={graph}
          tables={tables}
          read={read}
          pending={pending}
          onChoose={(id, input) =>
            setChoices((current) => ({ ...current, [id]: input }))
          }
          onExpand={(id) => setOpened((current) => new Set([...current, id]))}
          onHover={onHover}
          onOpen={onOpen}
          onRows={onRows}
          onParent={(cell) =>
            onChange({ ...target, node: cell.node || target.node, cell })
          }
        />
      )}
      {/* The steps traced so far stay above the next one being read. */}
      {pending && !graph?.complete && loading}
      {/* Nothing is upstream of a source value: its row can be followed the other way. */}
      {graph && !error && graph.original.kind === "source" && (
        <p className="lineage-hint">
          {t("lineageSourceHint")}{" "}
          <button className="text-button" onClick={onImpact}>
            {t("lineageFollowRow")}
          </button>
        </p>
      )}
    </>
  );
}
