import { definitionLines, valueText } from "./conflicts";
import type { MergeChoice, MergeConflict } from "./gitTypes";
import { useT } from "./i18n";

/** One version of a field both sides changed; a definition shows only the parts that differ. */
export default function ConflictValue({
  conflict,
  choice,
}: {
  conflict: MergeConflict;
  choice: MergeChoice;
}) {
  const t = useT();
  const value = conflict[choice];
  const lines = value.present ? definitionLines(conflict, choice) : null;
  if (!lines)
    return (
      <span className="conflict-value">
        {value.present ? valueText(value) || "—" : t("absentValue")}
      </span>
    );
  return (
    <>
      {lines.map(({ label, value }) => (
        <span key={label} className="conflict-part">
          {t(label)} <span className="conflict-value">{value || "—"}</span>
        </span>
      ))}
    </>
  );
}
