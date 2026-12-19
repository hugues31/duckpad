import { useState, type ReactNode } from "react";
import { Link } from "react-router";
import { FAMILIES } from "./connectionFamilies";
import { useT, type TranslationKey } from "./i18n";
import { runApprovalUrl } from "./navigation";
import { templateCodePath } from "./nodeCode";
import { displayNodeName } from "./nodeNames";
import { seconds } from "./results";
import RunRequester from "./RunRequester";
import type { Json, Run, RunDefinitions } from "./types";
import { useApiResource } from "./useApiResource";

const ENTRY_POINTS: Record<Run["entry_point"], TranslationKey> = {
  ui: "runEntryPointUi",
  api: "runEntryPointApi",
  assistant: "runEntryPointAssistant",
};

/** A connection's non-secret settings on one line, such as `host: db · port: 5432`. */
export function formatSettings(settings: Record<string, Json>) {
  return Object.entries(settings)
    .map(
      ([name, value]) =>
        `${name}: ${typeof value === "string" ? value : JSON.stringify(value)}`,
    )
    .join(" · ");
}

/** The definitions a run executed as the project files holding them, flow first. */
export function definitionFiles(definitions: RunDefinitions) {
  const files: [string, string][] = [
    ...Object.entries(definitions.node_sql),
    ...Object.entries(definitions.templates).map(
      ([template, code]): [string, string] => [
        templateCodePath(template),
        code,
      ],
    ),
    ...Object.entries(definitions.components).map(
      ([component, graph]): [string, string] => [
        `components/${component}.json`,
        JSON.stringify(graph, null, 2),
      ],
    ),
  ];
  files.sort(([a], [b]) => a.localeCompare(b));
  return [
    ["flow.json", JSON.stringify(definitions.flow, null, 2)],
    ...files,
  ] as [string, string][];
}

/** What a run executed, where and for whom, as History details show it. */
export function RunConfiguration({
  run,
  onClose,
}: {
  run: Run;
  onClose: () => void;
}) {
  const t = useT();
  const scope =
    run.scope === null
      ? t("fullRun")
      : run.ancestors
        ? t("ancestorsOf").replace(
            "{node}",
            displayNodeName(run.scope_name, run.scope, t),
          )
        : displayNodeName(run.scope_name, run.scope, t);
  // Rows without a value, such as the tag of a branch run, are left out.
  const rows: [TranslationKey, ReactNode][] = [
    ["commit", <code title={run.commit}>{run.commit.slice(0, 8)}</code>],
    ["runTag", run.tag],
    ["environment", run.environment],
    ["runScope", scope],
    [
      "runTrigger",
      t(run.trigger === "job" ? "runTriggerJob" : "runTriggerManual"),
    ],
    [
      "job",
      run.job && (
        <>
          {run.job.name}
          {run.job.scenario && ` · ${t("scenario")}: ${run.job.scenario.name}`}
        </>
      ),
    ],
    [
      "runExternalTrigger",
      run.external_trigger &&
        [run.external_trigger.source, run.external_trigger.reference]
          .filter(Boolean)
          .join(" · "),
    ],
    ["runEntryPoint", t(ENTRY_POINTS[run.entry_point])],
    [
      "runRequester",
      run.requester && (
        <>
          <RunRequester requester={run.requester} />
          {run.requester.token_name &&
            ` · ${t("apiTokenName")}: ${run.requester.token_name}`}
        </>
      ),
    ],
    [
      "runApprovedBy",
      run.approval && (
        <>
          {run.approval.reviewer.username} ·{" "}
          <Link to={runApprovalUrl(run.approval.id)} onClick={onClose}>
            {t("runApproval")}
          </Link>
        </>
      ),
    ],
    ["runStarted", new Date(run.started).toLocaleString()],
    ["runFinished", run.finished && new Date(run.finished).toLocaleString()],
    ["runDuration", run.duration != null && seconds(run.duration)],
  ];
  const connections = Object.entries(run.connections);
  return (
    <>
      <table className="run-configuration">
        <tbody>
          {rows
            .filter(([, value]) => value != null && value !== false)
            .map(([label, value]) => (
              <tr key={label}>
                <th scope="row">{t(label)}</th>
                <td>{value}</td>
              </tr>
            ))}
          {!!connections.length && (
            <tr>
              <th scope="row">{t("connections")}</th>
              <td>
                {connections.map(([id, connection]) => {
                  const family = FAMILIES.find(
                    (item) => item.family === connection.family,
                  );
                  return (
                    <span className="run-connection" key={id}>
                      <strong>{connection.name}</strong>
                      {family && ` · ${t(family.label)}`}
                      {connection.settings && (
                        <small>{formatSettings(connection.settings)}</small>
                      )}
                    </span>
                  );
                })}
              </td>
            </tr>
          )}
        </tbody>
      </table>
      <RunDefinitionFiles run={run.id} />
    </>
  );
}

/** The project files a run executed, read from its definitions route once opened. */
function RunDefinitionFiles({ run }: { run: string }) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const definitions = useApiResource<RunDefinitions>(
    open ? `/runs/${encodeURIComponent(run)}/definitions` : null,
  );
  return (
    <details
      className="run-definitions"
      onToggle={(event) => setOpen(event.newState === "open")}
    >
      <summary>{t("runDefinitions")}</summary>
      {definitions.error ? (
        <p className="notice error" role="alert">
          {definitions.error}
        </p>
      ) : definitions.data ? (
        definitionFiles(definitions.data).map(([path, text]) => (
          <section key={path}>
            <h5>
              <code>{path}</code>
            </h5>
            <pre className="expression">{text}</pre>
          </section>
        ))
      ) : (
        open && <p className="muted small">{t("loading")}</p>
      )}
    </details>
  );
}
