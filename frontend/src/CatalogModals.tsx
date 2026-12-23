import {
  ChevronRight,
  FileText,
  Folder,
  History,
  Loader2,
  RotateCcw,
  Search,
  Workflow,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { api, send, withQuery } from "./api";
import { notifySharedDescriptionsChanged } from "./columnDocumentation";
import type {
  CatalogConnectionMeta,
  CatalogFileListing,
  CatalogHistoryEntry,
  CatalogHistoryResponse,
  CatalogOverride,
  CatalogResourceDetail,
} from "./dataCatalogTypes";
import { useLanguage, useT } from "./i18n";
import { Modal } from "./modals";
import { worktreeUrl } from "./navigation";
import { toast } from "./toasts";
import { useApiResource } from "./useApiResource";
import { useAsyncAction } from "./useAsyncAction";
import { fill } from "./variables";

/** View shared description edit history for a resource and restore any previous text. */
export function CatalogHistoryModal({
  detail,
  onRestored,
  onClose,
}: {
  detail: CatalogResourceDetail;
  onRestored: () => Promise<void> | void;
  onClose: () => void;
}) {
  const t = useT();
  const language = useLanguage();
  const [refreshTick, setRefreshTick] = useState(0);
  const restore = useAsyncAction();
  const endpoint = withQuery("/data-catalog/history", {
    connection: detail.connection.id,
    kind: detail.resource.kind,
    schema: detail.resource.schema,
    name: detail.resource.name,
  });
  const history = useApiResource<CatalogHistoryResponse>(endpoint, {
    refresh: refreshTick,
  });
  const dateFormat = useMemo(
    () =>
      new Intl.DateTimeFormat(language, {
        dateStyle: "medium",
        timeStyle: "short",
      }),
    [language],
  );

  function currentSharedText(entry: CatalogHistoryEntry): string {
    const serverCurrent = history.data?.current;
    if (serverCurrent) {
      if (entry.target_kind === "resource") {
        return serverCurrent.resource;
      }
      if (Object.hasOwn(serverCurrent.columns, entry.column_name)) {
        return serverCurrent.columns[entry.column_name];
      }
      const match = Object.entries(serverCurrent.columns).find(
        ([name]) => name.toLowerCase() === entry.column_name.toLowerCase(),
      );
      return match?.[1] ?? "";
    }
    if (entry.target_kind === "resource") {
      return detail.description.shared_description;
    }
    const found = detail.columns.find(
      (col) => col.name.toLowerCase() === entry.column_name.toLowerCase(),
    );
    return found?.shared_description ?? "";
  }

  async function restoreText(entry: CatalogHistoryEntry, text: string) {
    await restore.run(async () => {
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
                target: entry.target_kind,
                column: entry.column_name,
                description: text,
              },
            ],
          },
          "PUT",
        ),
      );
      notifySharedDescriptionsChanged();
      setRefreshTick((n) => n + 1);
      toast.success(t("catalogHistoryRestored"));
      await onRestored();
    });
  }

  const title = detail.resource.schema
    ? `${detail.resource.schema}.${detail.resource.name}`
    : detail.resource.name;

  return (
    <Modal title={`${t("catalogHistory")} · ${title}`} wide onClose={onClose}>
      {restore.error && (
        <p className="notice error" role="alert">
          {restore.error}
        </p>
      )}
      {history.error && (
        <p className="notice error" role="alert">
          {history.error}
        </p>
      )}
      {history.pending && !history.data ? (
        <p className="muted catalog-modal-loading">
          <Loader2 size={16} className="spin" aria-hidden="true" />
          {t("loading")}
        </p>
      ) : !history.data?.entries.length ? (
        <div className="catalog-modal-empty">
          <History size={28} aria-hidden="true" />
          <p className="muted">{t("catalogHistoryEmpty")}</p>
        </div>
      ) : (
        <ol className="catalog-history-list">
          {history.data.entries.map((entry) => {
            const current = currentSharedText(entry);
            const canRestorePrevious =
              history.data!.can_edit && entry.previous_description !== current;
            const canRestoreNew =
              history.data!.can_edit &&
              entry.description !== "" &&
              entry.description !== current;
            const targetLabel =
              entry.target_kind === "resource"
                ? t(
                    detail.resource.kind === "table"
                      ? "shareDescriptionsTableRow"
                      : "shareDescriptionsFileRow",
                  )
                : entry.column_name;
            return (
              <li key={entry.id} className="catalog-history-item">
                <div className="catalog-history-meta">
                  <span className="badge">
                    {entry.target_kind === "column" ? (
                      <code>{targetLabel}</code>
                    ) : (
                      targetLabel
                    )}
                  </span>
                  <strong>{entry.author_name}</strong>
                  <time className="muted small" dateTime={entry.changed_at}>
                    {dateFormat.format(new Date(entry.changed_at))}
                  </time>
                  <span className="spacer" />
                  {canRestorePrevious && (
                    <button
                      type="button"
                      className="button secondary small"
                      disabled={restore.pending}
                      onClick={() =>
                        void restoreText(entry, entry.previous_description)
                      }
                    >
                      <RotateCcw size={12} aria-hidden="true" />
                      {t("catalogRestorePrevious")}
                    </button>
                  )}
                  {canRestoreNew && (
                    <button
                      type="button"
                      className="button secondary small"
                      disabled={restore.pending}
                      onClick={() => void restoreText(entry, entry.description)}
                    >
                      <RotateCcw size={12} aria-hidden="true" />
                      {t("catalogRestoreThis")}
                    </button>
                  )}
                </div>
                <div className="catalog-history-diff">
                  <div>
                    <span className="muted small">
                      {t("catalogHistoryBefore")}
                    </span>
                    <p className={!entry.previous_description ? "muted" : ""}>
                      {entry.previous_description || t("catalogEmptyText")}
                    </p>
                  </div>
                  <div>
                    <span className="muted small">
                      {t("catalogHistoryAfter")}
                    </span>
                    <p className={!entry.description ? "muted" : ""}>
                      {entry.description || t("catalogEmptyText")}
                    </p>
                  </div>
                </div>
              </li>
            );
          })}
        </ol>
      )}
    </Modal>
  );
}

