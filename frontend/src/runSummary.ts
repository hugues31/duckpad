import { countLabel, type Translate, type TranslationKey } from "./i18n";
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
