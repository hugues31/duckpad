import { useT } from "./i18n";
import { ReplacedDatasetNames } from "./ReplacedDatasets";
import type { RunPlan } from "./types";
import { VariableValues } from "./VariableFields";

/**
 * What a person must know before approving a run: the published datasets it
 * replaces, the variables it uses, the Python it executes and the writes it
 * cannot undo.
 */
export default function RunEffects({
  plan,
}: {
  plan: Partial<
    Pick<
      RunPlan,
      | "environment"
      | "variables"
      | "python_nodes"
      | "exports"
      | "published_datasets"
    >
  >;
}) {
  const t = useT();
  const environment = plan.environment || "";
  return (
    <>
      <ReplacedDatasetNames datasets={plan.published_datasets ?? []} />
      {!!Object.keys(plan.variables || {}).length && (
        <>
          <h4>
            {t("variablesUsedByRun").replace("{environment}", environment)}
          </h4>
          <VariableValues
            variables={plan.variables || {}}
            environment={environment}
          />
        </>
      )}
      {!!plan.python_nodes?.length && (
        <div className="notice">
          <strong>{t("pythonExecution")}</strong>
          <p>{t("pythonTrustHint")}</p>
          <ul>
            {plan.python_nodes.map((node) => (
              <li key={node.node}>{node.label}</li>
            ))}
          </ul>
        </div>
      )}
      {!!plan.exports?.length && (
        <div className="notice error">
          <strong>{t("assistantIrreversibleExports")}</strong>
          <ul>
            {plan.exports.map((item) => (
              <li key={item.node}>
                {item.label} ({item.node})
                {item.connections.length
                  ? ` · ${item.connections.join(", ")}`
                  : ""}
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
}
