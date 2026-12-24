import {
  BadgeCheck,
  ChartColumn,
  Clock,
  Columns3,
  Eye,
  GitCommitHorizontal,
  Loader2,
  Maximize2,
  Minimize2,
  Play,
  ScrollText,
  Shapes,
  ShieldCheck,
  Table2,
  X,
} from "lucide-react";
import { useRef, useState } from "react";
import { Link } from "react-router";
import { withQuery } from "./api";
import { DatasetPicker } from "./DatasetPicker";
import type { PreviewState } from "./draftPreview";
import DraftPreviewView from "./DraftPreviewView";
import ExecutionError from "./ExecutionError";
import { executionFailures, wasBlocked } from "./executionFailures";
import { WarningBadge, warningCount } from "./ExecutionMessages";
import { ExportDownloadButton, useExportDownload } from "./ExportDownload";
import { nodeInterface, outputSource, type NodeInterface } from "./graph";
import { nodeLabel, useT } from "./i18n";
import ContributingRowsData from "./ContributingRowsData";
import type { ContributingRows, Cell } from "./lineageGraph";
import { localDefinitions, nodeCode, nodeLocation } from "./nodeCode";
import { displayNodeName } from "./nodeNames";
import { PartitionStrip } from "./PartitionControls";
import type { PartitionPage } from "./partitions";
import { failureMessage } from "./problems";
import { publishedDatasetUrl } from "./publishedDatasets";
import type { FailingRows } from "./results";
import ResultsChart from "./ResultsChart";
import ResultsColumns from "./ResultsColumns";
import ResultsData from "./ResultsData";
import ResultsLog from "./ResultsLog";
import ResultsSemantics from "./ResultsSemantics";
import ResultsTests, { declaredTests } from "./ResultsTests";
import { outputSemantics } from "./semantics";
import { loadSample, sampleFits, sampleKey, storeSample } from "./samples";
import { useShell } from "./shell";
import type {
  Documentation,
  FlowEdge,
  FlowNode,
  PreviewPage,
  RunNode,
  Snapshot,
  Statuses,
} from "./types";
import { useApiResource } from "./useApiResource";
import { useOptionalWorktree, usePartitionQuery } from "./worktree";

import {
  RESULT_TABS,
  TAB_LABELS,
  clock,
  computing,
  outputKey,
  seconds,
  type ResultsTab,
  type ResultsTarget,
  type RunState,
  type SaveProject,
} from "./results";

/**
 * What a node produced in the environment selected in the top bar: its rows,
 * columns, tests and the log of the run behind them. The inspector describes
 * the node; this panel only shows outcomes.
 */
