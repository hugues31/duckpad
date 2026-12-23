import { Loader2 } from "lucide-react";
import { countLabel, useT } from "./i18n";
import { preparationStages } from "./PythonEnvironmentStatus";
import { remainingDuration, remainingSeconds } from "./runEstimate";
import type { ActiveRun } from "./types";
import { useNow } from "./useNow";

/** Keep live execution details out of the project navigation and run controls. */
export default function RunProgress({ run }: { run: ActiveRun }) {
  const t = useT();
  const now = useNow(run.status === "running");
  const seconds = remainingSeconds(run, now);
  const remaining =
    run.status === "running" || run.status === "preparing"
      ? seconds === null
        ? t("estimatingRemaining")
        : t("estimatedRemaining").replace(
            "{duration}",
            remainingDuration(seconds),
          )
      : "";
  // Results the run keeps are settled from its start: they are no progress.
  const kept = Object.values(run.nodes).filter((node) => node.kept).length;
  const nodes = Object.values(run.nodes).filter((node) => !node.kept);
  const partitions = run.partitions;
  const total = partitions ? partitions.selected : nodes.length;
  const completed = partitions
    ? partitions.completed
    : nodes.filter((node) => node.status === "success").length;
  const failed = partitions
    ? partitions.failed
    : nodes.filter((node) => node.status === "failed").length;
  // Nodes blocked by a failure or a cancellation also end their part of the run.
  const settled = partitions
    ? completed + failed
    : nodes.filter((node) => !["pending", "running"].includes(node.status))
        .length;
  const count = total
    ? `${completed}/${total} ${t(partitions ? "partitions" : "nodes")}`
    : "";
  const outcome = [
    count,
    kept ? countLabel(t, kept, "keptResultOne", "keptResultCount") : "",
    failed ? `${failed} ${t("failed")}` : "",
  ]
    .filter(Boolean)
    .join(" · ");
  const phase = run.phase || partitions?.phase;
  const preparation =
    run.status === "preparing" ? run.preparation?.at(-1) : undefined;
  const details = [
    t(run.status),
    run.environment,
    preparation?.stage
      ? `${t("pythonEnvironment")} · ${t(preparationStages[preparation.stage])}`
      : "",
    phase === "values"
      ? t("calculatingValues")
      : phase === "consumers"
        ? t("runningConsumers")
        : phase === "publishing"
          ? t("publishingDatasets")
          : "",
    partitions?.active_keys?.length
      ? `${t("running")}: ${partitions.active_keys.map((key) => String(key.value)).join(", ")}`
      : "",
  ]
    .filter(Boolean)
    .join(" · ");
  const percent = total
    ? Math.min(100, Math.round((100 * settled) / total))
    : undefined;
  return (
    <div className="run-progress" data-paused={run.status === "canceling"}>
      <Loader2 className="spin" size={13} aria-hidden="true" />
      <span className="run-progress-details" title={details}>
        {details}
      </span>
      {outcome && <span className="run-progress-count">{outcome}</span>}
      {remaining && (
        <span className="run-progress-remaining" title={t("remainingTimeHint")}>
          {remaining}
        </span>
      )}
      <div
        className="progress-track"
        role="progressbar"
        aria-label={t("runProgress")}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        aria-valuetext={[details, outcome, remaining]
          .filter(Boolean)
          .join(" · ")}
        data-indeterminate={percent === undefined}
      >
        <div
          style={{ width: percent === undefined ? undefined : `${percent}%` }}
        />
      </div>
    </div>
  );
}
