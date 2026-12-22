import { useState } from "react";
import { createPortal } from "react-dom";
import {
  resourceDisplayName,
  type SharedDescriptionEntryPayload,
  type SharedResourceInfo,
} from "./columnDocumentation";
import { useT } from "./i18n";
import { ModalForm } from "./modals";

export interface ShareableDescriptionItem {
  id: string;
  target: "resource" | "column";
  outputColumn: string;
  sourceColumn: string;
  label: string;
  projectText: string;
  sharedText: string;
}

type ConflictChoice = "keep_both" | "replace_shared" | "use_shared";

/**
 * Bulk-share descriptions already written in a project to the shared connection
 * store. Any item whose shared description differs shows both texts and leaves
 * both untouched unless the user explicitly chooses to replace or adopt it.
 */
export default function ShareDescriptionsModal({
  resource,
  projectName,
  items,
  onClose,
  onApply,
}: {
  resource: SharedResourceInfo;
  projectName: string;
  items: ShareableDescriptionItem[];
  onClose: () => void;
  onApply: (
    sharedEntries: SharedDescriptionEntryPayload[],
    clearProject: ShareableDescriptionItem[],
  ) => Promise<void>;
}) {
  const t = useT();
  const ready = items.filter(
    (item) => !item.sharedText || item.sharedText === item.projectText,
  );
  const conflicts = items.filter(
    (item) => item.sharedText && item.sharedText !== item.projectText,
  );
  const [checked, setChecked] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(ready.map((item) => [item.id, true])),
  );
  const [choices, setChoices] = useState<Record<string, ConflictChoice>>(() =>
    Object.fromEntries(conflicts.map((item) => [item.id, "keep_both"])),
  );

  const selectedReady = ready.filter((item) => checked[item.id]);
  const resolvedConflicts = conflicts.filter(
    (item) => choices[item.id] !== "keep_both",
  );
  const hasAction = selectedReady.length > 0 || resolvedConflicts.length > 0;

  return createPortal(
    <ModalForm
      title={t("shareDescriptionsTitle")}
      submitLabel={t("shareDescriptionsSubmit")}
      disabled={!hasAction}
      onClose={onClose}
      onSubmit={async () => {
        const sharedEntries: SharedDescriptionEntryPayload[] = [];
        const clearProject: ShareableDescriptionItem[] = [];
        for (const item of selectedReady) {
          if (!item.sharedText) {
            sharedEntries.push({
              target: item.target,
              column: item.sourceColumn,
              description: item.projectText,
            });
          }
          clearProject.push(item);
        }
        for (const item of resolvedConflicts) {
          const choice = choices[item.id];
          if (choice === "replace_shared") {
            sharedEntries.push({
              target: item.target,
              column: item.sourceColumn,
              description: item.projectText,
            });
            clearProject.push(item);
          } else if (choice === "use_shared") {
            clearProject.push(item);
          }
        }
        if (!sharedEntries.length && !clearProject.length) return false;
        await onApply(sharedEntries, clearProject);
      }}
    >
      {({ pending }) => (
        <div className="share-descriptions-body">
          <p className="muted small">
            {t("shareDescriptionsLead")
              .replace("{project}", projectName)
              .replace("{connection}", resource.connection_name)
              .replace("{resource}", resourceDisplayName(resource))}
          </p>

          {ready.length > 0 && (
            <section className="share-descriptions-section">
              <h4>{t("shareDescriptionsReadyHeading")}</h4>
              <ul className="share-descriptions-list">
                {ready.map((item) => (
                  <li key={item.id}>
                    <label>
                      <input
                        type="checkbox"
                        disabled={pending}
                        checked={Boolean(checked[item.id])}
                        onChange={(event) =>
                          setChecked({
                            ...checked,
                            [item.id]: event.target.checked,
                          })
                        }
                      />
                      <div>
                        <strong>{item.label}</strong>
                        <p>{item.projectText}</p>
                        {item.sharedText === item.projectText && (
                          <small className="muted">
                            {t("shareDescriptionsAlreadySame")}
                          </small>
                        )}
                      </div>
                    </label>
                  </li>
                ))}
              </ul>
            </section>
          )}

          {conflicts.length > 0 && (
            <section className="share-descriptions-section">
              <h4>{t("shareDescriptionsConflictsHeading")}</h4>
              <p className="muted small">
                {t("shareDescriptionsConflictsLead")}
              </p>
              <div className="share-conflicts-list">
                {conflicts.map((item) => {
                  const value = choices[item.id] || "keep_both";
                  return (
                    <fieldset
                      key={item.id}
                      className="share-conflict-card"
                      disabled={pending}
                    >
                      <legend>{item.label}</legend>
                      <div className="share-conflict-compare">
                        <div>
                          <span className="eyebrow">
                            {t("shareDescriptionsProjectValue").replace(
                              "{project}",
                              projectName,
                            )}
                          </span>
                          <p>{item.projectText}</p>
                        </div>
                        <div>
                          <span className="eyebrow">
                            {t("shareDescriptionsSharedValue")}
                          </span>
                          <p>{item.sharedText}</p>
                        </div>
                      </div>
                      <div className="share-conflict-choices">
                        {(
                          [
                            ["keep_both", "shareConflictKeepBoth"],
                            ["replace_shared", "shareConflictReplaceShared"],
                            ["use_shared", "shareConflictUseShared"],
                          ] as const
                        ).map(([choice, labelKey]) => (
                          <label key={choice}>
                            <input
                              type="radio"
                              name={`share-conflict-${item.id}`}
                              checked={value === choice}
                              onChange={() =>
                                setChoices({ ...choices, [item.id]: choice })
                              }
                            />
                            <span>{t(labelKey)}</span>
                          </label>
                        ))}
                      </div>
                    </fieldset>
                  );
                })}
              </div>
            </section>
          )}
        </div>
      )}
    </ModalForm>,
    document.body,
  );
}