export default function ResultsPanel({
  readOnly,
  user,
  snapshot,
  environment,
  node,
  fullNode,
  parent,
  prefix,
  signature,
  label,
  graphNodes,
  graphEdges,
  statuses,
  tab,
  hidden,
  maximized,
  onMaximize,
  onTab,
  onClose,
  onRun,
  onExplain,
  onColumnLineage,
  onSave,
  onSaveDocumentation,
  onAddFilter,
  onEditCode,
  preview,
  onRunAncestors,
  contributingRows,
  preferredPort,
  selectedCell,
  onClearContributions,
}: {
  contributingRows?: ContributingRows | null;
  preferredPort?: string;
  selectedCell?: Cell;
  onClearContributions?: () => void;
  readOnly: boolean;
  user: string;
  snapshot: Snapshot;
  environment: string;
  node: FlowNode;
  fullNode: string;
  parent?: string;
  prefix: string;
  signature: NodeInterface;
  label: string;
  graphNodes: FlowNode[];
  graphEdges: FlowEdge[];
  statuses: Statuses;
  tab: ResultsTab;
  hidden: boolean;
  maximized: boolean;
  onMaximize: (maximized: boolean) => void;
  onTab: (tab: ResultsTab) => void;
  onClose: () => void;
  /** Run the node with its ancestors, or only the ancestors its inputs come from. */
  onRun: (options?: { ancestors: true }) => void;
  onExplain: (cell: Cell) => void;
  onColumnLineage?: (node: string, port: string, column: string) => void;
  onSave: SaveProject;
  onSaveDocumentation: (
    change: (documentation: Documentation) => void,
  ) => Promise<unknown>;
  onAddFilter: (port: string, condition: string) => Promise<unknown>;
  onEditCode: (line?: number, fullNode?: string) => void;
  /** The preview of this node computed from samples of its inputs, if any. */
  preview: PreviewState | null;
  onRunAncestors: () => void;
}) {
  const t = useT();
  const [columnJump, setColumnJump] = useState<{
    dataset: string;
    name: string;
  } | null>(null);
  const maximizeButton = useRef<HTMLButtonElement>(null);
  const ports = signature.outputs;
  const exportNode = signature.kind === "export";
  const local = localDefinitions(snapshot, parent);
  const inputs = graphEdges
    .filter((edge) => edge.target === node.id)
    .map((edge) => {
      const source = graphNodes.find((n) => n.id === edge.source);
      return {
        node: prefix + edge.source,
        port: edge.source_handle,
        input: edge.target_handle,
        // The name shown on the canvas, as in the Inspector's input choices.
        label: source
          ? nodeLabel(
              source,
              nodeInterface(
                source,
                snapshot.parsed_templates,
                snapshot.bundle?.components,
                local,
              ),
              t,
            )
          : edge.source,
      };
    });
  const defaultTarget: ResultsTarget = contributingRows?.input.port
    ? { node: fullNode, port: contributingRows.input.port }
    : ports.length || !inputs.length
      ? {
          node: fullNode,
          port:
            preferredPort && ports.includes(preferredPort)
              ? preferredPort
              : ports[0] || "result",
        }
      : inputs[0];
  const [target, setTarget] = useState<ResultsTarget>(defaultTarget);
  // Follow a reconnected input, or fall back when its connection is removed.
  const connected = inputs.find((input) => input.input === target.input);
  if (
    target.input &&
    (!connected ||
      connected.node !== target.node ||
      connected.port !== target.port)
  )
    setTarget(connected || defaultTarget);
  else if (!ports.length && inputs.length && !target.input)
    setTarget(defaultTarget);
  const [failing, setFailing] = useState<FailingRows | null>(null);
  const storage = (next: ResultsTarget) =>
    sampleKey(user, snapshot.worktree.project, next.node, next.port);
  // The sample travels between outputs and inputs, to compare the same rows before and after.
  const [shownSample, setShownSample] = useState(() => ({
    environment,
    target: outputKey(target),
    ...loadSample(storage(target)),
  }));
  // A reconnected input restores its own sample instead of retaining the old schema's filter.
  if (shownSample.target !== outputKey(target)) {
    setShownSample({
      environment,
      target: outputKey(target),
      ...loadSample(storage(target)),
    });
    setFailing(null);
  } else if (shownSample.environment !== environment) {
    setShownSample({ ...shownSample, environment });
    setFailing(null);
  }
  // A component instance stores no rows: its outputs are those of nodes inside it.
  const stored = (item: { node: string; port: string }) =>
    snapshot.bundle
      ? outputSource(snapshot.bundle, item.node, item.port)
      : item;
  const datasetOf = (item: { node: string; port: string }) => {
    const source = stored(item);
    return statuses.nodes[source.node]?.outputs?.[source.port];
  };
  // The node whose run the panel tells: this node, or the one computing the shown output.
  const producer = stored({
    node: fullNode,
    port: target.input ? ports[0] || "result" : target.port,
  }).node;
  const worktree = useOptionalWorktree();
  const { openModal } = useShell();
  // The shown output, as people read it in the catalog.
  const published = worktree?.published.find(
    (output) => output.node === target.node && output.port === target.port,
  );
  const tabs: ResultsTab[] = [
    ...(preview ? (["preview"] as const) : []),
    ...RESULT_TABS.filter((key) =>
      key === "semantics"
        ? published
        : ports.length > 0 ||
          inputs.length > 0 ||
          key === "tests" ||
          key === "log",
    ),
  ];
  const shown = tabs.includes(tab)
    ? tab
    : (tab === "preview" || tab === "semantics") && tabs.includes("data")
      ? "data"
      : tabs[tabs.length - 1];
  const collector =
    snapshot.partitions?.[environment]?.nodes[producer]?.collect.length;
  const baseResult = statuses.nodes[producer];
  const downloadable =
    signature.kind !== "component" && !!signature.definition?.download;
  const exportDownload = useExportDownload(
    snapshot.worktree.id,
    environment,
    downloadable ? producer : null,
  );
  // A blocked collector waits for keys: retry those that failed rather than every key.
  const blocked = collector && baseResult?.error ? baseResult : undefined;
  const failedKeys = useApiResource<PartitionPage>(
    blocked
      ? withQuery(`/worktrees/${snapshot.worktree.id}/partitions`, {
          environment,
          status: "failed",
          limit: 1,
        })
      : null,
    { refresh: JSON.stringify([statuses.active?.id, blocked?.error]) },
  );
  const retryFailed = !!failedKeys.data?.entries.length;
  const runLabel = t(
    !collector ? "runNode" : retryFailed ? "partitionRunFailed" : "runFlow",
  );
  const runResult =
    collector && worktree
      ? () => {
          void worktree.run(
            undefined,
            retryFailed ? { partitions: { mode: "failed" } } : undefined,
          );
        }
      : () => onRun();
  const partition = usePartitionQuery(target.node, target.port);
  const partitionPreview = useApiResource<PreviewPage>(
    partition.manifest
      ? withQuery(
          `/worktrees/${snapshot.worktree.id}/preview/${encodeURIComponent(target.node)}`,
          { environment, port: target.port, limit: 1, ...partition },
        )
      : null,
    { refresh: JSON.stringify(statuses) },
  );
  const dataset = partition.manifest
    ? partitionPreview.data || undefined
    : datasetOf(target);
  const result =
    partition.manifest && !target.input
      ? {
          outputs: dataset ? { [target.port]: dataset } : {},
          results: partitionPreview.data?.results || [],
          error: partitionPreview.data?.error || null,
          error_detail: partitionPreview.data?.error_detail,
          result_run: dataset?.run,
        }
      : baseResult;
  // Include nested failures even when the component's first output succeeded.
  // Per-key failures and blocked collectors retain their partition-specific views.
  // A node without outputs shows its inputs, and still tells its own failure above them.
  const failures =
    (!target.input || !ports.length) && !partition.manifest && !collector
      ? executionFailures(statuses, fullNode)
      : [];
  const [logNode, setLogNode] = useState<string | null>(null);
  const logFailure =
    failures.find((failure) => failure.node === logNode) || failures[0];
  const logLocation =
    snapshot.bundle && logFailure
      ? nodeLocation(snapshot.bundle, logFailure.node)
      : null;
  const logSignature = logLocation
    ? nodeInterface(
        logLocation.node,
        snapshot.parsed_templates,
        snapshot.bundle?.components,
        localDefinitions(snapshot, logLocation.parent),
      )
    : signature;
  // A preview lacking some partitions is incomplete, as the banner below details.
  const datasetStatus = dataset?.incomplete ? "incomplete" : dataset?.status;
  const running = computing(statuses, fullNode);
  // The node's state in the run that produced the displayed rows, for the header.
  const generation = useApiResource<RunNode>(
    dataset
      ? `/runs/${encodeURIComponent(dataset.run)}/nodes/${encodeURIComponent(stored(target).node)}`
      : null,
  );
  const view =
    generation.data?.run.id === dataset?.run ? generation.data : null;
  const run = view?.run;
  const state = view?.node;
  const tests = declaredTests(signature, result?.results);
  const testResults = (result?.results || []).filter(
    (item) => item.origin.kind === "test",
  );
  const messages = (result?.results || []).filter(
    (item) => item.origin.kind !== "test",
  );
  const columns = dataset?.columns || [];
  const failed = testResults.filter((item) => item.status !== "ok").length;
  const showDataset = (next: ResultsTarget) => {
    setFailing(null);
    setTarget(next);
    const columns = datasetOf(next)?.columns;
    if (
      !columns ||
      !sampleFits(
        shownSample.sample,
        columns.map((c) => c.name),
        dataset?.columns.map((c) => c.name),
      )
    )
      setShownSample({
        environment,
        target: outputKey(next),
        ...loadSample(storage(next)),
      });
    else setShownSample({ ...shownSample, target: outputKey(next) });
  };
  const blockedNode = wasBlocked(statuses, fullNode);
  const failureCards = failures.map(({ node: failedNode, result: failure }) => {
    const sourceLocation =
      snapshot.bundle && nodeLocation(snapshot.bundle, failedNode);
    return (
      <ExecutionError
        key={`${failure.error_run}:${failedNode}`}
        failure={failure}
        node={failedNode}
        blocked={blockedNode}
        label={
          failedNode !== fullNode
            ? displayNodeName(snapshot.node_names?.[failedNode], failedNode, t)
            : undefined
        }
        environment={environment}
        currentSource={
          snapshot.bundle && sourceLocation
            ? nodeCode(
                snapshot.bundle,
                sourceLocation.node,
                sourceLocation.parent,
              )
            : ""
        }
        onEditCode={(line) => onEditCode(line, failedNode)}
        onLog={
          shown === "log" && failedNode === logFailure?.node
            ? undefined
            : () => {
                setLogNode(failedNode);
                onTab("log");
              }
        }
      />
    );
  });
  // Rows missing from a node without outputs are those of its ancestors: running them writes nothing.
  const ancestorsOnly = !ports.length && !!target.input && !collector;
  // How the Data and Chart tabs run the node and explain a missing result.
  const runState: RunState = {
    canEdit: !readOnly,
    active: !!statuses.active,
    starting: worktree?.starting,
    onRun: ancestorsOnly ? () => onRun({ ancestors: true }) : runResult,
    runLabel: ancestorsOnly ? t("runAncestors") : runLabel,
    hint: ancestorsOnly ? t("inputsNoResultHint") : undefined,
    reason: target.input ? undefined : blocked,
    failureShown: failures.length > 0,
  };
  // A single dataset needs no selector: name the input it comes from.
  const onlyInput = !ports.length && inputs.length === 1 ? inputs[0] : null;
  const meaning = published
    ? outputSemantics(snapshot.bundle, published).semantics
    : null;
  const defined = meaning
    ? meaning.measures.length + meaning.relationships.length
    : 0;
  const publishable =
    !readOnly && !target.input && ports.includes(target.port) && !published;
  // The tabs of the shown dataset start over on another output, environment or partition.
  const datasetKey = `${outputKey(target)}:${environment}:${JSON.stringify(partition)}`;
  return (
    <section
      className="preview-panel results-panel"
      id="data-preview"
      aria-label={t("results")}
      hidden={hidden}
      onKeyDown={(event) => {
        if (
          !maximized ||
          event.key !== "Escape" ||
          event.defaultPrevented ||
          // Popovers and menus handle their own dismissal first.
          (event.target as HTMLElement).closest(
            '[role="dialog"], [role="menu"], [role="listbox"]',
          )
        )
          return;
        event.preventDefault();
        event.stopPropagation();
        onMaximize(false);
        maximizeButton.current?.focus();
      }}
    >
      <header className="preview-header results-header">
        <div className="results-identity">
          <Table2 size={15} aria-hidden="true" />
          <strong title={label}>{label}</strong>
          {ports.length + inputs.length > 1 && (
            <DatasetPicker
              target={target}
              ports={ports.map((port) => ({
                port,
                count: datasetOf({ node: fullNode, port })?.count,
              }))}
              inputs={inputs.map((input) => ({
                ...input,
                count: datasetOf(input)?.count,
              }))}
              fullNode={fullNode}
              onSelect={showDataset}
            />
          )}
          {ports.length === 1 && !inputs.length && (
            <span className="results-port">{ports[0]}</span>
          )}
          {onlyInput && (
            <span className="results-port">
              {onlyInput.input} ← {onlyInput.label} · {onlyInput.port}
            </span>
          )}
          {running ? (
            <span className="badge running">
              <Loader2 size={11} className="spin" aria-hidden="true" />
              {t("running")}
            </span>
          ) : (
            datasetStatus && (
              <span className={`badge ${datasetStatus}`}>
                {t(datasetStatus)}
              </span>
            )
          )}
          {published && (
            <Link
              className="published-pill"
              to={publishedDatasetUrl(published.id)}
              title={`${published.name} · ${t("openInCatalog")}`}
            >
              <BadgeCheck size={12} aria-hidden="true" />
              {t("published")}
            </Link>
          )}
          {result?.error && dataset && (
            <span className="results-failure" title={failureMessage(t, result)}>
              {t("lastRunFailed")}
            </span>
          )}
          {dataset && (
            <span className="results-run muted">
              <Clock size={12} aria-hidden="true" />
              {t("runAt").replace(
                "{time}",
                clock(state?.finished || dataset.created),
              )}
              {state?.duration !== undefined && ` · ${seconds(state.duration)}`}
              {run && (
                <>
                  {" · "}
                  <GitCommitHorizontal size={12} aria-hidden="true" />
                  <code>{run.commit.slice(0, 7)}</code>
                </>
              )}
            </span>
          )}
        </div>
        <div className="results-actions">
          {dataset && (
            <span className="muted small">
              {dataset.count.toLocaleString()} {t("rows")} · {columns.length}{" "}
              {t("columns")}
            </span>
          )}
          {publishable && (
            <button
              className="button secondary small results-publish"
              title={t("publishHint")}
              onClick={() =>
                openModal({
                  kind: "publication",
                  worktree: snapshot.worktree.id,
                  node: target.node,
                  port: target.port,
                  label: ports.length > 1 ? `${label} ${target.port}` : label,
                  onReview: () => onTab("semantics"),
                })
              }
            >
              <BadgeCheck size={14} aria-hidden="true" />
              <span>{t("publish")}</span>
            </button>
          )}
          {exportNode && (
            <ExportDownloadButton
              state={exportDownload}
              onFailure={() => onTab("log")}
            />
          )}
          <button
            className="icon"
            title={runLabel}
            aria-label={runLabel}
            disabled={readOnly || worktree?.starting || !!statuses.active}
            aria-busy={worktree?.starting}
            onClick={runResult}
          >
            {worktree?.starting ? (
              <Loader2 size={15} className="spin" />
            ) : (
              <Play size={15} />
            )}
          </button>
          <button
            ref={maximizeButton}
            className="icon"
            title={
              maximized ? `${t("restoreResults")} (Esc)` : t("maximizeResults")
            }
            aria-label={t(maximized ? "restoreResults" : "maximizeResults")}
            aria-pressed={maximized}
            onClick={() => onMaximize(!maximized)}
          >
            {maximized ? (
              <Minimize2 size={15} aria-hidden="true" />
            ) : (
              <Maximize2 size={15} aria-hidden="true" />
            )}
          </button>
          <button
            className="icon"
            title={t("hidePreview")}
            aria-label={t("hidePreview")}
            onClick={onClose}
          >
            <X size={15} />
          </button>
        </div>
      </header>
      <PartitionStrip node={stored(target).node} port={target.port} />
      {dataset?.incomplete && (
        <div className="notice warning" role="status">
          {t("partitionIncomplete")
            .replace("{available}", String(dataset.incomplete.available))
            .replace("{total}", String(dataset.incomplete.total))}
        </div>
      )}
      <div className="tabs results-tabs" role="tablist">
        {tabs.map((key) => {
          const Icon = {
            preview: Eye,
            data: Table2,
            chart: ChartColumn,
            columns: Columns3,
            tests: ShieldCheck,
            log: ScrollText,
            semantics: Shapes,
          }[key];
          return (
            <button
              key={key}
              role="tab"
              className={`${shown === key ? "active" : ""} ${key === "preview" ? "draft-tab" : ""}`}
              aria-selected={shown === key}
              onClick={() => {
                setColumnJump(null);
                onTab(key);
              }}
            >
              <Icon size={14} aria-hidden="true" />
              {t(TAB_LABELS[key])}
              {key === "columns" && dataset && (
                <span className="tab-count">{columns.length}</span>
              )}
              {key === "semantics" && defined > 0 && (
                <span className="tab-count">{defined}</span>
              )}
              {key === "tests" && failed > 0 && <WarningBadge count={failed} />}
              {key === "log" && <WarningBadge count={warningCount(messages)} />}
            </button>
          );
        })}
      </div>
      {shown !== "preview" && failures.length > 0 && (
        <div className="execution-errors">{failureCards}</div>
      )}
      {shown === "preview" && preview ? (
        <DraftPreviewView
          key={preview.result ? "computed" : "pending"}
          preview={preview}
          canRun={!readOnly && !statuses.active && !worktree?.starting}
          running={!!statuses.active || !!worktree?.starting}
          inputName={(id) => displayNodeName(snapshot.node_names?.[id], id, t)}
          onRunAncestors={onRunAncestors}
        />
      ) : shown === "data" ? (
        <>
          {(!failures.length || dataset) &&
            (contributingRows ? (
              <ContributingRowsData
                key={JSON.stringify(contributingRows)}
                value={contributingRows}
                worktree={snapshot.worktree.id}
                environment={environment}
                onClose={() => onClearContributions?.()}
                onExplain={onExplain}
              />
            ) : (
              <ResultsData
                revealedColumn={
                  columnJump?.dataset === datasetKey
                    ? columnJump.name
                    : undefined
                }
                key={datasetKey}
                snapshot={snapshot}
                environment={environment}
                target={target}
                dataset={dataset}
                run={runState}
                sample={shownSample.sample}
                view={shownSample.view}
                failing={failing}
                tests={tests}
                onSample={(sample, view) => {
                  setShownSample({
                    environment,
                    target: outputKey(target),
                    sample,
                    view,
                  });
                  storeSample(storage(target), sample, view);
                }}
                onFailing={setFailing}
                selectedCell={selectedCell}
                onExplain={onExplain}
                onSave={onSave}
                onAddFilter={(condition) => onAddFilter(target.port, condition)}
                onEditCode={() => onEditCode()}
                inspected={{ node, parent, fullNode }}
              />
            ))}
        </>
      ) : shown === "chart" ? (
        <>
          {(!failures.length || dataset) && (
            <ResultsChart
              key={datasetKey}
              snapshot={snapshot}
              environment={environment}
              target={target}
              stored={stored(target)}
              dataset={dataset}
              run={runState}
              onSave={onSave}
            />
          )}
        </>
      ) : shown === "columns" ? (
        <ResultsColumns
          statuses={statuses}
          key={datasetKey}
          snapshot={snapshot}
          environment={environment}
          target={target}
          dataset={dataset}
          onLineage={
            onColumnLineage &&
            ((column) => onColumnLineage(target.node, target.port, column))
          }
          canEdit={!readOnly && !target.input}
          onSaveDocumentation={onSaveDocumentation}
          onColumn={(column) => {
            setColumnJump({ dataset: datasetKey, name: column });
            onTab("data");
          }}
        />
      ) : shown === "tests" ? (
        <ResultsTests
          snapshot={snapshot}
          environment={environment}
          node={node}
          parent={parent}
          fullNode={fullNode}
          tests={tests}
          result={result}
          refresh={JSON.stringify([statuses.active?.id, result])}
          canShowRows={!!dataset && dataset.status === "valid" && !exportNode}
          readOnly={readOnly}
          onShowRows={(test, count, output) => {
            showDataset({
              node: fullNode,
              // Failing rows come from the output the test checks.
              port:
                output && ports.includes(output)
                  ? output
                  : target.input
                    ? ports[0]
                    : target.port,
            });
            setFailing({ test, count });
            onTab("data");
          }}
          onEditCode={() => onEditCode()}
        />
      ) : shown === "semantics" && published ? (
        <ResultsSemantics
          key={published.id}
          snapshot={snapshot}
          environment={environment}
          published={published}
          canEdit={!readOnly}
          refresh={JSON.stringify([statuses.active?.id, result?.result_run])}
          onSave={onSave}
        />
      ) : (
        <ResultsLog
          snapshot={snapshot}
          environment={environment}
          fullNode={logFailure?.node || producer}
          exportNode={logSignature.kind === "export"}
          download={
            downloadable && (logFailure?.node || producer) === producer
              ? exportDownload
              : null
          }
          readOnly={readOnly}
          result={logFailure?.result || result}
          errorShown={!!logFailure}
          inputs={
            logFailure && logFailure.node !== producer
              ? []
              : inputs.map((input) => ({ ...input, ...stored(input) }))
          }
          statuses={statuses}
          onTests={() => onTab("tests")}
        />
      )}
    </section>
  );
}
