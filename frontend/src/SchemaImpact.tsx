import { useId, useState } from "react";
import { Link } from "react-router";
import { api, send } from "./api";
import Filled from "./Filled";
import { TabStatus } from "./gitTabs";
import type { MergeReview } from "./gitTypes";
import { useT } from "./i18n";
import {
  resourceText,
  type LineageTarget,
  type Resource,
} from "./lineageGraph";
import { codeFileUrl } from "./navigation";
import { displayNodeName } from "./nodeNames";
import { publishedDatasetUrl } from "./publishedDatasets";
import type { SemanticsProblem } from "./semantics";
import { useResource } from "./useApiResource";
import { useLoadedWorktree } from "./worktree";

/** DuckDB lists candidates and the failing line after its message: keep them on demand. */
function SchemaError({ text }: { text: string }) {
  const [message, ...rest] = text.trim().split("\n");
  if (!rest.length) return <pre>{message}</pre>;
  return (
    <details className="schema-error">
      <summary>{message}</summary>
      <pre>{rest.join("\n")}</pre>
    </details>
  );
}

type Entry = {
  node: string;
  name?: string;
  file?: string;
  port?: string;
  label?: string;
  error?: string;
  existing?: boolean;
  direct?: boolean;
  reason?: string;
  resource?: Resource;
};
export interface SchemaReport {
  before?: string;
  after?: string;
  changes: (Entry & {
    added: string[];
    removed: string[];
    renamed: { before: string; after: string }[];
    retyped: { name: string; before: string; after: string }[];
  })[];
  failures: Entry[];
  unknown: Entry[];
  exports: Entry[];
  /** What a merge into the main branch leaves to check on published datasets. */
  datasets?: PublishedReminder[];
}
/** A published dataset whose output a merge changes. Nothing here blocks the merge. */
export interface PublishedReminder {
  id: string;
  name: string;
  /** The merge removes its output. */
  removed: boolean;
  /** Its calculation changes while its description and definitions do not. */
  outdated: boolean;
  /** The definitions that name a column the merge removes. */
  broken: { kind: SemanticsProblem["kind"]; name: string; column: string }[];
  /** Columns that stay out of the catalog until someone shows them. */
  new_columns: string[];
}

const BROKEN = {
  measure: "reminderMeasure",
  relationship: "reminderRelationship",
  grain: "reminderGrain",
  date: "reminderDate",
  question: "reminderQuestion",
} as const;

/** What to check on published datasets before a merge changes them. */
export function PublishedReminders({
  datasets,
}: {
  datasets: PublishedReminder[];
}) {
  const t = useT();
  if (!datasets.length) return null;
  return (
    <section className="comparison-section published-reminders">
      <h3>{t("publishedDatasets")}</h3>
      {datasets.map((dataset) => (
        <article key={dataset.id}>
          <Link to={publishedDatasetUrl(dataset.id)}>{dataset.name}</Link>
          <ul>
            {dataset.removed && <li>{t("publishedOutputLostBranch")}</li>}
            {dataset.broken.map(({ kind, name, column }) => (
              <li key={`${kind}:${name}`}>
                <Filled
                  text={t(BROKEN[kind])}
                  values={{
                    name: <strong>{name}</strong>,
                    column: <code>{column}</code>,
                  }}
                />
              </li>
            ))}
            {dataset.outdated && <li>{t("reminderOutdated")}</li>}
            {!!dataset.new_columns.length && (
              <li>
                <Filled
                  text={t("reminderNewColumns")}
                  values={{
                    columns: <code>{dataset.new_columns.join(", ")}</code>,
                  }}
                />
              </li>
            )}
          </ul>
        </article>
      ))}
    </section>
  );
}

