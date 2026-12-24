import {
  ChevronRight,
  Columns3,
  Database,
  Folder,
  History,
  MessageSquareText,
  Pencil,
  RefreshCw,
  Search,
  User,
  Workflow,
  X,
} from "lucide-react";
import { memo, useCallback, useMemo, useState } from "react";
import { Link } from "react-router";
import { api, send } from "./api";
import { CatalogExportButton, CatalogImportButton } from "./CatalogFileActions";
import { notifySharedDescriptionsChanged } from "./columnDocumentation";
import type {
  CatalogColumnDetail,
  CatalogResourceDetail,
} from "./dataCatalogTypes";
import { countLabel, useLanguage, useT } from "./i18n";
import { worktreeUrl } from "./navigation";
import { toast } from "./toasts";
import { useAsyncAction } from "./useAsyncAction";
import { fill } from "./variables";

const COLUMN_FILTER_THRESHOLD = 25;

/** Memoized row so editing one column in a 300-column table never re-renders the others. */
const CatalogColumnRow = memo(function CatalogColumnRow({
  column,
  connectionKind,
  canEdit,
  editing,
  highlighted,
  onStartEdit,
  onCancelEdit,
  onSave,
}: {
  column: CatalogColumnDetail;
  connectionKind: "database" | "storage";
  canEdit: boolean;
  editing: boolean;
  highlighted: boolean;
  onStartEdit: (name: string) => void;
  onCancelEdit: (name: string) => void;
  onSave: (name: string, text: string) => Promise<void>;
}) {
  const t = useT();
  const [draft, setDraft] = useState(column.description);
  const saveAction = useAsyncAction();
  const SharedIcon = connectionKind === "storage" ? Folder : Database;

  function beginEdit() {
    setDraft(column.description);
    saveAction.setError("");
    onStartEdit(column.name);
  }

  async function commit() {
    const ok = await saveAction.run(() => onSave(column.name, draft));
    if (ok) onCancelEdit(column.name);
  }

  return (
    <tr className={highlighted ? "catalog-col-matched" : undefined}>
      <td className="catalog-col-ordinal">{column.ordinal}</td>
      <td className="catalog-col-name">
        <strong>{column.name}</strong>
      </td>
      <td className="catalog-col-type">
        <code>{column.type || "—"}</code>
      </td>
      <td className="catalog-col-desc">
        {editing ? (
          <div className="catalog-inline-editor">
            <textarea
              rows={2}
              autoFocus
              aria-label={fill(t("catalogEditColumnDescription"), {
                column: column.name,
              })}
              value={draft}
              disabled={saveAction.pending}
              placeholder={t("addDescription")}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  event.preventDefault();
                  onCancelEdit(column.name);
                } else if (
                  event.key === "Enter" &&
                  (event.metaKey || event.ctrlKey)
                ) {
                  event.preventDefault();
                  void commit();
                }
              }}
            />
            {saveAction.error && (
              <p className="inline-error" role="alert">
                {saveAction.error}
              </p>
            )}
            <div className="catalog-inline-actions">
              <button
                type="button"
                className="button primary small"
                disabled={saveAction.pending}
                onClick={() => void commit()}
              >
                {t("save")}
              </button>
              <button
                type="button"
                className="button secondary small"
                disabled={saveAction.pending}
                onClick={() => onCancelEdit(column.name)}
              >
                {t("cancel")}
              </button>
            </div>
          </div>
        ) : column.description ? (
          <span className="catalog-desc-text">{column.description}</span>
        ) : canEdit ? (
          <button
            type="button"
            className="catalog-placeholder-btn"
            onClick={beginEdit}
          >
            {t("addDescription")}
          </button>
        ) : (
          <span className="muted">{t("catalogNoDescription")}</span>
        )}
      </td>
      <td className="catalog-col-origin">
        {column.origin === "database" ? (
          <span className="catalog-origin-label">
            <MessageSquareText size={13} aria-hidden="true" />
            <span>{t("originDatabaseComment")}</span>
          </span>
        ) : column.origin === "shared" ? (
          <span className="catalog-origin-label">
            <SharedIcon size={13} aria-hidden="true" />
            <span>{t("catalogOriginShared")}</span>
          </span>
        ) : null}
      </td>
      <td className="catalog-col-action">
        {canEdit && !editing && (
          <button
            type="button"
            className="icon"
            title={t("editDescription")}
            aria-label={`${t("editDescription")} · ${column.name}`}
            onClick={beginEdit}
          >
            <Pencil size={13} aria-hidden="true" />
          </button>
        )}
      </td>
    </tr>
  );
});

