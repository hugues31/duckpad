import {
  AlertTriangle,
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
import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Link } from "react-router";
import { api, send } from "./api";
import {
  catalogResourceKey,
  clearCatalogDraft,
  columnDraftKey,
  descriptionChangedConflict,
  resolveDraftConflict,
  RESOURCE_DRAFT_KEY,
  setCatalogDraft,
  type CatalogDraft,
  type CatalogDraftConflict,
  type CatalogResourceDrafts,
  type ResolvedDraftConflict,
} from "./catalogDrafts";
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

function DraftConflictNotice({
  conflict,
}: {
  conflict: ResolvedDraftConflict;
}) {
  const t = useT();
  return (
    <div className="catalog-draft-conflict" role="alert">
      <div className="catalog-draft-conflict-head">
        <AlertTriangle size={14} aria-hidden="true" />
        <span>
          {conflict.author
            ? fill(t("catalogDraftConflictBy"), { author: conflict.author })
            : t("catalogDraftConflictGeneric")}
        </span>
      </div>
      <div className="catalog-draft-conflict-current">
        <span className="muted small">{t("catalogDraftCurrentLabel")}</span>
        <p className={conflict.currentText ? undefined : "muted"}>
          {conflict.currentText || t("catalogEmptyText")}
        </p>
      </div>
    </div>
  );
}

