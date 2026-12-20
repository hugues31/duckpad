import {
  ArrowLeftRight,
  ArrowRight,
  Boxes,
  Check,
  ChevronRight,
  GitCompareArrows,
  GitMerge,
  Trash2,
  Workflow,
  X,
} from "lucide-react";
import { useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { api, send, withQuery } from "./api";
import { commitSummary } from "./commitMessages";
import ComparisonCanvas from "./ComparisonCanvas";
import ComparisonChanges, { STATUS_SIGN } from "./ComparisonChanges";
import { ComparisonOverview, ElementDetails } from "./ComparisonDetails";
import {
  buildScene,
  changeCounts,
  conflictEntities,
  displayStatus,
  listedChanges,
  pathToScope,
  scopeOf,
  type ComparedReport,
  type Side,
} from "./comparisonModel";
import {
  compareUrl,
  reviewUrl,
  withoutComparison,
  type ComparisonRoute,
} from "./comparisonRoute";
import { noticeCount } from "./FlowToolbar";
import type { PathPart } from "./graph";
import { TabStatus } from "./gitTabs";
import type {
  Comparison,
  HistoryPage,
  MergeChoice,
  MergeReview,
} from "./gitTypes";
import { countLabel, useT, type Translate } from "./i18n";
import MergeConflicts from "./MergeConflicts";
import MergeDataImpact from "./MergeDataImpact";
import VersionPicker from "./VersionPicker";
import { worktreeUrl } from "./navigation";
import { GitSchemaImpact } from "./SchemaImpact";
import { useShell } from "./shell";
import { toast } from "./toasts";
import { useAsyncAction } from "./useAsyncAction";
import { useResource } from "./useApiResource";
import { useLoadedWorktree } from "./worktree";

/** Height of each banner stacked under the toolbar, in pixels. */
const NOTICE_HEIGHT = 36;

/** What a version is called: a branch or tag by its name, a saved version by what it changed. */
export function versionName(
  revision: Comparison["a"],
  t: Translate,
  branch: string,
) {
  if (revision.ref === "empty") return t("emptyProject");
  if (revision.ref.startsWith("frozen_")) return t("workingFiles");
  const name = revision.name;
  if (name === "HEAD") return t("latestVersionOf").replace("{branch}", branch);
  if (/^[0-9a-f]{7,40}$/.test(name) && revision.message)
    return commitSummary(revision.message, t);
  return name
    .replace(/^refs\/(heads|tags)\//, "")
    .replace(/^refs\/remotes\//, "");
}

/** The comparison of two versions, or the merge proposed into a branch, as the URL names it. */
function useComparisonData(route: ComparisonRoute, worktree: string) {
  const base = `/worktrees/${worktree}/git`;
  const key =
    route.kind === "compare"
      ? `compare:${worktree}:${route.from ?? ""}:${route.to}`
      : `review:${route.into}:${route.id}`;
  return useResource<
    | { kind: "compare"; comparison: Comparison }
    | { kind: "review"; review: MergeReview }
  >(key, async (signal) => {
    if (route.kind === "review") {
      const review = await api<MergeReview>(
        `/worktrees/${route.into}/git/reviews/${route.id}`,
        { ...send({ choices: savedChoices(route.id) }), signal },
      );
      return { kind: "review", review };
    }
    let from = route.from;
    if (!from) {
      // What one save or merge changed: compared with its first parent, or nothing for the first one.
      const page = await api<HistoryPage>(
        withQuery(`${base}/history`, { ref: route.to, limit: 1 }),
        { signal },
      );
      from = page.items[0]?.parents[0] || "empty";
    }
    const comparison = await api<Comparison>(
      withQuery(`${base}/compare`, { a: from, b: route.to }),
      { signal },
    );
    return { kind: "compare", comparison };
  });
}

const choicesKey = (review: string) => `duckpad.review.${review}`;
function savedChoices(review: string): Record<string, MergeChoice> {
  try {
    return JSON.parse(sessionStorage.getItem(choicesKey(review)) || "{}");
  } catch {
    return {};
  }
}

/** The steps whose results a processing change may change, by their label; removed steps have none. */
function impactedNames(report: ComparedReport, t: Translate) {
  const paths = [
    ...(report.impact?.direct || []),
    ...(report.impact?.downstream || []),
  ];
  const nodes = report.sides?.after.bundle.flow?.nodes || [];
  // A nested instance is reported by its top-level component.
  const names = [
    ...new Set(
      paths.flatMap((path) => {
        const node = nodes.find((item) => item.id === path.split("::")[0]);
        return node ? [node.label || node.id] : [];
      }),
    ),
  ];
  return names.length > 12
    ? [
        ...names.slice(0, 12),
        t("andMore").replace("{count}", String(names.length - 12)),
      ]
    : names;
}

export default function ComparisonMode({ route }: { route: ComparisonRoute }) {
  const t = useT();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const {
    openWorktree,
    refreshWorkspace,
    preferences: { edgeStyle },
  } = useShell();
  const {
    id: worktree,
    environment,
    snapshot,
    statuses,
    runDiagnostics,
    canEdit,
    settle,
    gitChanged,
  } = useLoadedWorktree();
  const data = useComparisonData(route, worktree);
  const [path, setPath] = useState<PathPart[]>([]);
  const [selected, setSelected] = useState<string | null>(route.change);
  const [focus, setFocus] = useState<{ entity: string; key: number } | null>(
    route.change ? { entity: route.change, key: 0 } : null,
  );
  const [side, setSide] = useState<Side>("after");
  const [moves, setMoves] = useState(false);
  const [review, setReview] = useState<MergeReview | null>(null);
  const [integrated, setIntegrated] = useState<MergeReview | null>(null);
  const action = useAsyncAction();
  // A loaded review is edited locally: each choice computes a new proposal.
  const [loaded, setLoaded] = useState<unknown>(null);
  if (data.data !== loaded) {
    setLoaded(data.data);
    setReview(data.data?.kind === "review" ? data.data.review : null);
    setIntegrated(null);
  }
  const report: ComparedReport | null =
    data.data?.kind === "compare"
      ? data.data.comparison
      : review
        ? review.comparison
        : null;
  const views = report?.sides;
  // Only conflicts still waiting for a choice are marked; a choice shows as a change.
  const conflicts = useMemo(
    () =>
      conflictEntities(
        integrated
          ? []
          : (review?.conflicts || []).filter((conflict) =>
              review?.unresolved.includes(conflict.path),
            ),
      ),
    [review?.conflicts, review?.unresolved, integrated],
  );
  const scope = scopeOf(path);
  const prefix = path.map((part) => part.instance + "::").join("");
  const scene = useMemo(
    () =>
      report && views
        ? buildScene(
            report,
            views,
            scope,
            { side, moves, conflicts, prefix },
            t,
          )
        : { nodes: [], edges: [] },
    [report, views, scope, side, moves, conflicts, prefix, t],
  );
  const listed = useMemo(
    () => (report ? listedChanges(report, true) : []),
    [report],
  );
  const counts = useMemo(
    () => (report ? changeCounts(report, moves) : {}),
    [report, moves],
  );
  // An element named by the URL opens its component once the versions are known.
  const [opened, setOpened] = useState<unknown>(null);
  if (views && opened !== views) {
    setOpened(views);
    const entity =
      route.change && report?.entities.find((e) => e.id === route.change);
    if (entity) setPath(pathToScope(views, entity.scope) || []);
  }

  const exit = () =>
    void navigate({ search: withoutComparison(params).toString() });
  const select = (id: string | null) => {
    setSelected(id);
    if (!id || !views) return;
    const entity = report?.entities.find((item) => item.id === id);
    if (entity && entity.kind !== "component" && entity.scope !== scope) {
      const found = pathToScope(views, entity.scope);
      if (found) setPath(found);
    }
    setFocus((current) => ({ entity: id, key: (current?.key ?? 0) + 1 }));
  };
  const branch = snapshot.worktree.branch;
  const names =
    data.data?.kind === "compare"
      ? {
          before: versionName(data.data.comparison.a, t, branch),
          after: versionName(data.data.comparison.b, t, branch),
        }
      : review
        ? {
            before: review.destination,
            after: t("afterMerge").replace("{branch}", review.destination),
          }
        : { before: "", after: "" };

  const choose = (conflictPath: string, choice: MergeChoice) => {
    if (!review) return;
    const previous = review;
    const choices = { ...review.choices, [conflictPath]: choice };
    sessionStorage.setItem(choicesKey(review.id), JSON.stringify(choices));
    setReview({
      ...review,
      choices,
      conflicts: review.conflicts.map((item) =>
        item.path === conflictPath ? { ...item, choice } : item,
      ),
    });
    void action.run(async () => {
      try {
        setReview(
          await api<MergeReview>(
            `/worktrees/${review.worktree}/git/reviews/${review.id}`,
            send({ choices }),
          ),
        );
      } catch (error) {
        setReview(previous);
        throw error;
      }
    });
  };
  const apply = () =>
    review &&
    void action.run(async () => {
      await api(
        `/worktrees/${review.worktree}/git/reviews/${review.id}/apply`,
        send({
          choices: review.choices,
          proposal_revision: review.proposal_revision,
        }),
      );
      sessionStorage.removeItem(choicesKey(review.id));
      setIntegrated(review);
      await gitChanged();
      toast.success(
        t("mergeDone")
          .replace("{source}", review.source)
          .replace("{destination}", review.destination),
        { key: "history" },
      );
    });
  const removeSource = (done: MergeReview) =>
    void action.run(async () => {
      await settle();
      // Leave the source before deleting it, including its snapshot polling.
      openWorktree(done.worktree);
      try {
        await api(
          `/worktrees/${done.worktree}/git/cleanup`,
          send({
            remove_worktree: done.source_worktree,
            integrated_worktree: done.worktree,
            expected_head: done.source_head,
          }),
        );
        toast.success(t("branchDeleted").replace("{name}", done.source));
        await refreshWorkspace();
      } catch (error) {
        toast.error(
          t("branchKept")
            .replace("{name}", done.source)
            .replace("{reason}", (error as Error).message),
        );
      }
    });

  // A review that expired, or whose branches moved, starts again from the same branch.
  const source = route.kind === "review" ? route.source : null;
  const restartable = !!source && !integrated;
  const restart = () =>
    route.kind === "review" &&
    source &&
    void action.run(async () => {
      const fresh = await api<MergeReview>(
        `/worktrees/${route.into}/git/reviews`,
        send({ source }),
      );
      void navigate(reviewUrl(worktree, fresh, environment), {
        replace: true,
      });
    });
  const entity = selected
    ? report?.entities.find((item) => item.id === selected)
    : undefined;
  const selectedScene = scene.nodes.find((item) => item.entity === selected);
  const style = {
    "--notice-height": `${NOTICE_HEIGHT * noticeCount(snapshot, statuses.active, runDiagnostics)}px`,
  } as CSSProperties;
  const countChips = (
    [
      ["modified", "modifiedOne", "modifiedMany"],
      ["added", "addedOne", "addedMany"],
      ["removed", "removedOne", "removedMany"],
      ["moved", "movedOne", "movedMany"],
    ] as const
  ).flatMap(([status, one, many]) =>
    counts[status] && (moves || status !== "moved")
      ? [{ status, text: countLabel(t, counts[status], one, many) }]
      : [],
  );
  const summary = countChips.length
    ? countChips.map((chip) => chip.text).join(" · ")
    : t("noDifferences");
  const impacted = report ? impactedNames(report, t) : [];
  const blocked =
    !review ||
    !canEdit ||
    action.pending ||
    review.unresolved.length > 0 ||
    review.diagnostics.length > 0;

  let bar: ReactNode;
  if (route.kind === "review") {
    bar = (
      <>
        <span className="comparison-bar-title">
          <GitMerge size={16} aria-hidden="true" />
          {t("mergeTitle")}
        </span>
        {review && (
          <span className="comparison-branches">
            <span className="branch-chip">{review.source}</span>
            <ArrowRight size={14} aria-label={t("into")} />
            <span className="branch-chip">{review.destination}</span>
          </span>
        )}
        <span className="comparison-bar-spacer" />
        {integrated ? (
          <>
            <span className="comparison-done" role="status">
              <Check size={15} aria-hidden="true" />
              {t("mergeDone")
                .replace("{source}", integrated.source)
                .replace("{destination}", integrated.destination)}
            </span>
            {integrated.source_worktree &&
              integrated.source !== "main" &&
              canEdit && (
                <button
                  type="button"
                  className="button secondary"
                  disabled={action.pending}
                  onClick={() => removeSource(integrated)}
                >
                  <Trash2 size={14} aria-hidden="true" />
                  {t("deleteBranchNamed").replace("{name}", integrated.source)}
                </button>
              )}
            <button
              type="button"
              className="button primary"
              onClick={() => openWorktree(integrated.worktree)}
            >
              {t("openBranchNamed").replace("{name}", integrated.destination)}
            </button>
          </>
        ) : (
          <>
            <span className="comparison-bar-hint muted">
              {review &&
                (review.unresolved.length
                  ? countLabel(
                      t,
                      review.unresolved.length,
                      "conflictLeftOne",
                      "conflictLeftMany",
                    )
                  : review.diagnostics.length
                    ? t("fixBeforeApply")
                    : t("noImplicitExecution"))}
            </span>
            <button type="button" className="button secondary" onClick={exit}>
              {t("cancel")}
            </button>
            <button
              type="button"
              className="button primary"
              disabled={blocked}
              onClick={apply}
            >
              <GitMerge size={14} aria-hidden="true" />
              {review
                ? t("mergeInto").replace("{branch}", review.destination)
                : t("merge")}
            </button>
          </>
        )}
      </>
    );
  } else {
    const comparison =
      data.data?.kind === "compare" ? data.data.comparison : null;
    const change = (next: { from?: string; to?: string }) =>
      void navigate(
        compareUrl(
          worktree,
          {
            // An implicit parent stays the same commit when the other side changes.
            from: next.from ?? route.from ?? comparison?.a.ref,
            to: next.to ?? route.to,
          },
          environment,
        ),
      );
    bar = (
      <>
        <span className="comparison-bar-title">
          <GitCompareArrows size={16} aria-hidden="true" />
          {t("compareTitle")}
        </span>
        <VersionPickers
          worktree={worktree}
          names={names}
          from={route.from ?? comparison?.a.ref ?? ""}
          to={route.to}
          onChange={change}
        />
        <span className="comparison-bar-spacer" />
        <button type="button" className="button secondary" onClick={exit}>
          <X size={14} aria-hidden="true" />
          {t("closeComparison")}
        </button>
      </>
    );
  }

  return (
    <div className="comparison-layout" style={style}>
      <div
        className="comparison-bar"
        role="toolbar"
        aria-label={t("comparisonBar")}
      >
        {bar}
      </div>
      {report && (
        <ComparisonChanges
          title={
            route.kind === "review"
              ? t("whatMergeChanges").replace(
                  "{branch}",
                  review?.destination || "",
                )
              : t("whatChanged")
          }
          summary={summary}
          entities={listed.filter(
            (item) => moves || displayStatus(item) !== "moved",
          )}
          views={views}
          selected={selected}
          conflicts={conflicts}
          moves={moves}
          onMoves={setMoves}
          onSelect={select}
        >
          {review && !integrated && (
            <MergeConflicts
              review={review}
              files={snapshot.files}
              disabled={action.pending || !canEdit}
              selected={selected}
              onChoose={choose}
              onLocate={select}
            />
          )}
        </ComparisonChanges>
      )}
      <main className="comparison-stage" aria-busy={data.pending}>
        <div className="comparison-stage-header">
          <nav
            className="comparison-breadcrumb"
            aria-label={t("componentScope")}
          >
            <button
              type="button"
              onClick={() => setPath([])}
              disabled={!path.length}
            >
              <Workflow size={14} aria-hidden="true" /> {t("flow")}
            </button>
            {path.map((part, depth) => (
              <span key={part.instance} className="row">
                <ChevronRight size={13} aria-hidden="true" />
                <button
                  type="button"
                  disabled={depth === path.length - 1}
                  onClick={() => setPath(path.slice(0, depth + 1))}
                >
                  <Boxes size={14} aria-hidden="true" /> {part.label}
                </button>
              </span>
            ))}
          </nav>
          <div
            className="segmented"
            role="group"
            aria-label={t("versionShown")}
          >
            {(["before", "after"] as const).map((value) => (
              <button
                type="button"
                key={value}
                className={side === value ? "active" : ""}
                aria-pressed={side === value}
                title={names[value]}
                onClick={() => setSide(value)}
              >
                {t(value)}
              </button>
            ))}
          </div>
        </div>
        {(data.error || action.error) && !data.pending && (
          <div className="comparison-error">
            <TabStatus
              error={data.error || action.error}
              onRetry={data.error && !restartable ? data.reload : undefined}
              action={
                restartable && (
                  <button
                    type="button"
                    className="button secondary small"
                    disabled={action.pending}
                    onClick={restart}
                  >
                    {t("reviewAgain")}
                  </button>
                )
              }
            />
          </div>
        )}
        {data.pending && !report && (
          <p role="status" className="comparison-loading">
            {t("comparingVersions")}
          </p>
        )}
        {report && (
          <ComparisonCanvas
            nodes={scene.nodes}
            edges={scene.edges}
            selected={selected}
            focus={focus}
            viewKey={`${scope}:${side}`}
            edgeStyle={edgeStyle}
            onSelect={select}
            onOpen={(item) =>
              item.node.component &&
              setPath([
                ...path,
                {
                  instance: item.node.id,
                  definition: item.node.component,
                  label: item.label,
                },
              ])
            }
          />
        )}
        <ul className="comparison-legend" aria-label={t("legend")}>
          <li className="added">+ {t("added")}</li>
          <li className="modified">~ {t("modified")}</li>
          <li className="removed">− {t("removed")}</li>
          <li className="impacted">{t("mayChange")}</li>
        </ul>
      </main>
      {report &&
        (entity ? (
          <ElementDetails
            key={entity.id}
            entity={entity}
            views={views}
            conflict={conflicts.has(entity.id)}
            impacted={!!selectedScene?.impacted}
            versions={names}
            historyUrl={
              ["node", "template"].includes(entity.kind)
                ? worktreeUrl(worktree, "history", environment, {
                    entity: entity.id,
                  })
                : undefined
            }
            onClose={() => setSelected(null)}
          />
        ) : (
          <ComparisonOverview
            title={
              route.kind === "review"
                ? t("mergeSummary")
                : t("comparisonSummary")
            }
          >
            {route.kind === "compare" && data.data?.kind === "compare" && (
              <VersionCards comparison={data.data.comparison} names={names} />
            )}
            {review && (
              <p className="comparison-sentence">
                {t(integrated ? "mergeAppliedSentence" : "mergeSentence")
                  .replace("{source}", review.source)
                  .replace("{destination}", review.destination)}
              </p>
            )}
            <p className="comparison-counts">
              {countChips.length ? (
                countChips.map((chip) => (
                  <span
                    key={chip.status}
                    className={`change-chip ${chip.status}`}
                  >
                    {STATUS_SIGN[chip.status]} {chip.text}
                  </span>
                ))
              ) : (
                <span className="muted">{t("noDifferences")}</span>
              )}
            </p>
            {review && review.unresolved.length > 0 && !integrated && (
              <p className="notice warning">
                {countLabel(
                  t,
                  review.unresolved.length,
                  "conflictLeftOne",
                  "conflictLeftMany",
                )}
                {" · "}
                {t("conflictsHint")}
              </p>
            )}
            {review?.diagnostics.map((d, index) => (
              <p key={index} className="notice error">
                {d.file}: {d.message}
              </p>
            ))}
            {report.diagnostics?.map((d, index) => (
              <p key={index} className="notice error">
                {d.message}
              </p>
            ))}
            {impacted.length > 0 && (
              <section className="comparison-section">
                <h3>{t("resultsMayChange")}</h3>
                <p className="muted">{t("resultsMayChangeHint")}</p>
                <ul className="impacted-list">
                  {impacted.map((name) => (
                    <li key={name}>{name}</li>
                  ))}
                </ul>
              </section>
            )}
            {review &&
              !integrated &&
              review.source_worktree &&
              review.comparison.impact.direct.length > 0 && (
                <MergeDataImpact review={review} environment={environment} />
              )}
            {review &&
              !integrated &&
              !action.pending &&
              review.comparison.impact.direct.length > 0 && (
                <details className="comparison-section">
                  <summary>{t("schemaGitImpact")}</summary>
                  <GitSchemaImpact review={review} environment={environment} />
                </details>
              )}
          </ComparisonOverview>
        ))}
    </div>
  );
}

/** The two versions compared, each chosen among branches, tags and saved versions. */
function VersionPickers({
  worktree,
  names,
  from,
  to,
  onChange,
}: {
  worktree: string;
  names: { before: string; after: string };
  from: string;
  to: string;
  onChange: (next: { from?: string; to?: string }) => void;
}) {
  const t = useT();
  const base = `/worktrees/${worktree}/git`;
  return (
    <span className="comparison-versions">
      <VersionPicker
        base={base}
        label={t("before")}
        value={from}
        shown={names.before || "…"}
        onChange={(ref) => onChange({ from: ref })}
      />
      <button
        type="button"
        className="icon"
        title={t("swapAB")}
        aria-label={t("swapAB")}
        disabled={!from}
        onClick={() => onChange({ from: to, to: from })}
      >
        <ArrowLeftRight size={15} />
      </button>
      <VersionPicker
        base={base}
        label={t("after")}
        value={to}
        shown={names.after || "…"}
        onChange={(ref) => onChange({ to: ref })}
      />
    </span>
  );
}

function VersionCards({
  comparison,
  names,
}: {
  comparison: Comparison;
  names: { before: string; after: string };
}) {
  const t = useT();
  return (
    <div className="version-cards">
      {(["a", "b"] as const).map((key) => {
        const revision = comparison[key];
        return (
          <section key={key} className="version-card">
            <small className="eyebrow">
              {t(key === "a" ? "before" : "after")}
            </small>
            <strong>{names[key === "a" ? "before" : "after"]}</strong>
            {revision.author && (
              <small className="muted">
                {revision.author}
                {revision.assistant ? ` ${t("assistantAttribution")}` : ""}
                {revision.date
                  ? ` · ${new Date(revision.date).toLocaleString()}`
                  : ""}
              </small>
            )}
            {revision.message && !/^[0-9a-f]{7,40}$/.test(revision.name) && (
              <small className="muted">
                {commitSummary(revision.message, t)}
              </small>
            )}
          </section>
        );
      })}
    </div>
  );
}