export default function CatalogDetail({
  detail,
  matchedColumns,
  onChanged,
  onInspectFile,
  inspectingFile,
  onOpenHistory,
  onOpenOverrides,
}: {
  detail: CatalogResourceDetail;
  matchedColumns?: string[];
  onChanged: () => Promise<void> | void;
  onInspectFile?: () => Promise<void> | void;
  inspectingFile?: boolean;
  onOpenHistory: () => void;
  onOpenOverrides: () => void;
}) {
  const t = useT();
  const language = useLanguage();
  const [editingResource, setEditingResource] = useState(false);
  const [resourceDraft, setResourceDraft] = useState("");
  const [editingColumn, setEditingColumn] = useState<string | null>(null);
  const [columnFilter, setColumnFilter] = useState("");
  const resourceSave = useAsyncAction();

  const dateFormat = useMemo(
    () => new Intl.DateTimeFormat(language, { dateStyle: "medium" }),
    [language],
  );

  const resourceTarget = useMemo(
    () => ({
      kind: detail.resource.kind,
      schema: detail.resource.schema,
      name: detail.resource.name,
    }),
    [detail.resource.kind, detail.resource.schema, detail.resource.name],
  );

  const canEdit = detail.connection.can_edit;
  const ConnectionIcon =
    detail.connection.family === "storage" ? Folder : Database;
  const kindBadge =
    detail.resource.kind === "file"
      ? t("catalogKindFile")
      : detail.resource.is_view
        ? t("catalogKindView")
        : t("catalogKindTable");

  const highlightedSet = useMemo(
    () => new Set((matchedColumns || []).map((name) => name.toLowerCase())),
    [matchedColumns],
  );

  const visibleColumns = useMemo(() => {
    const q = columnFilter.trim().toLowerCase();
    if (!q) return detail.columns;
    return detail.columns.filter(
      (col) =>
        // Its row holds the description being written.
        col.name === editingColumn ||
        col.name.toLowerCase().includes(q) ||
        col.type.toLowerCase().includes(q) ||
        col.description.toLowerCase().includes(q),
    );
  }, [detail.columns, columnFilter, editingColumn]);

  async function saveResourceDescription() {
    const ok = await resourceSave.run(async () => {
      await api(
        "/data-catalog/descriptions",
        send(
          {
            connection: detail.connection.id,
            kind: detail.resource.kind,
            schema: detail.resource.schema,
            name: detail.resource.name,
            entries: [
              { target: "resource", column: "", description: resourceDraft },
            ],
          },
          "PUT",
        ),
      );
      notifySharedDescriptionsChanged();
      await onChanged();
    });
    if (ok) setEditingResource(false);
  }

  const handleSaveColumn = useCallback(
    async (columnName: string, text: string) => {
      await api(
        "/data-catalog/descriptions",
        send(
          {
            connection: detail.connection.id,
            kind: detail.resource.kind,
            schema: detail.resource.schema,
            name: detail.resource.name,
            entries: [
              { target: "column", column: columnName, description: text },
            ],
          },
          "PUT",
        ),
      );
      notifySharedDescriptionsChanged();
      await onChanged();
    },
    [
      detail.connection.id,
      detail.resource.kind,
      detail.resource.schema,
      detail.resource.name,
      onChanged,
    ],
  );

  const handleStartEditColumn = useCallback((name: string) => {
    setEditingColumn(name);
  }, []);

  const handleCancelEditColumn = useCallback((name: string) => {
    setEditingColumn((current) => (current === name ? null : current));
  }, []);

  const envId = detail.environment?.id;
  const visibleOverrides = detail.overrides.items;
  const hiddenOverrideCount = detail.overrides.hidden_project_count;
  const hasOverrides = visibleOverrides.length > 0 || hiddenOverrideCount > 0;

  return (
    <section
      className="catalog-detail"
      aria-labelledby="catalog-resource-title"
    >
      <div className="catalog-detail-header">
        <div className="catalog-breadcrumb">
          <ConnectionIcon size={13} aria-hidden="true" />
          <span>{detail.connection.name}</span>
          {detail.resource.schema && (
            <>
              <ChevronRight size={13} className="sep" aria-hidden="true" />
              <span>{detail.resource.schema}</span>
            </>
          )}
          <ChevronRight size={13} className="sep" aria-hidden="true" />
          <strong>{detail.resource.name}</strong>
        </div>

        <div className="catalog-title-row">
          <div className="catalog-title-main">
            <h2 id="catalog-resource-title">{detail.resource.name}</h2>
            <span className="catalog-kind-pill">{kindBadge}</span>
          </div>
          <div className="catalog-detail-actions">
            {detail.resource.kind === "file" && onInspectFile && (
              <button
                type="button"
                className="button secondary small"
                disabled={inspectingFile || !detail.environment}
                onClick={() => void onInspectFile()}
              >
                <RefreshCw
                  size={13}
                  className={inspectingFile ? "spin" : undefined}
                  aria-hidden="true"
                />
                {t("catalogInspectFile")}
              </button>
            )}
            <CatalogImportButton
              connection={detail.connection}
              target={resourceTarget}
              onImported={onChanged}
            />
            <CatalogExportButton
              connection={detail.connection}
              target={resourceTarget}
            />
          </div>
        </div>

        <div className="catalog-resource-description">
          {editingResource ? (
            <div className="catalog-inline-editor">
              <textarea
                rows={2}
                autoFocus
                aria-label={t("editDescription")}
                value={resourceDraft}
                disabled={resourceSave.pending}
                placeholder={t("addDescription")}
                onChange={(event) => setResourceDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Escape") {
                    event.preventDefault();
                    setEditingResource(false);
                  } else if (
                    event.key === "Enter" &&
                    (event.metaKey || event.ctrlKey)
                  ) {
                    event.preventDefault();
                    void saveResourceDescription();
                  }
                }}
              />
              {resourceSave.error && (
                <p className="inline-error" role="alert">
                  {resourceSave.error}
                </p>
              )}
              <div className="catalog-inline-actions">
                <button
                  type="button"
                  className="button primary small"
                  disabled={resourceSave.pending}
                  onClick={() => void saveResourceDescription()}
                >
                  {t("save")}
                </button>
                <button
                  type="button"
                  className="button secondary small"
                  disabled={resourceSave.pending}
                  onClick={() => setEditingResource(false)}
                >
                  {t("cancel")}
                </button>
              </div>
            </div>
          ) : (
            <div className="catalog-resource-desc-display">
              {detail.description.text ? (
                <p>{detail.description.text}</p>
              ) : canEdit ? (
                <button
                  type="button"
                  className="catalog-placeholder-btn"
                  onClick={() => {
                    setResourceDraft(detail.description.text);
                    resourceSave.setError("");
                    setEditingResource(true);
                  }}
                >
                  {t("addDescription")}
                </button>
              ) : (
                <p className="muted">{t("catalogNoDescription")}</p>
              )}
              {canEdit && (
                <button
                  type="button"
                  className="icon"
                  title={t("editDescription")}
                  aria-label={`${t("editDescription")} · ${detail.resource.name}`}
                  onClick={() => {
                    setResourceDraft(detail.description.text);
                    resourceSave.setError("");
                    setEditingResource(true);
                  }}
                >
                  <Pencil size={13} aria-hidden="true" />
                </button>
              )}
              {detail.description.origin === "database" ? (
                <span className="catalog-origin-label inline">
                  <MessageSquareText size={12} aria-hidden="true" />
                  <span>{t("originDatabaseComment")}</span>
                </span>
              ) : detail.description.origin === "shared" ? (
                <span className="catalog-origin-label inline">
                  <ConnectionIcon size={12} aria-hidden="true" />
                  <span>{t("catalogOriginShared")}</span>
                </span>
              ) : null}
            </div>
          )}
        </div>

        <div className="catalog-meta-row">
          <span className="catalog-meta-item">
            <Columns3 size={13} aria-hidden="true" />
            {fill(t("catalogColumnsDescribed"), {
              total: detail.column_count,
              described: detail.described_count,
            })}
          </span>
          {detail.last_edited && (
            <span className="catalog-meta-item">
              <User size={13} aria-hidden="true" />
              {fill(t("catalogLastEditedBy"), {
                author: detail.last_edited.author_name,
                date: dateFormat.format(
                  new Date(detail.last_edited.updated_at),
                ),
              })}
            </span>
          )}
          <button
            type="button"
            className="text-button catalog-history-btn"
            onClick={onOpenHistory}
          >
            <History size={13} aria-hidden="true" />
            {t("catalogHistory")}
          </button>
        </div>
      </div>

      <div className="catalog-read-by" aria-label={t("catalogReadBy")}>
        <span className="catalog-strip-label">{t("catalogReadBy")}</span>
        <div className="catalog-reader-list">
          {detail.read_by.readers.map((reader) => (
            <Link
              key={`${reader.project_id}:${reader.node_id}`}
              to={worktreeUrl(reader.worktree_id, "flow", envId, {
                node: reader.node_id,
              })}
              className="catalog-reader-chip"
            >
              <Workflow size={12} aria-hidden="true" />
              <strong>{reader.project_name}</strong>
              <span className="sep" aria-hidden="true">
                ›
              </span>
              <span>{reader.node_label}</span>
            </Link>
          ))}
          {detail.read_by.hidden_project_count > 0 && (
            <span className="catalog-reader-hidden">
              {countLabel(
                t,
                detail.read_by.hidden_project_count,
                "catalogOtherProjectOne",
                "catalogOtherProjects",
              )}
            </span>
          )}
          {detail.read_by.readers.length === 0 &&
            detail.read_by.hidden_project_count === 0 && (
              <span className="muted small">{t("catalogNoReaders")}</span>
            )}
        </div>
      </div>

      {detail.columns.length > COLUMN_FILTER_THRESHOLD && (
        <div className="catalog-column-filter-bar">
          <label className="catalog-column-filter">
            <Search size={13} aria-hidden="true" />
            <input
              type="search"
              value={columnFilter}
              placeholder={t("filterColumnNames")}
              aria-label={t("filterColumnNames")}
              onChange={(event) => setColumnFilter(event.target.value)}
            />
            {columnFilter && (
              <button
                type="button"
                className="icon"
                aria-label={t("clearSearch")}
                onClick={() => setColumnFilter("")}
              >
                <X size={12} aria-hidden="true" />
              </button>
            )}
          </label>
          <span className="muted small">
            {visibleColumns.length}/{detail.columns.length}
          </span>
        </div>
      )}

      {detail.columns.length === 0 ? (
        <div className="catalog-columns-empty">
          <p className="muted">
            {t(
              detail.resource.kind === "file"
                ? "catalogFileNoColumns"
                : "catalogTableNoColumns",
            )}
          </p>
          {detail.resource.kind === "file" &&
            onInspectFile &&
            detail.environment && (
              <button
                type="button"
                className="button secondary small"
                disabled={inspectingFile}
                onClick={() =>
                  void Promise.resolve(onInspectFile()).catch((error) =>
                    toast.error(error),
                  )
                }
              >
                <RefreshCw
                  size={13}
                  className={inspectingFile ? "spin" : undefined}
                  aria-hidden="true"
                />
                {t("catalogInspectFile")}
              </button>
            )}
        </div>
      ) : (
        <div className="catalog-columns-scroll">
          <table className="catalog-columns-table">
            <thead>
              <tr>
                <th scope="col" className="catalog-col-ordinal">
                  #
                </th>
                <th scope="col">{t("column")}</th>
                <th scope="col">{t("columnType")}</th>
                <th scope="col">{t("description")}</th>
                <th scope="col">{t("catalogFrom")}</th>
                <th scope="col" className="catalog-col-action">
                  <span className="sr-only">{t("actions")}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {visibleColumns.map((column) => (
                <CatalogColumnRow
                  key={`${detail.connection.id}:${detail.resource.kind}:${detail.resource.schema}:${detail.resource.name}:${column.name}`}
                  column={column}
                  connectionKind={detail.connection.family}
                  canEdit={canEdit}
                  editing={editingColumn === column.name}
                  highlighted={highlightedSet.has(column.name.toLowerCase())}
                  onStartEdit={handleStartEditColumn}
                  onCancelEdit={handleCancelEditColumn}
                  onSave={handleSaveColumn}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}

      {hasOverrides && (
        <div className="catalog-overrides-footer">
          <Workflow size={13} aria-hidden="true" />
          <span>
            {visibleOverrides.length === 1 && hiddenOverrideCount === 0 ? (
              visibleOverrides[0].target === "column" ? (
                <>
                  {fill(t("catalogOverrideSingleColumnBefore"), {
                    project: visibleOverrides[0].project_name,
                  })}{" "}
                  <strong>{visibleOverrides[0].column}</strong>{" "}
                  {t("catalogOverrideSingleColumnAfter")}
                </>
              ) : (
                fill(t("catalogOverrideSingleResource"), {
                  project: visibleOverrides[0].project_name,
                })
              )
            ) : visibleOverrides.length > 0 ? (
              countLabel(
                t,
                visibleOverrides.length,
                "catalogOverridesSummaryOne",
                "catalogOverridesSummaryMany",
              )
            ) : (
              countLabel(
                t,
                hiddenOverrideCount,
                "catalogHiddenOverridesOne",
                "catalogHiddenOverridesMany",
              )
            )}
          </span>
          {visibleOverrides.length > 0 && (
            <button
              type="button"
              className="text-button catalog-compare-btn"
              onClick={onOpenOverrides}
            >
              {t("catalogCompare")}
            </button>
          )}
        </div>
      )}
    </section>
  );
}