/** Side-by-side comparison of project-only description overrides against the catalog text. */
export function CatalogOverridesModal({
  detail,
  onClose,
}: {
  detail: CatalogResourceDetail;
  onClose: () => void;
}) {
  const t = useT();
  const envId = detail.environment?.id;
  return (
    <Modal title={t("catalogOverridesTitle")} wide onClose={onClose}>
      <p className="muted small">{t("catalogOverridesHint")}</p>
      <ul className="catalog-overrides-list">
        {detail.overrides.items.map((item: CatalogOverride, index) => {
          const targetLabel =
            item.target === "resource"
              ? t(
                  detail.resource.kind === "table"
                    ? "shareDescriptionsTableRow"
                    : "shareDescriptionsFileRow",
                )
              : item.column;
          return (
            <li
              key={`${item.project_id}:${item.node_id}:${item.target}:${item.column}:${index}`}
              className="catalog-override-card"
            >
              <div className="catalog-override-head">
                <Link
                  to={worktreeUrl(item.worktree_id, "flow", envId, {
                    node: item.node_id,
                  })}
                  className="catalog-reader-chip"
                >
                  <Workflow size={12} aria-hidden="true" />
                  <strong>{item.project_name}</strong>
                  <span className="sep" aria-hidden="true">
                    ›
                  </span>
                  <span>{item.node_label}</span>
                </Link>
                <span className="badge">
                  {item.target === "column" ? (
                    <code>{targetLabel}</code>
                  ) : (
                    targetLabel
                  )}
                </span>
              </div>
              <div className="share-conflict-compare">
                <div>
                  <span className="muted small">
                    {t("catalogOverrideCatalogText")}
                  </span>
                  <p className={!item.catalog_description ? "muted" : ""}>
                    {item.catalog_description || t("catalogEmptyText")}
                  </p>
                </div>
                <div>
                  <span className="muted small">
                    {fill(t("catalogOverrideProjectText"), {
                      project: item.project_name,
                    })}
                  </span>
                  <p>{item.project_description}</p>
                </div>
              </div>
            </li>
          );
        })}
      </ul>
      {detail.overrides.hidden_project_count > 0 && (
        <p className="muted small">
          {fill(
            t(
              detail.overrides.hidden_project_count === 1
                ? "catalogHiddenOverridesOne"
                : "catalogHiddenOverridesMany",
            ),
            { count: detail.overrides.hidden_project_count },
          )}
        </p>
      )}
    </Modal>
  );
}

