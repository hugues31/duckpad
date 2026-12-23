import {
  ChevronDown,
  Download,
  FileSpreadsheet,
  FileText,
  Upload,
} from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { ActionMenu } from "./ActionMenu";
import { api, saveBlob, send, withQuery } from "./api";
import {
  catalogCsv,
  catalogWorkbook,
  planCatalogImport,
  readCatalogFile,
  type CatalogImportIssue,
  type CatalogImportScopeTarget,
  type ParsedCatalogFile,
} from "./catalogFiles";
import { issueLocation } from "./variableFiles";
import { notifySharedDescriptionsChanged } from "./columnDocumentation";
import type {
  CatalogConnectionMeta,
  CatalogExportResponse,
} from "./dataCatalogTypes";
import { countLabel, useT } from "./i18n";
import { ModalForm } from "./modals";
import { toast } from "./toasts";
import { fill } from "./variables";

const XLSX_TYPE =
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
const SHOWN_ISSUES = 30;
const SHOWN_CHANGES = 100;

const slug = (text: string) =>
  text
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");

function exportEndpoint(
  connectionId: string,
  target?: CatalogImportScopeTarget,
) {
  return withQuery("/data-catalog/export", {
    connection: connectionId,
    ...(target
      ? {
          kind: target.kind,
          schema: target.schema,
          name: target.name,
        }
      : {}),
  });
}

function exportFilename(
  connectionName: string,
  target?: CatalogImportScopeTarget,
) {
  const parts = [slug(connectionName) || "catalog"];
  if (target) {
    if (target.schema) parts.push(slug(target.schema));
    parts.push(slug(target.name));
  }
  parts.push("descriptions");
  return parts.filter(Boolean).join("-");
}

