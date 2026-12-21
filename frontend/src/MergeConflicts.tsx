import { Code2 } from "lucide-react";
import { useState } from "react";
import { FileConflictDiff } from "./ConflictDiff";
import { conflictEntity } from "./comparisonModel";
import { conflictPath, conflictTitle, valueText } from "./conflicts";
import type { MergeChoice, MergeConflict, MergeReview } from "./gitTypes";
import { countLabel, useT } from "./i18n";
import { Modal } from "./modals";

const CHOICES: MergeChoice[] = ["current", "incoming", "base"];

/**
 * The fields both branches changed, as cards: keep the destination's value,
 * take the branch's, or return to the value they started from.
 */
export default function MergeConflicts({
  review,
  files,
  disabled,
  selected,
  onChoose,
  onLocate,
}: {
  review: MergeReview;
  /** The destination's files, to name elements the review does not list. */
  files: Record<string, string>;
  disabled: boolean;
  selected: string | null;
  onChoose: (path: string, choice: MergeChoice) => void;
  /** Show the element a conflict is about. */
  onLocate: (entity: string) => void;
}) {
  const t = useT();
  const [code, setCode] = useState<MergeConflict | null>(null);
  if (!review.conflicts.length) return null;
  const option = (choice: MergeChoice) =>
    choice === "current"
      ? t("keepBranch").replace("{branch}", review.destination)
      : choice === "incoming"
        ? t("takeBranch").replace("{branch}", review.source)
        : t("keepOriginal");
  return (
    <section className="merge-conflicts" aria-label={t("conflictsToResolve")}>
      <h3>
        {review.unresolved.length
          ? countLabel(
              t,
              review.unresolved.length,
              "conflictLeftOne",
              "conflictLeftMany",
            )
          : t("conflictsResolved")}
      </h3>
      <p className="muted">{t("conflictsHint")}</p>
      {review.conflicts.map((conflict) => {
        const entity = conflictEntity(conflict.path);
        const whole = !conflictPath(conflict.path).parts.length;
        const title = conflictTitle(
          conflict.path,
          t,
          [files],
          review.comparison.entities,
          review.node_names,
        );
        return (
          <fieldset
            key={conflict.path}
            className={`merge-conflict${conflict.choice ? " resolved" : ""}${entity === selected ? " active" : ""}`}
          >
            <legend>
              <button
                type="button"
                className="text-button"
                onClick={() => onLocate(entity)}
              >
                {title}
              </button>
            </legend>
            {CHOICES.map((choice) => {
              const value = conflict[choice];
              return (
                <label key={choice} className={`conflict-option ${choice}`}>
                  <input
                    type="radio"
                    name={conflict.path}
                    checked={conflict.choice === choice}
                    disabled={disabled}
                    onChange={() => onChoose(conflict.path, choice)}
                  />
                  <span>
                    <strong>{option(choice)}</strong>
                    {!whole && (
                      <span className="conflict-value">
                        {value.present
                          ? valueText(value) || "—"
                          : t("absentValue")}
                      </span>
                    )}
                  </span>
                </label>
              );
            })}
            {whole && (
              <button
                type="button"
                className="button secondary small"
                onClick={() => setCode(conflict)}
              >
                <Code2 size={13} aria-hidden="true" /> {t("compareTheVersions")}
              </button>
            )}
          </fieldset>
        );
      })}
      {code && (
        <Modal
          title={conflictTitle(
            code.path,
            t,
            [files],
            review.comparison.entities,
            review.node_names,
          )}
          wide
          onClose={() => setCode(null)}
        >
          <FileConflictDiff
            conflict={code}
            file={conflictPath(code.path).file}
            labels={{
              current: review.destination,
              incoming: review.source,
              base: t("originalVersion"),
            }}
          />
        </Modal>
      )}
    </section>
  );
}
