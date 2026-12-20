import { countLabel, type Translate, type TranslationKey } from "./i18n";
import { displayNodeName } from "./nodeNames";
import { failureMessage } from "./problems";
import { seconds } from "./results";
import type { ToastTone } from "./toasts";
import type { ExternalOutcome, Run } from "./types";

/** The short label of each outcome of a write outside Duckpad. */
export const EXTERNAL_OUTCOME_LABELS: Record<ExternalOutcome, TranslationKey> =
  {
    completed: "completed",
    failed: "failed",
    partial_or_unknown: "partialOrUnknown",
    unknown: "unknown",
  };

/**
 * What a successful run of the whole flow kept and computed, or nothing to say when
 * it computed every node.
 */
export function keptSummary(run: Run, t: Translate) {
  if (run.status !== "success" || run.scope !== null) return "";
  const nodes = Object.values(run.nodes);
  const kept = nodes.filter((node) => node.kept).length;
  if (!kept) return "";
  if (kept === nodes.length) return t("runKeptEverything");
  return [
    countLabel(t, nodes.length - kept, "nodeRunOne", "nodeRunCount"),
    countLabel(t, kept, "keptResultOne", "keptResultCount"),
  ].join(" · ");
}

/** What the toast says when a run launched here ends. */
export interface RunOutcome {
  tone: ToastTone;
  message: string;
  description: string;
  /** The first node that failed, whose error the toast offers to show. */
  failedNode?: string;
  /** The run kept valid results, which running everything computes again. */
  kept: boolean;
}

const ENDED: Partial<Record<Run["status"], [ToastTone, TranslationKey]>> = {
  success: ["success", "runEndedSuccess"],
  partial_failure: ["warning", "runEndedPartialFailure"],
  failed: ["error", "runEndedFailed"],
  canceled: ["info", "runEndedCanceled"],
  interrupted: ["error", "runEndedInterrupted"],
};

/** The outcome of a run that ended, or null while it is still going. */
export function runOutcome(run: Run, t: Translate): RunOutcome | null {
  const ended = ENDED[run.status];
  if (!ended) return null;
  const [tone, message] = ended;
  const summary = keptSummary(run, t);
  const nodes = Object.entries(run.nodes);
  // A run that kept every result did nothing else to report.
  if (summary && nodes.every(([, node]) => node.kept))
    return { tone: "info", message: summary, description: "", kept: true };
  const failed = nodes.filter(([, node]) => node.status === "failed");
  const details =
    run.status === "success"
      ? summary || countLabel(t, nodes.length, "nodeRunOne", "nodeRunCount")
      : failed.length
        ? countLabel(t, failed.length, "nodeFailedOne", "nodeFailedCount")
        : run.error
          ? failureMessage(t, run)
          : "";
  return {
    tone,
    message: t(message),
    description: [
      run.scope !== null && displayNodeName(run.scope_name, run.scope, t),
      details,
      run.duration != null && seconds(run.duration),
    ]
      .filter(Boolean)
      .join(" · "),
    failedNode: failed[0]?.[0],
    kept: !!summary,
  };
}