/** Browse a storage connection one folder level at a time without listing a full bucket. */
export function CatalogFolderBrowserModal({
  connection,
  onSelectFile,
  onClose,
}: {
  connection: CatalogConnectionMeta;
  onSelectFile: (fullPath: string) => void;
  onClose: () => void;
}) {
  const t = useT();
  const [path, setPath] = useState("");
  const [prefixInput, setPrefixInput] = useState("");
  const [prefix, setPrefix] = useState("");

  useEffect(() => {
    const timer = window.setTimeout(() => setPrefix(prefixInput.trim()), 200);
    return () => window.clearTimeout(timer);
  }, [prefixInput]);

  const listing = useApiResource<CatalogFileListing>(
    withQuery(
      `/data-catalog/connections/${encodeURIComponent(connection.id)}/files`,
      { path, prefix },
    ),
  );
  const segments = path ? path.split("/") : [];

  return (
    <Modal
      title={`${t("catalogBrowseFolders")} · ${connection.name}`}
      wide
      onClose={onClose}
    >
      <p className="muted small">{t("catalogBrowseHint")}</p>
      <div className="catalog-browser-toolbar">
        <nav
          className="catalog-browser-crumbs"
          aria-label={t("catalogFolderPath")}
        >
          <button
            type="button"
            className={`text-button ${path === "" ? "active" : ""}`}
            onClick={() => {
              setPath("");
              setPrefixInput("");
            }}
          >
            {t("catalogFolderRoot")}
          </button>
          {segments.map((segment, index) => {
            const target = segments.slice(0, index + 1).join("/");
            return (
              <span key={target} className="catalog-crumb-part">
                <ChevronRight size={13} aria-hidden="true" />
                <button
                  type="button"
                  className={`text-button ${target === path ? "active" : ""}`}
                  onClick={() => {
                    setPath(target);
                    setPrefixInput("");
                  }}
                >
                  {segment}
                </button>
              </span>
            );
          })}
        </nav>
        <label className="catalog-browser-filter">
          <Search size={14} aria-hidden="true" />
          <input
            type="search"
            value={prefixInput}
            placeholder={t("catalogFilterByPrefix")}
            aria-label={t("catalogFilterByPrefix")}
            onChange={(event) => setPrefixInput(event.target.value)}
          />
        </label>
      </div>
      {listing.error && (
        <p className="notice error" role="alert">
          {listing.error}
        </p>
      )}
      {listing.pending && !listing.data ? (
        <p className="muted catalog-modal-loading">
          <Loader2 size={16} className="spin" aria-hidden="true" />
          {t("loading")}
        </p>
      ) : !listing.data?.entries.length ? (
        <p className="muted">{t("catalogFolderEmpty")}</p>
      ) : (
        <>
          <ul className="catalog-browser-list">
            {listing.data.entries.map((entry) => (
              <li key={entry.full_path}>
                {entry.kind === "folder" ? (
                  <button
                    type="button"
                    className="catalog-browser-row"
                    onClick={() => {
                      setPath(entry.full_path);
                      setPrefixInput("");
                    }}
                  >
                    <Folder size={15} aria-hidden="true" />
                    <span className="catalog-browser-name">{entry.name}/</span>
                    <ChevronRight size={14} aria-hidden="true" />
                  </button>
                ) : (
                  <button
                    type="button"
                    className="catalog-browser-row"
                    onClick={() => {
                      onSelectFile(entry.full_path);
                      onClose();
                    }}
                  >
                    <FileText size={15} aria-hidden="true" />
                    <span className="catalog-browser-name">{entry.name}</span>
                    {entry.known && (
                      <span className="badge">{t("catalogFileInCatalog")}</span>
                    )}
                  </button>
                )}
              </li>
            ))}
          </ul>
          {listing.data.truncated && (
            <p className="muted small">{t("catalogFolderTruncated")}</p>
          )}
        </>
      )}
    </Modal>
  );
}
