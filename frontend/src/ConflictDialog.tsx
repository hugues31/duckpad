import { Code2 } from "lucide-react";
import { useState } from "react";
import { api, send } from "./api";
import {
  ConflictHeading,
  ConflictSummary,
  FieldConflictDiff,
  FileConflictDiff,
} from "./ConflictDiff";
import {
  changedLine,
  combinedFiles,
  conflictDrafts,
  conflictPath,
  conflictTitle,
  valueText,
} from "./conflicts";
import ConflictValue from "./ConflictValue";
import type { MergeChoice, MergeConflict } from "./gitTypes";
import { countLabel, useLanguage, useT, type Translate } from "./i18n";
import { Modal } from "./modals";
import { relativeTime } from "./relativeTime";
import { useShell } from "./shell";
import type { Conflict, Snapshot } from "./types";
import { useAsyncAction } from "./useAsyncAction";
import { useWorktree } from "./worktree";

/** Name the versions as the resolution choices do: the saved one, mine, and the one both started from. */
const saveLabels = (t: Translate, author?: string | null) => ({
  current: author
    ? t("versionOf").replace("{author}", author)
    : t("fileVersion"),
  incoming: t("myVersion"),
  base: t("originalVersion"),
});

/** Mine first: the person resolving made the refused save. */
const CHOICES: MergeChoice[] = ["incoming", "current", "base"];

/**
 * Two saves of the branch changed the same points: for each, keep mine, the
 * other person's, or the value both started from. Everything else either save
 * changed is kept.
 */
export function ConflictDialog({
  conflict,
  onClose,
}: {
  conflict: Conflict;
  onClose: () => void;
}) {
  const t = useT();
  const language = useLanguage();
  const author = conflict.current_author;
  const labels = saveLabels(t, author);
  const { openModal } = useShell();
  const { id, commit, snapshot } = useWorktree();
  const { pending, error, run } = useAsyncAction();
  const [revision, setRevision] = useState(conflict.revision);
  const [choices, setChoices] = useState<Record<string, MergeChoice>>({});
  const [code, setCode] = useState<MergeConflict | null>(null);
  if (revision !== conflict.revision) {
    setRevision(conflict.revision);
    setChoices({});
    setCode(null);
  }
  const remaining = conflict.fields.filter((field) => !choices[field.path]);
  const titleOf = (path: string) =>
    conflictTitle(
      path,
      t,
      [conflict.current, conflict.proposal, conflict.base],
      [],
      conflict.node_names,
    );
  const option = (choice: MergeChoice, whole: boolean) =>
    choice === "incoming"
      ? t("keepMine")
      : choice === "current"
        ? author
          ? t("keepTheirs").replace("{author}", author)
          : t("keepSavedVersion")
        : t(whole ? "backToOriginalVersion" : "keepOriginal");
  const save = async () => {
    if (
      await run(async () => {
        await commit(
          () =>
            api<Snapshot>(
              `/conflicts/${conflict.id}/resolve`,
              send({ choice: "choices", choices }),
            ),
          { conflict: conflict.id },
        );
      })
    )
      onClose();
  };
  const branch = snapshot?.worktree.branch ?? "";
  const intro =
    author && conflict.current_date
      ? t("simultaneousIntro")
          .replace("{author}", author)
          .replace("{branch}", branch)
          .replace("{when}", relativeTime(conflict.current_date, language))
      : t("simultaneousIntroUnknown").replace("{branch}", branch);
  return (
    <Modal title={t("simultaneousSaves")} onClose={onClose} wide>
      <div className="modal-content conflict-content">
        <p className="conflict-intro">
          {intro}{" "}
          {countLabel(
            t,
            conflict.fields.length,
            "simultaneousPointOne",
            "simultaneousPointMany",
          )}
        </p>
        <section
          className="merge-conflicts"
          aria-label={t("conflictsToResolve")}
        >
          {conflict.fields.map((field) => {
            const whole = !conflictPath(field.path).parts.length;
            const title = titleOf(field.path);
            return (
              <fieldset
                key={field.path}
                className={`merge-conflict${choices[field.path] ? " resolved" : ""}`}
              >
                <legend>{title}</legend>
                {CHOICES.map((choice) => {
                  const value = field[choice];
                  const excerpt =
                    whole &&
                    (choice === "base"
                      ? changedLine(value, field.incoming) ||
                        changedLine(value, field.current)
                      : changedLine(value, field.base));
                  return (
                    <label key={choice} className={`conflict-option ${choice}`}>
                      <input
                        type="radio"
                        name={field.path}
                        checked={choices[field.path] === choice}
                        disabled={pending}
                        onChange={() =>
                          setChoices((old) => ({
                            ...old,
                            [field.path]: choice,
                          }))
                        }
                      />
                      <span>
                        <strong>{option(choice, whole)}</strong>
                        {!whole ? (
                          <ConflictValue conflict={field} choice={choice} />
                        ) : (
                          (excerpt || !value.present) && (
                            <span className="conflict-value">
                              {value.present ? excerpt : t("absentValue")}
                            </span>
                          )
                        )}
                      </span>
                    </label>
                  );
                })}
                {whole && (
                  <button
                    type="button"
                    className="button secondary small"
                    onClick={() => setCode(field)}
                  >
                    <Code2 size={13} aria-hidden="true" /> {t("compareCode")}
                  </button>
                )}
              </fieldset>
            );
          })}
        </section>
        {error && (
          <div className="notice error" role="alert">
            {error}
          </div>
        )}
      </div>
      <footer>
        <button
          type="button"
          className="text-button conflict-combine"
          disabled={pending}
          onClick={() =>
            openModal({
              kind: "combinedResolution",
              worktree: id,
              conflict: conflict.id,
            })
          }
        >
          {t("combineByHand")}
        </button>
        <span className="muted conflict-remaining" role="status">
          {remaining.length
            ? countLabel(t, remaining.length, "choiceLeftOne", "choiceLeftMany")
            : t("allChosen")}
        </span>
        <button
          type="button"
          className="button secondary"
          disabled={pending}
          onClick={onClose}
        >
          {t("later")}
        </button>
        <button
          type="button"
          className="button primary"
          disabled={pending || remaining.length > 0}
          onClick={() => void save()}
        >
          {t("save")}
        </button>
      </footer>
      {code && (
        <Modal title={titleOf(code.path)} wide onClose={() => setCode(null)}>
          <FileConflictDiff
            conflict={code}
            file={conflictPath(code.path).file}
            labels={labels}
          />
        </Modal>
      )}
    </Modal>
  );
}

