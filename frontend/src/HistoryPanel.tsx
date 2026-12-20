import {
  AlertCircle,
  ArrowRight,
  Check,
  Clock,
  GitBranch,
  GitCommitHorizontal,
  GitCompareArrows,
  Play,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { withQuery } from "./api";
import AskAssistant from "./AskAssistant";
import CommitRow from "./CommitRow";
import { RunNodeSql } from "./ExecutedSql";
import ExecutionMessages, {
  WarningBadge,
  warningCount,
} from "./ExecutionMessages";
import type { GitTag } from "./gitTypes";
import { countLabel, useT } from "./i18n";
import { Modal } from "./modals";
import { runApprovalUrl, worktreeUrl } from "./navigation";
import NewTagModal from "./NewTagModal";
import { displayNodeName } from "./nodeNames";
import { PartitionHistory } from "./PartitionHistory";
import { failureMessage } from "./problems";
import { RunPreparation } from "./PythonEnvironmentStatus";
import { clock } from "./results";
import { RunConfiguration } from "./RunConfiguration";
import RunRequester from "./RunRequester";
import { EXTERNAL_OUTCOME_LABELS } from "./runSummary";
import TagBadges from "./TagBadges";
import type { Run, RunSummary, Snapshot } from "./types";
import { useApiResource } from "./useApiResource";
import { useGitHistory } from "./useGitHistory";
import { useRunHistory } from "./useRunHistory";
import { useOptionalWorktree } from "./worktree";
import { VariableValues } from "./VariableFields";

/** The name of a followed element: a node by its label, other elements by their identifier. */
function entityName(snapshot: Snapshot | null | undefined, entity: string) {
  const node = entity.match(/^(?:component\/([^/]+)\/)?node\/(.+)$/);
  if (node && snapshot?.bundle) {
    const graph = node[1]
      ? snapshot.bundle.components?.[node[1]]
      : snapshot.bundle.flow;
    const found = graph?.nodes.find((item) => item.id === node[2]);
    if (found) return found.label || found.id;
  }
  return entity.slice(entity.lastIndexOf("/") + 1);
}

/** The node parameters using each variable of a run, as "Node · parameter". */
function boundParameters(run: Run) {
  const result: Record<string, string[]> = Object.create(null);
  const add = (name: string, usage: string) => {
    const usages = (result[name] ||= []);
    if (!usages.includes(usage)) usages.push(usage);
  };
  for (const state of Object.values(run.nodes || {})) {
    for (const [parameter, name] of Object.entries(state.variables || {}))
      add(name, `${state.label} · ${parameter}`);
    for (const [parameter, names] of Object.entries(state.references || {}))
      for (const name of names) add(name, `${state.label} · ${parameter}`);
  }
  return result;
}

export default function HistoryPanel({
  readOnly = false,
  worktree,
  onDiff,
  onRevision,
  onCompare,
  onBranches,
}: {
  readOnly?: boolean;
  worktree: string;
  /** Show what a commit changed, selecting an element if the history follows one. */
  onDiff: (commit: string, entity?: string) => void;
  onRevision: (commit: string) => void;
  onCompare: () => void;
  /** Open the branches and the synchronization with the Git remote. */
  onBranches: () => void;
}) {
  const t = useT();
  // The inspector links to the history of one element with `?entity=`.
  const [params, setParams] = useSearchParams();
  const entity = params.get("entity") || "";
  const [tab, setTab] = useState<"runs" | "git">(entity ? "git" : "runs");
  const [selected, setSelected] = useState<RunSummary | Run | null>(null);
  const [tagCommit, setTagCommit] = useState<string | null>(null);
  const tags = useApiResource<GitTag[]>(`/worktrees/${worktree}/git/tags`);
  const runHistory = useRunHistory(
    withQuery("/runs", { worktree, include_jobs: true }),
  );
  const gitHistory = useGitHistory(`/worktrees/${worktree}/git/history`, {
    entity,
  });
  const snapshot = useOptionalWorktree()?.snapshot;
  const runs = runHistory.data || [];
  // The results panel links to the run behind a result with `?run=`.
  const requested = params.get("run");
  const requestedRun = useApiResource<Run>(
    requested ? `/runs/${requested}` : null,
  );
  const [opened, setOpened] = useState<string | null>(null);
  if (requested && requested !== opened && requestedRun.data) {
    setOpened(requested);
    const found = requestedRun.data;
    if (found) setSelected(found);
  }
  const commits = gitHistory.data?.items || [];
  // A `?run=` link to a run that no longer exists opens nothing, as before.
  const error = runHistory.error || gitHistory.error || tags.error;
  const commitTags = (commit: string) =>
    (tags.data || []).filter((tag) => tag.commit === commit);
  return (
    <section className="full-panel">
      <div className="page-heading">
        <h1>{t("history")}</h1>
        <div className="row gap">
          <button className="button secondary" onClick={onCompare}>
            <GitCompareArrows size={15} aria-hidden="true" />{" "}
            {t("compareVersions")}
          </button>
          <button className="button secondary" onClick={onBranches}>
            <GitBranch size={15} aria-hidden="true" /> {t("branchesAndSync")}
          </button>
        </div>
      </div>
      <div className="tabs history-tabs" role="tablist">
        {(
          [
            ["runs", Play, "runHistory"],
            ["git", GitCommitHorizontal, "gitHistory"],
          ] as const
        ).map(([key, Icon, label]) => (
          <button
            key={key}
            type="button"
            role="tab"
            className={tab === key ? "active" : ""}
            aria-selected={tab === key}
            onClick={() => setTab(key)}
          >
            <Icon size={15} aria-hidden="true" />
            {t(label)}
          </button>
        ))}
      </div>
      {error && <p className="notice error">{error}</p>}
      {tab === "runs" ? (
        <>
          <p className="muted">{t("metadataOnly")}</p>
          {!runs.length && (
            <div className="empty-state">
              <Clock />
              <h3>{t("noHistory")}</h3>
            </div>
          )}
          {runs.map((run) => (
            <button
              className="history-row"
              key={run.id}
              onClick={() => setSelected(run)}
            >
              <span className={`history-icon ${run.status}`}>
                {run.status === "success" ? (
                  <Check size={17} />
                ) : run.status === "failed" ||
                  run.status === "partial_failure" ? (
                  <AlertCircle size={17} />
                ) : (
                  <Clock size={17} />
                )}
              </span>
              <span className="grow">
                {run.scope === null ? (
                  <strong>{t("fullRun")}</strong>
                ) : (
                  <strong title={run.scope}>
                    {run.ancestors
                      ? t("ancestorsOf").replace(
                          "{node}",
                          displayNodeName(run.scope_name, run.scope, t),
                        )
                      : displayNodeName(run.scope_name, run.scope, t)}
                  </strong>
                )}
                <small>
                  {new Date(run.started).toLocaleString()} · {run.environment} ·{" "}
                  {run.job
                    ? `${t("job")} · ${run.job.name} · ${run.tag || run.commit.slice(0, 8)}`
                    : run.branch}
                  {run.entry_point === "assistant"
                    ? ` · ${t("assistant")}`
                    : ""}
                  {run.requester && (
                    <>
                      {" · "}
                      <RunRequester requester={run.requester} />
                    </>
                  )}
                </small>
              </span>
              {!!run.kept_results && (
                <span className="badge neutral">
                  {countLabel(
                    t,
                    run.kept_results,
                    "keptResultOne",
                    "keptResultCount",
                  )}
                </span>
              )}
              <span className={`badge ${run.status}`}>{t(run.status)}</span>
              <WarningBadge count={run.warning_count || 0} />
              <span>{run.duration?.toFixed(2)} s</span>
              <ArrowRight size={15} />
            </button>
          ))}
          {runHistory.hasMore && (
            <button
              className="button secondary"
              disabled={runHistory.loadingMore}
              onClick={() => void runHistory.loadMore()}
            >
              {t("loadMore")}
            </button>
          )}
        </>
      ) : (
        <>
          {entity && (
            <p className="history-filter">
              <span>
                {t("elementHistoryOf").replace(
                  "{name}",
                  entityName(snapshot, entity),
                )}
              </span>
              <button
                type="button"
                className="button secondary small"
                onClick={() => {
                  const next = new URLSearchParams(params);
                  next.delete("entity");
                  setParams(next, { replace: true });
                }}
              >
                <X size={13} aria-hidden="true" /> {t("allElements")}
              </button>
            </p>
          )}
          {gitHistory.data?.complete === false && !gitHistory.data.next && (
            <p className="muted small">{t("elementHistoryWindow")}</p>
          )}
          {commits.map((commit) => (
            <CommitRow
              key={commit.commit}
              commit={commit}
              tags={commitTags(commit.commit)}
            >
              {!readOnly && (
                <button
                  className="button secondary small"
                  onClick={() => setTagCommit(commit.commit)}
                >
                  {t("createTag")}
                </button>
              )}
              <button
                className="button secondary small"
                onClick={() => onDiff(commit.commit, entity || undefined)}
              >
                <GitCompareArrows size={14} aria-hidden="true" />{" "}
                {t("seeChanges")}
              </button>
              <button
                className="icon"
                title={t("restoreRevision")}
                disabled={readOnly}
                onClick={() => onRevision(commit.commit)}
              >
                <GitBranch size={17} />
              </button>
            </CommitRow>
          ))}
          {gitHistory.data?.next != null && (
            <button
              className="button secondary"
              disabled={gitHistory.loadingMore || gitHistory.pending}
              onClick={() => void gitHistory.loadMore()}
            >
              {t(gitHistory.loadingMore ? "loading" : "loadMore")}
            </button>
          )}
        </>
      )}
      {selected && (
        <Modal title={t("goToRun")} onClose={() => setSelected(null)} wide>
          <div className="modal-content">
            <div className="row gap">
              <span className={`badge ${selected.status}`}>
                {t(selected.status)}
              </span>
              <code>{selected.id}</code>
              <WarningBadge count={selected.warning_count || 0} />
              <span className="muted">
                {selected.environment} · {selected.commit.slice(0, 8)}
              </span>
            </div>
            <TagBadges tags={commitTags(selected.commit)} />
            {!readOnly && selected.commit && (
              <button
                className="button secondary"
                onClick={() => setTagCommit(selected.commit)}
              >
                {t("tagRunCommit")}
              </button>
            )}
            {["failed", "partial_failure", "interrupted"].includes(
              selected.status,
            ) && (
              <AskAssistant
                onOpen={() => setSelected(null)}
                run={selected.id}
                environment={selected.environment}
              />
            )}
            {selected.entry_point === "assistant" && !selected.approval && (
              <p className="muted">{t("assistantRunEntryPoint")}</p>
            )}
            <RunDetails
              run={selected}
              onUpdate={setSelected}
              onClose={() => setSelected(null)}
            />
          </div>
        </Modal>
      )}
      {tagCommit && (
        <NewTagModal
          worktree={worktree}
          commit={tagCommit}
          onCreated={() => tags.reload()}
          onClose={() => setTagCommit(null)}
        />
      )}
    </section>
  );
}

/** The captured requester, configuration and node logs of a run. */
export function RunDetails(props: {
  /** A run from a list, whose details load here, or a run already loaded. */
  run: RunSummary | Run;
  onUpdate?: (run: Run) => void;
  onClose: () => void;
  onPartitionRetry?: () => void;
}) {
  const t = useT();
  const loaded = "nodes" in props.run && props.run.nodes ? props.run : null;
  const detail = useApiResource<Run>(
    !loaded || ["preparing", "running", "canceling"].includes(loaded.status)
      ? `/runs/${props.run.id}`
      : null,
    {
      interval: 1000,
      nextInterval: (run) =>
        ["preparing", "running", "canceling"].includes(run.status)
          ? 1000
          : false,
    },
  );
  const { onUpdate } = props;
  const updated = detail.data;
  useEffect(() => {
    if (updated) onUpdate?.(updated);
  }, [updated, onUpdate]);
  if (detail.error)
    return (
      <p className="notice error" role="alert">
        {detail.error}
      </p>
    );
  const run = detail.data || loaded;
  return run ? (
    <RunDetailsContent {...props} run={run} />
  ) : (
    <p>{t("loading")}</p>
  );
}

function RunDetailsContent({
  run,
  onClose,
  onPartitionRetry,
}: {
  run: Run;
  onClose: () => void;
  onPartitionRetry?: () => void;
}) {
  const t = useT();
  return (
    <>
      {run.job && (
        <Link
          className="button secondary"
          to={worktreeUrl(run.worktree, "flow", run.environment)}
          onClick={onClose}
        >
          {t("openResults")}
        </Link>
      )}
      {run.job && (
        <p>
          {t("job")}: <strong>{run.job.name}</strong> ·{" "}
          {run.tag || run.job.branch} · <code>{run.commit.slice(0, 8)}</code>
          {run.job.scenario && (
            <>
              {" · "}
              {t("scenario")}: <strong>{run.job.scenario.name}</strong>
            </>
          )}
        </p>
      )}
      {run.error && <p className="notice error">{failureMessage(t, run)}</p>}
      {run.requester && (
        <p>
          {t("runRequester")}:{" "}
          <strong>
            <RunRequester requester={run.requester} />
          </strong>
          {run.requester.token_name && (
            <>
              {" "}
              · {t("apiTokenName")}: <strong>{run.requester.token_name}</strong>
            </>
          )}
        </p>
      )}
      {run.approval && (
        <p>
          {t("runApprovedBy")}:{" "}
          <strong>{run.approval.reviewer.username}</strong> ·{" "}
          <Link to={runApprovalUrl(run.approval.id)} onClick={onClose}>
            {t("runApproval")}
          </Link>
        </p>
      )}
      {!!Object.keys(run.variables || {}).length && (
        <section className="run-variables">
          <h4>{t("variables")}</h4>
          <VariableValues
            variables={run.variables || {}}
            environment={run.environment}
            parameters={boundParameters(run)}
          />
        </section>
      )}
      <PartitionHistory key={run.id} run={run} onRetry={onPartitionRetry} />
      <details className="run-step">
        <summary>{t("executionConfiguration")}</summary>
        <RunConfiguration run={run} onClose={onClose} />
      </details>
      <RunPreparation run={run} />
      {Object.entries(run.nodes).map(([key, state]) => (
        <details className="run-step" key={key}>
          <summary>
            {state.kept ? (
              <span className="badge neutral" title={t("keptResultHint")}>
                {t("keptResult")}
              </span>
            ) : (
              <span className={`badge ${state.status}`}>{t(state.status)}</span>
            )}
            <strong>{state.label}</strong>
            <WarningBadge count={warningCount(state.results)} />
            {state.duration != null && (
              <span className="muted">{state.duration.toFixed(3)} s</span>
            )}
          </summary>
          {state.error && (
            <div className="notice error">
              <p>{failureMessage(t, state)}</p>
              <AskAssistant
                onOpen={onClose}
                node={key}
                run={run.id}
                environment={run.environment}
              />
            </div>
          )}
          <ExecutionMessages results={state.results} />
          {state.external_outcome && (
            <p className="notice">
              {t("externalOutcome")}:{" "}
              {t(EXTERNAL_OUTCOME_LABELS[state.external_outcome])}
            </p>
          )}
          {state.started && (
            <p className="muted small">
              {new Date(state.started).toLocaleString()}
              {state.finished && ` → ${clock(state.finished)}`}
            </p>
          )}
          <RunNodeSql run={run.id} node={key} environment={run.environment} />
        </details>
      ))}
    </>
  );
}
