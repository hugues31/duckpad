import { useState } from "react";
import { api, send, withQuery } from "./api";
import { TabStatus } from "./gitTabs";
import type { MergeReview } from "./gitTypes";
import { countLabel, useT } from "./i18n";
import Select from "./Select";
import type { Dataset, Json } from "./types";
import { useApiResource } from "./useApiResource";
import { useAsyncAction } from "./useAsyncAction";
import { valueText } from "./comparisonModel";

interface ResultPair {
  node: string;
  name: string;
  port: string;
  before: Dataset;
  after: Dataset;
  keys: string[];
  columns: {
    added: string[];
    removed: string[];
    retyped: { name: string; before: string; after: string }[];
  };
}
interface RowChanges {
  added: number;
  removed: number;
  modified: number | null;
  examples: {
    columns: string[];
    added: Json[][];
    removed: Json[][];
    modified: { before: Json[]; after: Json[]; changed: string[] }[];
  };
}

/** A few rows of each kind of change, so that people see what the counts stand for. */
function Examples({ changes }: { changes: RowChanges }) {
  const t = useT();
  const { columns, added, removed, modified } = changes.examples;
  if (!added.length && !removed.length && !modified.length) return null;
  const rows = [
    ...added.map((row) => ({
      kind: "added",
      cells: row,
      changed: [] as string[],
      before: null as Json[] | null,
    })),
    ...removed.map((row) => ({
      kind: "removed",
      cells: row,
      changed: [] as string[],
      before: null,
    })),
    ...modified.map((row) => ({
      kind: "modified",
      cells: row.after,
      changed: row.changed,
      before: row.before,
    })),
  ];
  return (
    <div className="data-examples">
      <small className="muted">{t("dataExamples")}</small>
      <div className="data-examples-scroll">
        <table>
          <thead>
            <tr>
              <th aria-label={t("change")} />
              {columns.map((column) => (
                <th key={column}>{column}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={index} className={`example-${row.kind}`}>
                <td className="example-sign" title={t(row.kind as "added")}>
                  {row.kind === "added"
                    ? "+"
                    : row.kind === "removed"
                      ? "−"
                      : "~"}
                </td>
                {row.cells.map((cell, column) => {
                  const changed = row.changed.includes(columns[column]);
                  return (
                    <td
                      key={column}
                      className={changed ? "changed" : undefined}
                    >
                      {changed && row.before && (
                        <del>{valueText(row.before[column])}</del>
                      )}
                      {valueText(cell)}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function OutputImpact({
  pair,
  base,
  environment,
}: {
  pair: ResultPair;
  base: string;
  environment: string;
}) {
  const t = useT();
  const [key, setKey] = useState("");
  const [changes, setChanges] = useState<RowChanges | null>(null);
  const { pending, error, run, setError } = useAsyncAction();
  const delta = pair.after.count - pair.before.count;
  const { added, removed, retyped } = pair.columns;
  return (
    <li className="data-output">
      <div className="data-output-head">
        <strong>{pair.name}</strong>
        {pair.port !== "result" && <small className="muted">{pair.port}</small>}
      </div>
      <p className="data-output-rows">
        {pair.before.count.toLocaleString()} →{" "}
        {pair.after.count.toLocaleString()} {t("rows")}
        {delta !== 0 && (
          <span className={`data-delta ${delta > 0 ? "up" : "down"}`}>
            {delta > 0 ? "+" : "−"}
            {Math.abs(delta).toLocaleString()}
          </span>
        )}
      </p>
      {(added.length > 0 || removed.length > 0 || retyped.length > 0) && (
        <p className="data-columns">
          {added.map((column) => (
            <span key={"+" + column} className="change-chip added">
              + {column}
            </span>
          ))}
          {removed.map((column) => (
            <span key={"-" + column} className="change-chip removed">
              − {column}
            </span>
          ))}
          {retyped.map((column) => (
            <span key={"~" + column.name} className="change-chip modified">
              ~ {column.name}: {column.before} → {column.after}
            </span>
          ))}
        </p>
      )}
      <div className="data-compute">
        <label>
          {t("gitComparisonKey")}{" "}
          <Select
            value={key}
            disabled={pending}
            onChange={(e) => {
              setKey(e.target.value);
              setChanges(null);
              setError("");
            }}
          >
            <option value="">{t("gitNoKey")}</option>
            {pair.keys.map((column) => (
              <option key={column}>{column}</option>
            ))}
          </Select>
        </label>
        <button
          type="button"
          className="button secondary small"
          disabled={pending}
          onClick={() =>
            void run(async () => {
              setChanges(null);
              setChanges(
                await api<RowChanges>(
                  base,
                  send({
                    environment,
                    node: pair.node,
                    port: pair.port,
                    before: pair.before.id,
                    after: pair.after.id,
                    key: key || null,
                  }),
                ),
              );
            })
          }
        >
          {t("gitComputeImpact")}
        </button>
      </div>
      {/* Retrying cannot help: the key or the results must change first. */}
      <TabStatus pending={pending} error={error} />
      {changes && (
        <>
          <p role="status" className="data-counts">
            {changes.added > 0 && (
              <span className="change-chip added">
                + {countLabel(t, changes.added, "rowAddedOne", "rowAddedMany")}
              </span>
            )}
            {changes.removed > 0 && (
              <span className="change-chip removed">
                −{" "}
                {countLabel(
                  t,
                  changes.removed,
                  "rowRemovedOne",
                  "rowRemovedMany",
                )}
              </span>
            )}
            {!!changes.modified && (
              <span className="change-chip modified">
                ~{" "}
                {countLabel(
                  t,
                  changes.modified,
                  "rowModifiedOne",
                  "rowModifiedMany",
                )}
              </span>
            )}
            {!changes.added && !changes.removed && !changes.modified && (
              <span className="change-chip">= {t("sameRows")}</span>
            )}
          </p>
          <Examples changes={changes} />
        </>
      )}
    </li>
  );
}

/**
 * How the merge changes the results both branches already hold. Counts come
 * from those results; rows are compared only on request, and nothing runs.
 */
export default function MergeDataImpact({
  review,
  environment,
}: {
  review: MergeReview;
  environment: string;
}) {
  const t = useT();
  const base = `/worktrees/${review.worktree}/git/reviews/${review.id}/data`;
  const { data, error, pending, reload } = useApiResource<ResultPair[]>(
    withQuery(base, { environment }),
  );
  return (
    <section className="comparison-section" aria-label={t("gitDataImpact")}>
      <h3>{t("gitDataImpact")}</h3>
      <TabStatus error={error} pending={pending} onRetry={reload} />
      {data?.length === 0 && (
        <p className="muted">
          {t("dataImpactUnavailable").replace("{source}", review.source)}
        </p>
      )}
      {!!data?.length && (
        <>
          <p className="muted">
            {t("dataImpactHint")
              .replace("{source}", review.source)
              .replace("{destination}", review.destination)
              .replace("{environment}", environment)}
          </p>
          <ul className="data-outputs">
            {data.map((pair) => (
              <OutputImpact
                key={`${environment}:${pair.node}:${pair.port}:${pair.before.id}:${pair.after.id}`}
                pair={pair}
                base={base}
                environment={environment}
              />
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
