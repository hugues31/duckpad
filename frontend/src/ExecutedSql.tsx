import { lazy, Suspense, useState } from "react";
import { useT } from "./i18n";
import type { NodeRunDetail, RunNode } from "./types";
import { useApiResource } from "./useApiResource";
import { StatementVariables } from "./VariableFields";

const CodeEditor = lazy(() => import("./Editor"));

/** The statements a run executed for a node, with their bound values and variables. */
function ExecutedStatements({
  statements,
  environment,
}: {
  statements: NodeRunDetail["statements"];
  environment: string;
}) {
  const t = useT();
  return (
    <>
      <Suspense fallback={<p>{t("loading")}</p>}>
        <CodeEditor
          value={statements
            .map((s) =>
              s.materialization_sql
                ? s.materialization_sql.join(";\n") + ";"
                : s.sql + ";",
            )
            .join("\n\n")}
          readOnly
          height="260px"
        />
      </Suspense>
      <StatementVariables statements={statements} environment={environment} />
      {statements.some((s) => Object.keys(s.bindings || {}).length > 0) && (
        <>
          <h4>{t("bindings")}</h4>
          <pre className="expression">
            {JSON.stringify(
              Object.assign({}, ...statements.map((s) => s.bindings)),
              null,
              2,
            )}
          </pre>
        </>
      )}
    </>
  );
}

/** Executed SQL of a node whose statements are at hand; Monaco loads once it is opened. */
export default function ExecutedSql({
  statements,
  environment,
}: {
  statements: NodeRunDetail["statements"];
  environment: string;
}) {
  const t = useT();
  const [open, setOpen] = useState(false);
  return (
    <details
      className="executed-sql"
      onToggle={(event) => setOpen(event.newState === "open")}
    >
      <summary>{t("executedSqlTitle")}</summary>
      {open && (
        <ExecutedStatements statements={statements} environment={environment} />
      )}
    </details>
  );
}

/** Executed SQL of a node in a run, read from the run's node route once it is opened. */
export function RunNodeSql({
  run,
  node,
  environment,
}: {
  run: string;
  node: string;
  environment: string;
}) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const detail = useApiResource<RunNode>(
    open
      ? `/runs/${encodeURIComponent(run)}/nodes/${encodeURIComponent(node)}`
      : null,
  );
  const statements = detail.data?.node.statements;
  return (
    <details
      className="executed-sql"
      onToggle={(event) => setOpen(event.newState === "open")}
    >
      <summary>{t("executedSqlTitle")}</summary>
      {detail.error ? (
        <p className="notice error" role="alert">
          {detail.error}
        </p>
      ) : statements ? (
        statements.length ? (
          <ExecutedStatements
            statements={statements}
            environment={environment}
          />
        ) : (
          <p className="muted small">{t("noExecutedSql")}</p>
        )
      ) : (
        open && <p className="muted small">{t("loading")}</p>
      )}
    </details>
  );
}