function SchemaResults({
  report,
  worktree,
  environment,
}: {
  report: SchemaReport;
  worktree: string;
  environment: string;
}) {
  const t = useT();
  const { snapshot } = useLoadedWorktree();
  const title = (entry: Entry) => (
    <>
      <strong>
        {entry.name ||
          displayNodeName(snapshot.node_names?.[entry.node], entry.node, t)}
      </strong>
      {entry.port && ` · ${entry.port}`}
      {/* Tests, messages and exports have no port; name the checked statement. */}
      {entry.label && entry.label !== entry.port && ` · ${entry.label}`}
      {entry.file && (
        <>
          {" "}
          ·{" "}
          <Link to={codeFileUrl(worktree, entry.file, environment)}>
            {t("impactOpenCode")}
          </Link>
        </>
      )}
    </>
  );
  return (
    <div className="schema-impact-results">
      {report.before && (
        <p>
          <code>
            {report.before} → {report.after}
          </code>
        </p>
      )}
      <section className="impact-group">
        <h4>
          {t("schemaFailures")} ({report.failures.length})
        </h4>
        {report.failures.length === 0 && (
          <p className="muted">{t("schemaNoFailures")}</p>
        )}
        {report.failures.map((entry, i) => (
          <article className="lineage-step impact-entry" key={i}>
            <header>{title(entry)}</header>
            {(entry.existing || entry.direct === false) && (
              <p className="small">
                {[
                  entry.existing && t("schemaExistingFailure"),
                  entry.direct === false && t("schemaUnchangedNode"),
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
            )}
            <SchemaError text={entry.error || ""} />
          </article>
        ))}
      </section>
      <section className="impact-group">
        <h4>
          {t("schemaOutputChanges")} ({report.changes.length})
        </h4>
        {report.changes.map((entry, i) => (
          <article className="lineage-step impact-entry" key={i}>
            <header>{title(entry)}</header>
            {!!entry.added.length && (
              <p>
                {t("gitColumnsAdded")}: {entry.added.join(", ")}
              </p>
            )}
            {!!entry.removed.length && (
              <p>
                {t("gitColumnsRemoved")}: {entry.removed.join(", ")}
              </p>
            )}
            {entry.renamed.map((c) => (
              <p key={c.before}>
                {t("schemaRenamed")}:{" "}
                <code>
                  {c.before} → {c.after}
                </code>
              </p>
            ))}
            {entry.retyped.map((c) => (
              <p key={c.name}>
                <code>
                  {c.name}: {c.before} → {c.after}
                </code>
              </p>
            ))}
          </article>
        ))}
      </section>
      <section className="impact-group">
        <h4>
          {t("impactExports")} ({report.exports.length})
        </h4>
        {report.exports.map((entry, i) => (
          <article className="lineage-step impact-entry" key={i}>
            <header>{title(entry)}</header>
            {entry.resource && (
              <code>{resourceText(entry.resource, snapshot.connections)}</code>
            )}
          </article>
        ))}
      </section>
      {!!report.unknown.length && (
        <section className="impact-group">
          <h4>
            {t("schemaUnknown")} ({report.unknown.length})
          </h4>
          {report.unknown.map((entry, i) => (
            <article className="lineage-step impact-entry" key={i}>
              <header>{title(entry)}</header>
              <p>
                {t(
                  entry.reason === "python"
                    ? "lineageColumnPython"
                    : entry.reason === "needs_run"
                      ? "schemaNeedsSource"
                      : entry.reason === "upstream"
                        ? "schemaUpstream"
                        : entry.reason === "extension"
                          ? "schemaExtension"
                          : "lineageColumnIncomplete",
                )}
              </p>
              {entry.error && <pre>{entry.error}</pre>}
            </article>
          ))}
        </section>
      )}
    </div>
  );
}

export function TypeSimulation({ target }: { target: LineageTarget }) {
  const t = useT();
  const { id, environment, snapshot } = useLoadedWorktree();
  const [type, setType] = useState("");
  const [submitted, setSubmitted] = useState<string | null>(null);
  const field = useId();
  const body = {
    environment,
    node: target.node,
    port: target.port,
    column: target.column,
    new_type: submitted,
  };
  const result = useResource<SchemaReport>(
    submitted ? JSON.stringify([id, snapshot.revision, body]) : null,
    (signal) =>
      api(`/worktrees/${id}/lineage/simulate-type`, { ...send(body), signal }),
  );
  return (
    <div className="impact-form">
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (submitted === type.trim()) result.reload();
          else setSubmitted(type.trim());
        }}
      >
        <label htmlFor={field}>{t("schemaNewType")}</label>
        <div className="impact-field">
          <input
            id={field}
            value={type}
            placeholder="VARCHAR, DOUBLE, DECIMAL(18, 2)…"
            maxLength={256}
            autoComplete="off"
            // The button which opened the form asked for this field.
            autoFocus
            onChange={(event) => {
              setType(event.target.value);
              setSubmitted(null);
            }}
          />
          <button
            className="button primary small"
            disabled={!type.trim() || result.pending}
          >
            {t("schemaRunSimulation")}
          </button>
        </div>
        <p className="small muted">{t("schemaSimulationHint")}</p>
      </form>
      <TabStatus
        pending={result.pending}
        error={result.error}
        onRetry={result.reload}
      />
      {!result.pending && result.data && (
        <SchemaResults
          report={result.data}
          worktree={id}
          environment={environment}
        />
      )}
    </div>
  );
}

/** What a merge does to columns, folded, after what it leaves to check on published datasets. */
export function GitSchemaImpact({
  review,
  environment,
  paused,
}: {
  review: MergeReview;
  environment: string;
  /** While a conflict choice is sent, the check waits for its answer. */
  paused: boolean;
}) {
  const t = useT();
  const body = {
    choices: review.choices,
    proposal_revision: review.proposal_revision,
    environment,
  };
  const ready = !review.unresolved.length && !review.diagnostics.length;
  const result = useResource<SchemaReport>(
    ready && !paused ? JSON.stringify([review.id, body]) : null,
    (signal) =>
      api(
        `/worktrees/${review.worktree}/git/reviews/${review.id}/schema-impact`,
        { ...send(body), signal },
      ),
  );
  return (
    <>
      <PublishedReminders datasets={result.data?.datasets ?? []} />
      <details className="comparison-section">
        <summary>{t("schemaGitImpact")}</summary>
        <section className="git-data-impact" aria-label={t("schemaGitImpact")}>
          <p className="muted">{t("schemaGitHint")}</p>
          {!ready && <p>{t("resolveBeforeApply")}</p>}
          <TabStatus
            pending={result.pending}
            error={result.error}
            onRetry={result.reload}
          />
          {!result.pending && result.data && (
            <SchemaResults
              report={result.data}
              worktree={review.worktree}
              environment={environment}
            />
          )}
        </section>
      </details>
    </>
  );
}