export function CombinedResolutionDialog({
  conflict,
  onClose,
}: {
  conflict: Conflict;
  onClose: () => void;
}) {
  const t = useT();
  const labels = saveLabels(t, conflict.current_author);
  const { openModal } = useShell();
  const { id, commit } = useWorktree();
  const [base] = useState(conflict);
  const [drafts, setDrafts] = useState(() => conflictDrafts(conflict));
  const { pending, error, run } = useAsyncAction();
  const stale = base.revision !== conflict.revision;
  const review = () =>
    openModal({ kind: "conflict", worktree: id, conflict: conflict.id });
  const save = async () => {
    if (
      await run(async () => {
        let files: Record<string, string>;
        try {
          files = combinedFiles(base, drafts);
        } catch {
          throw new Error(t("conflictInvalidValue"));
        }
        await commit(
          () =>
            api<Snapshot>(
              `/conflicts/${base.id}/resolve`,
              send({ choice: "combined", files }),
            ),
          { conflict: base.id },
        );
      })
    )
      onClose();
  };
  return (
    <Modal title={t("combineByHandTitle")} onClose={onClose} wide>
      <div className="modal-content conflict-content">
        <ConflictSummary conflicts={base.fields} />
        <p className="muted">{t("combinedConflictHint")}</p>
        {base.fields.map((field) => {
          const { file, parts } = conflictPath(field.path);
          const draft = drafts[field.path];
          const title = conflictTitle(
            field.path,
            t,
            [base.current, base.proposal, base.base],
            [],
            base.node_names,
          );
          const update = (change: Partial<typeof draft>) =>
            setDrafts((old) => ({
              ...old,
              [field.path]: { ...old[field.path], ...change },
            }));
          return (
            <section className="conflict-card" key={field.path}>
              <h3>
                <ConflictHeading title={title} path={field.path} />
              </h3>
              {parts.length ? (
                <>
                  <FieldConflictDiff conflict={field} labels={labels} />
                  <label className="conflict-result">
                    {t("combinedValue")}
                    <textarea
                      aria-label={`${title} · ${t("combinedValue")}`}
                      value={draft.text}
                      disabled={!draft.present || pending || stale}
                      onChange={(event) => update({ text: event.target.value })}
                    />
                  </label>
                </>
              ) : (
                <FileConflictDiff
                  conflict={field}
                  file={file}
                  labels={labels}
                  text={draft.text}
                  onChange={
                    draft.present && !pending && !stale
                      ? (text) => update({ text })
                      : undefined
                  }
                />
              )}
              {(!field.current.present || !field.incoming.present) && (
                <label className="conflict-presence">
                  <input
                    type="checkbox"
                    checked={draft.present}
                    disabled={pending || stale}
                    onChange={(event) =>
                      update({
                        present: event.target.checked,
                        // Keeping content deleted by the proposal starts from the saved version.
                        ...(event.target.checked &&
                          !draft.text && { text: valueText(field.current) }),
                      })
                    }
                  />{" "}
                  {t("conflictKeepContent")}
                </label>
              )}
            </section>
          );
        })}
        {error && (
          <div className="notice error" role="alert">
            {error}
          </div>
        )}
        {stale && (
          <div className="notice" role="status">
            {t("conflictRefreshed")}
          </div>
        )}
      </div>
      <footer>
        <button
          className="button secondary"
          onClick={review}
          disabled={pending}
        >
          {stale ? t("reviewChanges") : t("cancel")}
        </button>
        <button
          className="button primary"
          onClick={save}
          disabled={pending || stale}
        >
          {t("save")}
        </button>
      </footer>
    </Modal>
  );
}
