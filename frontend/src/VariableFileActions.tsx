import {
  ChevronDown,
  Download,
  FileSpreadsheet,
  FileText,
  Upload,
} from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { ActionMenu } from "./ActionMenu";
import { countLabel, useT } from "./i18n";
import { ModalForm } from "./modals";
import type { Environment, Json, Snapshot } from "./types";
import {
  issueLocation,
  planImport,
  readVariablesFile,
  variablesCsv,
  variablesWorkbook,
  type Declarations,
  type ImportChange,
  type ImportFile,
  type ImportIssue,
} from "./variableFiles";
import { declarations, fill, formatVariableValue } from "./variables";

const XLSX_TYPE =
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
/** Issues listed in the import dialog; the others are only counted. */
const SHOWN_ISSUES = 30;

/** Save a file built in the browser. */
function saveFile(data: BlobPart, name: string, type: string) {
  const url = URL.createObjectURL(new Blob([data], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  // Leave the object URL alive long enough for the browser to start reading it.
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** A file name part: lowercase words joined by hyphens. */
const slug = (text: string) =>
  text
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");

/** Download the declarations of the branch as a CSV file or a formatted workbook. */
export function VariableExport({
  snapshot,
  environments,
  project,
  disabled,
}: {
  snapshot: Snapshot;
  environments: Environment[];
  project: string;
  disabled: boolean;
}) {
  const t = useT();
  const trigger = useRef<HTMLButtonElement>(null);
  const [position, setPosition] = useState<{ x: number; y: number } | null>(
    null,
  );
  const branch = snapshot.worktree.branch;
  const name = [slug(project) || "duckpad", slug(branch), "variables"]
    .filter(Boolean)
    .join("-");
  const variables = () => declarations(snapshot.bundle) ?? {};
  return (
    <>
      <button
        ref={trigger}
        className="button secondary small"
        aria-haspopup="menu"
        aria-expanded={!!position}
        title={t("exportVariablesHint")}
        disabled={disabled}
        onClick={() => {
          const bounds = trigger.current!.getBoundingClientRect();
          setPosition({ x: bounds.right, y: bounds.bottom + 4 });
        }}
      >
        <Download size={14} />
        {t("exportVariables")}
        <ChevronDown size={13} />
      </button>
      {position && (
        <ActionMenu
          label={t("exportVariables")}
          position={position}
          align="end"
          onClose={() => {
            setPosition(null);
            trigger.current?.focus();
          }}
          items={[
            {
              id: "xlsx",
              icon: FileSpreadsheet,
              label: t("exportVariablesXlsx"),
              hint: t("exportVariablesXlsxHint"),
              run: () =>
                void variablesWorkbook({
                  variables: variables(),
                  environments,
                  project,
                  branch,
                  date: new Date(),
                  t,
                }).then((data) =>
                  saveFile(data as BlobPart, `${name}.xlsx`, XLSX_TYPE),
                ),
            },
            {
              id: "csv",
              icon: FileText,
              label: t("exportVariablesCsv"),
              hint: t("exportVariablesCsvHint"),
              run: () =>
                saveFile(
                  variablesCsv(
                    variables(),
                    environments.map((item) => item.id),
                  ),
                  `${name}.csv`,
                  "text/csv;charset=utf-8",
                ),
            },
          ]}
        />
      )}
    </>
  );
}

/** Choose a CSV or XLSX file, then review what importing it changes. */
export function VariableImport({
  snapshot,
  environments,
  disabled,
  onSave,
  onImported,
}: {
  snapshot: Snapshot;
  environments: Environment[];
  disabled: boolean;
  onSave: (
    base: Snapshot,
    change: (variables: Declarations) => void,
  ) => Promise<Snapshot>;
  onImported: (message: string) => void;
}) {
  const t = useT();
  const input = useRef<HTMLInputElement>(null);
  const [opened, setOpened] = useState<{
    name: string;
    file?: ImportFile;
    error?: string;
  } | null>(null);
  const current = declarations(snapshot.bundle) ?? {};
  return (
    <>
      <button
        className="button secondary small"
        title={t("importVariablesHint")}
        disabled={disabled}
        onClick={() => input.current?.click()}
      >
        <Upload size={14} />
        {t("importVariables")}
      </button>
      <input
        ref={input}
        type="file"
        hidden
        aria-label={t("importVariablesHint")}
        accept={`.csv,.xlsx,text/csv,${XLSX_TYPE}`}
        onChange={async (event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (!file) return;
          if (!/\.(csv|xlsx)$/i.test(file.name)) {
            setOpened({ name: file.name, error: t("importUnsupportedFile") });
            return;
          }
          try {
            setOpened({
              name: file.name,
              file: await readVariablesFile(
                file,
                current,
                environments.map((item) => item.id),
                t,
              ),
            });
          } catch (e) {
            setOpened({
              name: file.name,
              error: fill(t("importFileFailed"), {
                file: file.name,
                error: (e as Error).message,
              }),
            });
          }
        }}
      />
      {opened && (
        <ImportDialog
          name={opened.name}
          file={opened.file}
          error={opened.error}
          snapshot={snapshot}
          current={current}
          onSave={onSave}
          onImported={onImported}
          onClose={() => setOpened(null)}
        />
      )}
    </>
  );
}

function IssueList({ issues }: { issues: ImportIssue[] }) {
  const t = useT();
  return (
    <ul className="import-issues">
      {issues.slice(0, SHOWN_ISSUES).map((issue, i) => (
        <li key={i}>
          {issue.row !== undefined && (
            <strong>{issueLocation(issue, t)}</strong>
          )}
          {issue.message}
        </li>
      ))}
      {issues.length > SHOWN_ISSUES && (
        <li>
          {fill(t("importMoreIssues"), {
            count: issues.length - SHOWN_ISSUES,
          })}
        </li>
      )}
    </ul>
  );
}

function ImportDialog({
  name,
  file,
  error,
  snapshot,
  current,
  onSave,
  onImported,
  onClose,
}: {
  name: string;
  file?: ImportFile;
  error?: string;
  snapshot: Snapshot;
  current: Declarations;
  onSave: (
    base: Snapshot,
    change: (variables: Declarations) => void,
  ) => Promise<Snapshot>;
  onImported: (message: string) => void;
  onClose: () => void;
}) {
  const t = useT();
  const [remove, setRemove] = useState(false);
  const plan = useMemo(
    () => (file ? planImport(current, file, t) : null),
    [current, file, t],
  );
  const used = (variable: string) =>
    !!snapshot.variables?.declarations[variable]?.usages.length;
  // Like the editor, the import never deletes a variable that nodes still use.
  const deletable = plan?.missing.filter((item) => !used(item)) ?? [];
  const kept = plan?.missing.filter(used) ?? [];
  const removed = remove ? deletable : [];
  const changes = plan?.changes.filter((item) => item.status !== "unchanged");
  const count = (status: string) =>
    plan?.changes.filter((item) => item.status === status).length ?? 0;
  const added = count("added");
  const changed = count("changed");
  const errors = error ? [{ message: error }] : (plan?.errors ?? []);
  const empty = !added && !changed && !removed.length;
  const shown = (value: Json | undefined) =>
    value === undefined ? "—" : formatVariableValue(value);
  /** What changes in a variable: its type and values before and after. */
  const detail = ({ status, fields, before, after }: ImportChange) => {
    if (status === "added")
      return [
        after.type,
        after.from
          ? t("computedFromNode")
          : "default" in after && shown(after.default),
      ]
        .filter(Boolean)
        .join(" · ");
    return fields
      .map((field) => {
        if (field === "description") return t("variableDescription");
        if (field === "source") return t("variableMode");
        const [from, to] =
          field === "type"
            ? [before!.type, after.type]
            : field === "default"
              ? [shown(before!.default), shown(after.default)]
              : [
                  shown(before!.environments?.[field]),
                  shown(after.environments?.[field]),
                ];
        const label =
          field === "type"
            ? t("variableType")
            : field === "default"
              ? t("defaultValue")
              : field;
        return `${label}: ${from} → ${to}`;
      })
      .join(" · ");
  };
  return (
    <ModalForm
      title={t("importVariablesTitle")}
      wide
      className="variable-import"
      submitLabel={t("importVariables")}
      disabled={!!errors.length || empty}
      onSubmit={async () => {
        await onSave(snapshot, (variables) => {
          for (const item of removed) delete variables[item];
          Object.assign(variables, plan!.updates);
        });
        onImported(
          fill(t("variablesImported"), {
            added,
            changed,
            removed: removed.length,
          }),
        );
      }}
      onClose={onClose}
    >
      <p className="import-source">
        <FileSpreadsheet size={15} aria-hidden="true" />
        <span>
          <strong>{name}</strong>
          {!!file?.sheets.length && (
            <small>
              {fill(t("importSheets"), { sheets: file.sheets.join(", ") })}
            </small>
          )}
        </span>
      </p>
      {errors.length ? (
        <div className="notice error" role="alert">
          <p>{t("importFixErrors")}</p>
          <IssueList issues={errors} />
        </div>
      ) : (
        <>
          <ul className="import-summary" aria-label={t("importSummary")}>
            <li className={added ? "added" : ""}>
              {countLabel(t, added, "importNewOne", "importNewMany")}
            </li>
            <li className={changed ? "changed" : ""}>
              {countLabel(t, changed, "importChangedOne", "importChangedMany")}
            </li>
            <li>
              {countLabel(
                t,
                count("unchanged"),
                "importUnchangedOne",
                "importUnchangedMany",
              )}
            </li>
            {remove && (
              <li className="removed">
                {countLabel(
                  t,
                  removed.length,
                  "importDeletedOne",
                  "importDeletedMany",
                )}
              </li>
            )}
          </ul>
          {empty && <p className="muted">{t("importNothing")}</p>}
          {!!changes?.length && (
            <ul className="import-changes">
              {changes.map((item) => (
                <li key={item.name}>
                  <span className={`badge ${item.status}`}>
                    {t(
                      item.status === "added" ? "importAdded" : "importChanged",
                    )}
                  </span>
                  <code>{item.name}</code>
                  <small>{detail(item)}</small>
                </li>
              ))}
            </ul>
          )}
          {!!plan?.warnings.length && (
            <div className="notice warning">
              <IssueList issues={plan.warnings} />
            </div>
          )}
          {!!deletable.length && (
            <label className="check-row">
              <input
                type="checkbox"
                checked={remove}
                onChange={(e) => setRemove(e.target.checked)}
              />
              <span>
                {t("importDeleteMissing")}
                <small>{deletable.join(", ")}</small>
              </span>
            </label>
          )}
          {!!kept.length && (
            <p className="muted small">
              {fill(t("importKeptUsed"), { names: kept.join(", ") })}
            </p>
          )}
        </>
      )}
      {!!file?.ignoredColumns.length && (
        <p className="muted small">
          {fill(t("importIgnoredColumns"), {
            columns: file.ignoredColumns.join(", "),
          })}
        </p>
      )}
      {!!file?.ignoredSheets.length && (
        <p className="muted small">
          {fill(t("importIgnoredSheets"), {
            sheets: file.ignoredSheets.join(", "),
          })}
        </p>
      )}
    </ModalForm>
  );
}