/** Memoized row so editing one column in a 300-column table never re-renders the others. */
const CatalogColumnRow = memo(function CatalogColumnRow({
  column,
  connectionKind,
  canEdit,
  editing,
  autoFocus,
  draft,
  highlighted,
  onStartEdit,
  onDraftChange,
  onCancelEdit,
  onCloseEdit,
  onSave,
  onConflictRefresh,
}: {
  column: CatalogColumnDetail;
  connectionKind: "database" | "storage";
  canEdit: boolean;
  editing: boolean;
  autoFocus: boolean;
  draft?: CatalogDraft;
  highlighted: boolean;
  onStartEdit: (name: string) => void;
  onDraftChange: (
    name: string,
    text: string,
    currentText: string,
    currentShared: string,
    keepUnchanged?: boolean,
  ) => void;
  onCancelEdit: (name: string) => void;
  onCloseEdit: (name: string) => void;
  onSave: (name: string, text: string, expected: string) => Promise<void>;
  onConflictRefresh: () => Promise<void> | void;
}) {
  const t = useT();
  const [serverConflict, setServerConflict] =
    useState<CatalogDraftConflict | null>(null);
  const saveAction = useAsyncAction();
  const editingRef = useRef(editing);
  const mountedRef = useRef(true);
  useLayoutEffect(() => {
    editingRef.current = editing;
  });
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const SharedIcon = connectionKind === "storage" ? Folder : Database;
  const value = draft ? draft.text : column.description;
  const conflict = resolveDraftConflict(
    draft,
    column.description,
    column.shared_description,
    column.updated_by_name,
    column.database_comment,
    serverConflict,
  );

  function beginEdit() {
    saveAction.setError("");
    onStartEdit(column.name);
  }

  function discard() {
    setServerConflict(null);
    saveAction.setError("");
    onCancelEdit(column.name);
  }

  async function commit() {
    const expected = conflict
      ? conflict.currentShared
      : draft
        ? draft.baseShared
        : column.shared_description;
    let conflicted = false;
    const ok = await saveAction.run(async () => {
      try {
        await onSave(column.name, value, expected);
      } catch (error) {
        const changed = descriptionChangedConflict(error);
        if (changed) {
          conflicted = true;
          if (!draft) {
            onDraftChange(
              column.name,
              value,
              column.description,
              column.shared_description,
              true,
            );
          }
          setServerConflict(changed);
          void onConflictRefresh();
          return;
        }
        if (!editingRef.current || !mountedRef.current) {
          toast.error(error);
        }
        throw error;
      }
    });
    if (ok && !conflicted) {
      setServerConflict(null);
      onCloseEdit(column.name);
    }
  }

  const rowClass = [
    highlighted ? "catalog-col-matched" : "",
    draft && canEdit ? "catalog-col-draft" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <tr className={rowClass || undefined}>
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
              autoFocus={autoFocus}
              aria-label={fill(t("catalogEditColumnDescription"), {
                column: column.name,
              })}
              value={value}
              disabled={saveAction.pending}
              placeholder={t("addDescription")}
              onChange={(event) =>
                onDraftChange(
                  column.name,
                  event.target.value,
                  column.description,
                  column.shared_description,
                )
              }
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  event.preventDefault();
                  discard();
                } else if (
                  !conflict &&
                  event.key === "Enter" &&
                  (event.metaKey || event.ctrlKey)
                ) {
                  event.preventDefault();
                  void commit();
                }
              }}
            />
            {conflict && <DraftConflictNotice conflict={conflict} />}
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
                {t(conflict ? "catalogDraftOverwrite" : "save")}
              </button>
              <button
                type="button"
                className="button secondary small"
                disabled={saveAction.pending}
                onClick={discard}
              >
                {t(conflict ? "catalogDraftKeepCurrent" : "cancel")}
              </button>
              {draft && !conflict && (
                <span className="catalog-draft-badge">
                  {t("catalogDraftBadge")}
                </span>
              )}
            </div>
          </div>
        ) : draft && canEdit ? (
          <div className="catalog-draft-preview">
            <button
              type="button"
              className="catalog-draft-resume"
              onClick={beginEdit}
            >
              {draft.text ? (
                <span className="catalog-desc-text">{draft.text}</span>
              ) : (
                <span className="catalog-draft-cleared">
                  {t("catalogDraftCleared")}
                </span>
              )}
            </button>
            <span
              className={`catalog-draft-badge ${conflict ? "conflict" : ""}`}
            >
              {conflict && <AlertTriangle size={11} aria-hidden="true" />}
              {t(conflict ? "catalogDraftConflictBadge" : "catalogDraftBadge")}
            </span>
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
  drafts,
  initialEditingColumn,
  onDraftChange,
  onDraftClear,
  onEditingColumnChange,
  onChanged,
  onInspectFile,
  inspectingFile,
  onOpenHistory,
  onOpenOverrides,
}: {
  detail: CatalogResourceDetail;
  matchedColumns?: string[];
  drafts?: CatalogResourceDrafts;
  initialEditingColumn?: string | null;
  onDraftChange?: (
    resourceKey: string,
    fieldKey: string,
    text: string,
    currentText: string,
    currentShared: string,
    keepUnchanged?: boolean,
  ) => void;
  onDraftClear?: (resourceKey: string, fieldKey: string) => void;
  onEditingColumnChange?: (resourceKey: string, column: string | null) => void;
  onChanged: () => Promise<void> | void;
  onInspectFile?: () => Promise<void> | void;
  inspectingFile?: boolean;
  onOpenHistory: () => void;
  onOpenOverrides: () => void;
}) {
  const t = useT();
  const language = useLanguage();
  const resourceKey = catalogResourceKey(detail.connection.id, detail.resource);
  const [localDrafts, setLocalDrafts] = useState<CatalogResourceDrafts>({});
  const effectiveDrafts = drafts ?? localDrafts;

  const [editingResource, setEditingResource] = useState(
    () => detail.connection.can_edit && Boolean(drafts?.[RESOURCE_DRAFT_KEY]),
  );
  const [focusResource, setFocusResource] = useState(false);
  const [resourceServerConflict, setResourceServerConflict] =
    useState<CatalogDraftConflict | null>(null);
  const [editingColumn, setEditingColumn] = useState<string | null>(() => {
    if (!detail.connection.can_edit || !initialEditingColumn) return null;
    const hasDraft = Boolean(drafts?.[columnDraftKey(initialEditingColumn)]);
    const exists = detail.columns.some(
      (col) => col.name === initialEditingColumn,
    );
    return hasDraft && exists ? initialEditingColumn : null;
  });
  const [focusColumn, setFocusColumn] = useState(false);
  const [columnFilter, setColumnFilter] = useState("");
  const resourceSave = useAsyncAction();
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const updateDraft = useCallback(
    (
      fieldKey: string,
      text: string,
      currentText: string,
      currentShared: string,
      keepUnchanged?: boolean,
    ) => {
      if (onDraftChange) {
        onDraftChange(
          resourceKey,
          fieldKey,
          text,
          currentText,
          currentShared,
          keepUnchanged,
        );
        return;
      }
      setLocalDrafts((prev) => {
        const next = setCatalogDraft(
          { [resourceKey]: prev },
          resourceKey,
          fieldKey,
          text,
          currentText,
          currentShared,
          keepUnchanged,
        );
        return next[resourceKey] ?? {};
      });
    },
    [onDraftChange, resourceKey],
  );

  const clearDraft = useCallback(
    (fieldKey: string) => {
      if (onDraftClear) {
        onDraftClear(resourceKey, fieldKey);
        return;
      }
      setLocalDrafts((prev) => {
        const next = clearCatalogDraft(
          { [resourceKey]: prev },
          resourceKey,
          fieldKey,
        );
        return next[resourceKey] ?? {};
      });
    },
    [onDraftClear, resourceKey],
  );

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

  const resourceDraft = effectiveDrafts[RESOURCE_DRAFT_KEY];
  const resourceValue = resourceDraft
    ? resourceDraft.text
    : detail.description.text;
  const resourceConflict = resolveDraftConflict(
    resourceDraft,
    detail.description.text,
    detail.description.shared_description,
    detail.description.updated_by_name,
    detail.description.database_comment,
    resourceServerConflict,
  );
  const unsavedCount = canEdit ? Object.keys(effectiveDrafts).length : 0;

  const highlightedSet = useMemo(
    () => new Set((matchedColumns || []).map((name) => name.toLowerCase())),
    [matchedColumns],
  );

  const visibleColumns = useMemo(() => {
    const q = columnFilter.trim().toLowerCase();
    if (!q) return detail.columns;
    return detail.columns.filter((col) => {
      const colDraft = effectiveDrafts[columnDraftKey(col.name)];
      return (
        // Its row holds the description being written.
        col.name === editingColumn ||
        col.name.toLowerCase().includes(q) ||
        col.type.toLowerCase().includes(q) ||
        col.description.toLowerCase().includes(q) ||
        (colDraft ? colDraft.text.toLowerCase().includes(q) : false)
      );
    });
  }, [detail.columns, columnFilter, editingColumn, effectiveDrafts]);

  function beginResourceEdit() {
    resourceSave.setError("");
    setFocusResource(true);
    setEditingResource(true);
  }

  function discardResourceDraft() {
    setResourceServerConflict(null);
    resourceSave.setError("");
    clearDraft(RESOURCE_DRAFT_KEY);
    setEditingResource(false);
  }

  async function saveResourceDescription() {
    const expected = resourceConflict
      ? resourceConflict.currentShared
      : resourceDraft
        ? resourceDraft.baseShared
        : detail.description.shared_description;
    let conflicted = false;
    const ok = await resourceSave.run(async () => {
      try {
        await api(
          "/data-catalog/descriptions",
          send(
            {
              connection: detail.connection.id,
              kind: detail.resource.kind,
              schema: detail.resource.schema,
              name: detail.resource.name,
              entries: [
                {
                  target: "resource",
                  column: "",
                  description: resourceValue,
                  expected,
                },
              ],
            },
            "PUT",
          ),
        );
      } catch (error) {
        const changed = descriptionChangedConflict(error);
        if (changed) {
          conflicted = true;
          if (!resourceDraft) {
            updateDraft(
              RESOURCE_DRAFT_KEY,
              resourceValue,
              detail.description.text,
              detail.description.shared_description,
              true,
            );
          }
          setResourceServerConflict(changed);
          void onChanged();
          return;
        }
        if (!mountedRef.current) {
          toast.error(error);
        }
        throw error;
      }
      notifySharedDescriptionsChanged();
      try {
        await onChanged();
      } finally {
        clearDraft(RESOURCE_DRAFT_KEY);
      }
    });
    if (ok && !conflicted) {
      setResourceServerConflict(null);
      setEditingResource(false);
    }
  }

  const handleSaveColumn = useCallback(
    async (columnName: string, text: string, expected: string) => {
      await api(
        "/data-catalog/descriptions",
        send(
          {
            connection: detail.connection.id,
            kind: detail.resource.kind,
            schema: detail.resource.schema,
            name: detail.resource.name,
            entries: [
              {
                target: "column",
                column: columnName,
                description: text,
                expected,
              },
            ],
          },
          "PUT",
        ),
      );
      notifySharedDescriptionsChanged();
      try {
        await onChanged();
      } finally {
        clearDraft(columnDraftKey(columnName));
      }
    },
    [
      clearDraft,
      detail.connection.id,
      detail.resource.kind,
      detail.resource.schema,
      detail.resource.name,
      onChanged,
    ],
  );

  const handleColumnDraftChange = useCallback(
    (
      name: string,
      text: string,
      currentText: string,
      currentShared: string,
      keepUnchanged?: boolean,
    ) => {
      updateDraft(
        columnDraftKey(name),
        text,
        currentText,
        currentShared,
        keepUnchanged,
      );
    },
    [updateDraft],
  );

  const handleStartEditColumn = useCallback(
    (name: string) => {
      setFocusColumn(true);
      setEditingColumn(name);
      onEditingColumnChange?.(resourceKey, name);
    },
    [onEditingColumnChange, resourceKey],
  );

  const handleCancelEditColumn = useCallback(
    (name: string) => {
      clearDraft(columnDraftKey(name));
      setEditingColumn((current) => (current === name ? null : current));
      onEditingColumnChange?.(resourceKey, null);
    },
    [clearDraft, onEditingColumnChange, resourceKey],
  );

  const handleCloseEditColumn = useCallback((name: string) => {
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
            {unsavedCount > 0 && (
              <span className="catalog-draft-badge">
                {countLabel(
                  t,
                  unsavedCount,
                  "catalogUnsavedDescriptionOne",
                  "catalogUnsavedDescriptionsMany",
                )}
              </span>
            )}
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
          {editingResource && canEdit ? (
            <div className="catalog-inline-editor">
              <textarea
                rows={2}
                autoFocus={focusResource}
                aria-label={t("editDescription")}
                value={resourceValue}
                disabled={resourceSave.pending}
                placeholder={t("addDescription")}
                onChange={(event) =>
                  updateDraft(
                    RESOURCE_DRAFT_KEY,
                    event.target.value,
                    detail.description.text,
                    detail.description.shared_description,
                  )
                }
                onKeyDown={(event) => {
                  if (event.key === "Escape") {
                    event.preventDefault();
                    discardResourceDraft();
                  } else if (
                    !resourceConflict &&
                    event.key === "Enter" &&
                    (event.metaKey || event.ctrlKey)
                  ) {
                    event.preventDefault();
                    void saveResourceDescription();
                  }
                }}
              />
              {resourceConflict && (
                <DraftConflictNotice conflict={resourceConflict} />
              )}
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
                  {t(resourceConflict ? "catalogDraftOverwrite" : "save")}
                </button>
                <button
                  type="button"
                  className="button secondary small"
                  disabled={resourceSave.pending}
                  onClick={discardResourceDraft}
                >
                  {t(resourceConflict ? "catalogDraftKeepCurrent" : "cancel")}
                </button>
                {resourceDraft && !resourceConflict && (
                  <span className="catalog-draft-badge">
                    {t("catalogDraftBadge")}
                  </span>
                )}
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
                  onClick={beginResourceEdit}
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
                  onClick={beginResourceEdit}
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
                  key={`${resourceKey}:${column.name}`}
                  column={column}
                  connectionKind={detail.connection.family}
                  canEdit={canEdit}
                  editing={editingColumn === column.name}
                  autoFocus={focusColumn}
                  draft={effectiveDrafts[columnDraftKey(column.name)]}
                  highlighted={highlightedSet.has(column.name.toLowerCase())}
                  onStartEdit={handleStartEditColumn}
                  onDraftChange={handleColumnDraftChange}
                  onCancelEdit={handleCancelEditColumn}
                  onCloseEdit={handleCloseEditColumn}
                  onSave={handleSaveColumn}
                  onConflictRefresh={onChanged}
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