/** Export menu offering CSV and XLSX for the selected table/file or the whole connection. */
export function CatalogExportButton({
  connection,
  target,
}: {
  connection: CatalogConnectionMeta;
  target?: CatalogImportScopeTarget;
}) {
  const t = useT();
  const trigger = useRef<HTMLButtonElement>(null);
  const [position, setPosition] = useState<{ x: number; y: number } | null>(
    null,
  );
  const [busy, setBusy] = useState(false);

  async function runExport(
    format: "xlsx" | "csv",
    scope: "resource" | "connection",
  ) {
    setBusy(true);
    try {
      const exportTarget = scope === "resource" ? target : undefined;
      const data = await api<CatalogExportResponse>(
        exportEndpoint(connection.id, exportTarget),
      );
      const base = exportFilename(connection.name, exportTarget);
      if (format === "csv") {
        saveBlob(
          new Blob([catalogCsv(data)], { type: "text/csv;charset=utf-8" }),
          `${base}.csv`,
        );
      } else {
        const bytes = await catalogWorkbook({ data, date: new Date(), t });
        saveBlob(
          new Blob([bytes as BlobPart], { type: XLSX_TYPE }),
          `${base}.xlsx`,
        );
      }
    } catch (error) {
      toast.error(error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <button
        ref={trigger}
        type="button"
        className="button secondary small"
        aria-haspopup="menu"
        aria-expanded={!!position}
        disabled={busy}
        onClick={() => {
          const bounds = trigger.current!.getBoundingClientRect();
          setPosition({ x: bounds.right, y: bounds.bottom + 4 });
        }}
      >
        <Download size={14} aria-hidden="true" />
        {t("catalogExport")}
        <ChevronDown size={13} aria-hidden="true" />
      </button>
      {position && (
        <ActionMenu
          label={t("catalogExport")}
          position={position}
          align="end"
          onClose={() => {
            setPosition(null);
            trigger.current?.focus();
          }}
          items={[
            ...(target
              ? [
                  {
                    id: "resource-xlsx",
                    icon: FileSpreadsheet,
                    label: t(
                      target.kind === "table"
                        ? "catalogExportTableXlsx"
                        : "catalogExportFileXlsx",
                    ),
                    hint: t("exportVariablesXlsxHint"),
                    run: () => void runExport("xlsx", "resource"),
                  },
                  {
                    id: "resource-csv",
                    icon: FileText,
                    label: t(
                      target.kind === "table"
                        ? "catalogExportTableCsv"
                        : "catalogExportFileCsv",
                    ),
                    hint: t("exportVariablesCsvHint"),
                    run: () => void runExport("csv", "resource"),
                  },
                ]
              : []),
            {
              id: "connection-xlsx",
              icon: FileSpreadsheet,
              label: t("catalogExportConnectionXlsx"),
              hint: connection.name,
              run: () => void runExport("xlsx", "connection"),
            },
            {
              id: "connection-csv",
              icon: FileText,
              label: t("catalogExportConnectionCsv"),
              hint: connection.name,
              run: () => void runExport("csv", "connection"),
            },
          ]}
        />
      )}
    </>
  );
}

/** Import CSV or XLSX descriptions for the selected table/file or the whole connection. */
export function CatalogImportButton({
  connection,
  target,
  onImported,
}: {
  connection: CatalogConnectionMeta;
  target?: CatalogImportScopeTarget;
  onImported: () => Promise<void> | void;
}) {
  const t = useT();
  const trigger = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [menuPosition, setMenuPosition] = useState<{
    x: number;
    y: number;
  } | null>(null);
  const scopeRef = useRef<"resource" | "connection">(
    target ? "resource" : "connection",
  );
  const [opened, setOpened] = useState<{
    name: string;
    scope: "resource" | "connection";
    current?: CatalogExportResponse;
    file?: ParsedCatalogFile;
    error?: string;
  } | null>(null);

  function pickFile(nextScope: "resource" | "connection") {
    scopeRef.current = nextScope;
    input.current?.click();
  }

  const disabledReason = !connection.can_edit
    ? connection.edit_reason === "admins_only"
      ? t("sharedDescriptionsAdminsOnly")
      : t("sharedDescriptionsEditorsOnly")
    : undefined;

  return (
    <>
      <button
        ref={trigger}
        type="button"
        className="button secondary small"
        aria-haspopup={target ? "menu" : undefined}
        aria-expanded={target ? !!menuPosition : undefined}
        disabled={!connection.can_edit}
        title={disabledReason || t("catalogImportHint")}
        onClick={() => {
          if (!target) {
            pickFile("connection");
            return;
          }
          const bounds = trigger.current!.getBoundingClientRect();
          setMenuPosition({ x: bounds.right, y: bounds.bottom + 4 });
        }}
      >
        <Upload size={14} aria-hidden="true" />
        {t("catalogImport")}
      </button>
      {menuPosition && target && (
        <ActionMenu
          label={t("catalogImport")}
          position={menuPosition}
          align="end"
          onClose={() => {
            setMenuPosition(null);
            trigger.current?.focus();
          }}
          items={[
            {
              id: "import-resource",
              icon: Upload,
              label: t(
                target.kind === "table"
                  ? "catalogImportForTable"
                  : "catalogImportForFile",
              ),
              hint: target.schema
                ? `${target.schema}.${target.name}`
                : target.name,
              run: () => pickFile("resource"),
            },
            {
              id: "import-connection",
              icon: Upload,
              label: t("catalogImportForConnection"),
              hint: connection.name,
              run: () => pickFile("connection"),
            },
          ]}
        />
      )}
      <input
        ref={input}
        type="file"
        hidden
        aria-label={t("catalogImportHint")}
        accept={`.csv,.xlsx,text/csv,${XLSX_TYPE}`}
        onChange={async (event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (!file) return;
          const activeScope = scopeRef.current;
          if (!/\.(csv|xlsx)$/i.test(file.name)) {
            setOpened({
              name: file.name,
              scope: activeScope,
              error: t("importUnsupportedFile"),
            });
            return;
          }
          const activeTarget = activeScope === "resource" ? target : undefined;
          try {
            const [current, parsed] = await Promise.all([
              api<CatalogExportResponse>(
                exportEndpoint(connection.id, activeTarget),
              ),
              readCatalogFile(file, connection.family, t, activeTarget),
            ]);
            setOpened({
              name: file.name,
              scope: activeScope,
              current,
              file: parsed,
            });
          } catch (error) {
            setOpened({
              name: file.name,
              scope: activeScope,
              error: fill(t("importFileFailed"), {
                file: file.name,
                error: (error as Error).message,
              }),
            });
          }
        }}
      />
      {opened && (
        <CatalogImportDialog
          name={opened.name}
          current={opened.current}
          file={opened.file}
          error={opened.error}
          onClose={() => setOpened(null)}
          onImported={onImported}
        />
      )}
    </>
  );
}

function CatalogIssueList({ issues }: { issues: CatalogImportIssue[] }) {
  const t = useT();
  return (
    <ul className="import-issues">
      {issues.slice(0, SHOWN_ISSUES).map((issue, index) => (
        <li key={index}>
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

function CatalogImportDialog({
  name,
  current,
  file,
  error,
  onClose,
  onImported,
}: {
  name: string;
  current?: CatalogExportResponse;
  file?: ParsedCatalogFile;
  error?: string;
  onClose: () => void;
  onImported: () => Promise<void> | void;
}) {
  const t = useT();
  const plan = useMemo(
    () => (current && file ? planCatalogImport(current, file, t) : null),
    [current, file, t],
  );
  const errors = error ? [{ message: error }] : (plan?.errors ?? []);
  const actionable =
    plan?.changes.filter((item) => item.status !== "unchanged") ?? [];
  const added = actionable.filter((item) => item.status === "added").length;
  const changed = actionable.filter((item) => item.status === "changed").length;
  const cleared = actionable.filter((item) => item.status === "cleared").length;
  const unchanged =
    plan?.changes.filter((item) => item.status === "unchanged").length ?? 0;
  const empty = actionable.length === 0;

  return (
    <ModalForm
      title={t("catalogImportTitle")}
      wide
      className="variable-import"
      submitLabel={t("catalogImportApply")}
      disabled={errors.length > 0 || empty}
      onSubmit={async () => {
        if (!plan) return;
        const result = await api<{ changed_count: number }>(
          "/data-catalog/import",
          send(plan.payload, "POST"),
        );
        notifySharedDescriptionsChanged();
        toast.success(
          countLabel(
            t,
            result.changed_count,
            "catalogImportedOne",
            "catalogImportedMany",
          ),
        );
        await onImported();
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
          <CatalogIssueList issues={errors} />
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
            {cleared > 0 && (
              <li className="removed">
                {countLabel(
                  t,
                  cleared,
                  "catalogImportClearedOne",
                  "catalogImportClearedMany",
                )}
              </li>
            )}
            <li>
              {countLabel(
                t,
                unchanged,
                "importUnchangedOne",
                "importUnchangedMany",
              )}
            </li>
          </ul>
          <p className="muted small">{t("catalogImportAbsentKept")}</p>
          {empty && <p className="muted">{t("importNothing")}</p>}
          {actionable.length > 0 && (
            <ul className="import-changes">
              {actionable.slice(0, SHOWN_CHANGES).map((item, idx) => {
                const targetLabel = item.schema
                  ? `${item.schema}.${item.resource}.${item.column}`
                  : `${item.resource}.${item.column}`;
                return (
                  <li key={`${targetLabel}:${idx}`}>
                    <span
                      className={`badge ${
                        item.status === "cleared" ? "removed" : item.status
                      }`}
                    >
                      {t(
                        item.status === "added"
                          ? "importAdded"
                          : item.status === "cleared"
                            ? "catalogImportCleared"
                            : "importChanged",
                      )}
                    </span>
                    <code>{targetLabel}</code>
                    <small>
                      {item.status === "added"
                        ? item.after
                        : `${item.before || "—"} → ${item.after || "—"}`}
                    </small>
                  </li>
                );
              })}
              {actionable.length > SHOWN_CHANGES && (
                <li className="muted small">
                  {fill(t("catalogImportMoreChanges"), {
                    count: actionable.length - SHOWN_CHANGES,
                  })}
                </li>
              )}
            </ul>
          )}
          {!!plan?.warnings.length && (
            <div className="notice warning">
              <CatalogIssueList issues={plan.warnings} />
            </div>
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
