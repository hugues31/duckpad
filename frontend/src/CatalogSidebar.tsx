import {
  AlertTriangle,
  BadgeCheck,
  Database,
  Eye,
  FileText,
  Folder,
  FolderOpen,
  RefreshCw,
  Table2,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import { catalogResourceKey } from "./catalogDrafts";
import type {
  CatalogConnectionSummary,
  CatalogResourceSummary,
} from "./dataCatalogTypes";
import { countLabel, useLanguage, useT } from "./i18n";
import type { CatalogResourceRef } from "./navigation";
import type { PublishedDatasetSummary } from "./publishedDatasets";
import { fill } from "./variables";

const VIRTUAL_THRESHOLD = 120;
const OVERSCAN = 15;

type SidebarRow =
  | {
      kind: "connection";
      key: string;
      height: number;
      connection: CatalogConnectionSummary;
    }
  | {
      kind: "status";
      key: string;
      height: number;
      connection: CatalogConnectionSummary;
    }
  | {
      kind: "error";
      key: string;
      height: number;
      connection: CatalogConnectionSummary;
    }
  | {
      kind: "schema";
      key: string;
      height: number;
      connection: CatalogConnectionSummary;
      schema: string;
    }
  | {
      kind: "resource";
      key: string;
      height: number;
      connection: CatalogConnectionSummary;
      resource: CatalogResourceSummary;
    }
  | {
      kind: "empty";
      key: string;
      height: number;
      connection: CatalogConnectionSummary;
    }
  | {
      kind: "browse";
      key: string;
      height: number;
      connection: CatalogConnectionSummary;
    };

function resourceKey(
  connectionId: string,
  resource: Pick<CatalogResourceRef, "kind" | "schema" | "name">,
) {
  return catalogResourceKey(connectionId, resource);
}

/** The datasets that projects publish, listed before the tables they may come from. */
function PublishedDatasets({
  datasets,
  selected,
  onSelect,
}: {
  datasets: PublishedDatasetSummary[];
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const t = useT();
  if (!datasets.length) return null;
  return (
    <section
      className="catalog-published"
      aria-labelledby="catalog-published-title"
    >
      <div className="catalog-sidebar-section-head">
        <h2 className="eyebrow" id="catalog-published-title">
          {t("publishedDatasets")}
        </h2>
        <span className="catalog-section-count">{datasets.length}</span>
      </div>
      <div className="catalog-published-list">
        {datasets.map((dataset) => {
          const active = dataset.id === selected;
          const state = dataset.failed
            ? t("datasetStateFailed")
            : dataset.waiting
              ? t("datasetStateWaiting")
              : "";
          return (
            <button
              key={dataset.id}
              type="button"
              className={`catalog-resource-row ${active ? "active" : ""}`}
              aria-current={active ? "true" : undefined}
              title={[dataset.name, state].filter(Boolean).join(" — ")}
              onClick={() => onSelect(dataset.id)}
            >
              {state ? (
                <AlertTriangle
                  size={14}
                  className="catalog-resource-icon warn"
                  aria-hidden="true"
                />
              ) : (
                <BadgeCheck
                  size={14}
                  className="catalog-resource-icon"
                  aria-hidden="true"
                />
              )}
              <span className="catalog-resource-name">{dataset.name}</span>
              {state && <span className="sr-only">{state}</span>}
              {dataset.project && (
                <span className="catalog-published-project">
                  {dataset.project.name}
                </span>
              )}
            </button>
          );
        })}
      </div>
    </section>
  );
}

export default function CatalogSidebar({
  datasets,
  selectedDataset,
  onSelectDataset,
  connections,
  hasEnvironment,
  query,
  busy,
  selected,
  draftCounts,
  refreshingId,
  onSelect,
  onRefreshConnection,
  onBrowseConnection,
}: {
  datasets: PublishedDatasetSummary[];
  selectedDataset: string | null;
  onSelectDataset: (id: string) => void;
  connections: CatalogConnectionSummary[];
  hasEnvironment: boolean;
  query: string;
  /** Other lists are on their way. */
  busy: boolean;
  selected: CatalogResourceRef | null;
  /** Unsaved draft counts keyed by `catalogResourceKey`. */
  draftCounts?: Record<string, number>;
  refreshingId: string | null;
  onSelect: (target: CatalogResourceRef) => void;
  onRefreshConnection: (connectionId: string) => void;
  onBrowseConnection: (connection: CatalogConnectionSummary) => void;
}) {
  const t = useT();
  const language = useLanguage();
  const scrollRef = useRef<HTMLDivElement>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(560);

  const dateFormat = useMemo(
    () => new Intl.DateTimeFormat(language, { dateStyle: "medium" }),
    [language],
  );

  const selectedKey = selected
    ? resourceKey(selected.connection, selected)
    : null;

  // Flatten connections, schema headings and resources into one render list
  // so small catalogs render naturally and 5,000-table catalogs virtualize smoothly.
  const rows = useMemo<SidebarRow[]>(() => {
    const items: SidebarRow[] = [];
    for (const connection of connections) {
      items.push({
        kind: "connection",
        key: `conn:${connection.id}`,
        height: 40,
        connection,
      });
      if (connection.last_error) {
        items.push({
          kind: "error",
          key: `err:${connection.id}`,
          height: 54,
          connection,
        });
      }
      if (
        connection.family === "database" &&
        (connection.refreshed_at || connection.truncated)
      ) {
        items.push({
          kind: "status",
          key: `status:${connection.id}`,
          height: 22,
          connection,
        });
      }
      if (connection.resources.length === 0) {
        if (!query) {
          items.push({
            kind: "empty",
            key: `empty:${connection.id}`,
            height: 34,
            connection,
          });
        }
      } else if (connection.family === "database") {
        let currentSchema: string | null = null;
        for (const resource of connection.resources) {
          if (resource.schema && resource.schema !== currentSchema) {
            currentSchema = resource.schema;
            items.push({
              kind: "schema",
              key: `schema:${connection.id}:${currentSchema}`,
              height: 26,
              connection,
              schema: currentSchema,
            });
          }
          items.push({
            kind: "resource",
            key: `res:${resourceKey(connection.id, resource)}`,
            height: 32,
            connection,
            resource,
          });
        }
      } else {
        for (const resource of connection.resources) {
          items.push({
            kind: "resource",
            key: `res:${resourceKey(connection.id, resource)}`,
            height: 32,
            connection,
            resource,
          });
        }
      }
      if (connection.family === "storage" && hasEnvironment) {
        items.push({
          kind: "browse",
          key: `browse:${connection.id}`,
          height: 32,
          connection,
        });
      }
    }
    return items;
  }, [connections, hasEnvironment, query]);

  const virtualized = rows.length > VIRTUAL_THRESHOLD;

  const { offsets, totalHeight } = useMemo(() => {
    const starts: number[] = new Array<number>(rows.length);
    let y = 0;
    for (let i = 0; i < rows.length; i++) {
      starts[i] = y;
      y += rows[i].height;
    }
    return { offsets: starts, totalHeight: y };
  }, [rows]);

  const resourceRowIndexes = useMemo(
    () =>
      rows.flatMap((row, index) => (row.kind === "resource" ? [index] : [])),
    [rows],
  );

  useEffect(() => {
    if (!virtualized || !scrollRef.current) return;
    const node = scrollRef.current;
    const updateHeight = () => {
      if (node.clientHeight > 0) setViewportHeight(node.clientHeight);
    };
    updateHeight();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(updateHeight);
    observer.observe(node);
    return () => observer.disconnect();
  }, [virtualized]);

  // Keep the selected row visible when navigating from a deep link or keyboard.
  useEffect(() => {
    if (!virtualized || !selectedKey || !scrollRef.current) return;
    const idx = rows.findIndex(
      (row) =>
        row.kind === "resource" &&
        resourceKey(row.connection.id, row.resource) === selectedKey,
    );
    if (idx < 0) return;
    const top = offsets[idx];
    const bottom = top + rows[idx].height;
    const el = scrollRef.current;
    if (top < el.scrollTop) {
      el.scrollTop = Math.max(0, top - 24);
    } else if (bottom > el.scrollTop + el.clientHeight) {
      el.scrollTop = bottom - el.clientHeight + 24;
    }
  }, [virtualized, selectedKey, rows, offsets]);

  const handleListKeyDown = useCallback(
    (event: KeyboardEvent<HTMLDivElement>) => {
      if (
        !resourceRowIndexes.length ||
        !["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)
      ) {
        return;
      }
      event.preventDefault();
      const currentPos = selectedKey
        ? resourceRowIndexes.findIndex((rowIndex) => {
            const row = rows[rowIndex];
            return (
              row.kind === "resource" &&
              resourceKey(row.connection.id, row.resource) === selectedKey
            );
          })
        : -1;
      let nextPos = 0;
      if (event.key === "ArrowDown") {
        nextPos =
          currentPos < 0
            ? 0
            : Math.min(resourceRowIndexes.length - 1, currentPos + 1);
      } else if (event.key === "ArrowUp") {
        nextPos = currentPos <= 0 ? 0 : currentPos - 1;
      } else if (event.key === "Home") {
        nextPos = 0;
      } else if (event.key === "End") {
        nextPos = resourceRowIndexes.length - 1;
      }
      const nextRow = rows[resourceRowIndexes[nextPos]];
      if (nextRow?.kind === "resource") {
        onSelect({
          connection: nextRow.connection.id,
          kind: nextRow.resource.kind,
          schema: nextRow.resource.schema,
          name: nextRow.resource.name,
        });
      }
    },
    [resourceRowIndexes, rows, selectedKey, onSelect],
  );

  // Binary search the first visible row when virtualized.
  let startIndex = 0;
  let endIndex = rows.length;
  let topPad = 0;
  let bottomPad = 0;
  if (virtualized) {
    let lo = 0;
    let hi = rows.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (offsets[mid] + rows[mid].height < scrollTop) lo = mid + 1;
      else hi = mid;
    }
    startIndex = Math.max(0, lo - OVERSCAN);
    const limitY = scrollTop + viewportHeight;
    let end = startIndex;
    while (end < rows.length && offsets[end] < limitY) end++;
    endIndex = Math.min(rows.length, end + OVERSCAN);
    topPad = offsets[startIndex] || 0;
    const renderedBottom =
      endIndex < rows.length ? offsets[endIndex] : totalHeight;
    bottomPad = Math.max(0, totalHeight - renderedBottom);
  }

  const visibleSlice = virtualized ? rows.slice(startIndex, endIndex) : rows;
  const visibleConnectionsCount = query
    ? connections.filter((c) => c.resources.length > 0).length
    : connections.length;

  function renderRow(row: SidebarRow) {
    if (row.kind === "connection") {
      const { connection } = row;
      const Icon = connection.family === "storage" ? Folder : Database;
      const isRefreshing = refreshingId === connection.id;
      return (
        <div key={row.key} className="catalog-conn-header">
          <Icon size={14} className="catalog-conn-icon" aria-hidden="true" />
          <strong className="catalog-conn-name" title={connection.name}>
            {connection.name}
          </strong>
          <span className="catalog-conn-type">{connection.connector_name}</span>
          {connection.family === "database" && hasEnvironment && (
            <button
              type="button"
              className="icon catalog-conn-action"
              title={t("catalogRefreshSchema")}
              aria-label={`${t("catalogRefreshSchema")} · ${connection.name}`}
              disabled={isRefreshing}
              onClick={() => onRefreshConnection(connection.id)}
            >
              <RefreshCw
                size={13}
                className={isRefreshing ? "spin" : undefined}
                aria-hidden="true"
              />
            </button>
          )}
        </div>
      );
    }
    if (row.kind === "error") {
      const { connection } = row;
      return (
        <div key={row.key} className="catalog-conn-error" role="alert">
          <AlertTriangle size={12} aria-hidden="true" />
          <span title={connection.last_error || undefined}>
            {connection.last_error}
          </span>
        </div>
      );
    }
    if (row.kind === "status") {
      const { connection } = row;
      return (
        <div key={row.key} className="catalog-conn-meta">
          {connection.refreshed_at && (
            <span>
              {fill(t("catalogRefreshedOn"), {
                date: dateFormat.format(new Date(connection.refreshed_at)),
              })}
            </span>
          )}
          {connection.truncated && (
            <span> · {t("catalogTablesTruncated")}</span>
          )}
        </div>
      );
    }
    if (row.kind === "schema") {
      return (
        <div key={row.key} className="catalog-schema-heading">
          {row.schema}
        </div>
      );
    }
    if (row.kind === "empty") {
      const { connection } = row;
      return (
        <div key={row.key} className="catalog-conn-empty">
          <span className="muted small">
            {t(
              connection.family === "database"
                ? "catalogNoCachedTables"
                : "catalogNoKnownFiles",
            )}
          </span>
          {connection.family === "database" && hasEnvironment && (
            <button
              type="button"
              className="text-button"
              aria-label={`${t("catalogRefreshSchema")} · ${connection.name}`}
              disabled={refreshingId === connection.id}
              onClick={() => onRefreshConnection(connection.id)}
            >
              {t("catalogRefreshNow")}
            </button>
          )}
        </div>
      );
    }
    if (row.kind === "browse") {
      const { connection } = row;
      return (
        <button
          key={row.key}
          type="button"
          className="catalog-browse-trigger"
          aria-label={`${t("catalogBrowseFolders")} · ${connection.name}`}
          onClick={() => onBrowseConnection(connection)}
        >
          <FolderOpen size={13} aria-hidden="true" />
          <span>{t("catalogBrowseFolders")}</span>
        </button>
      );
    }
    const { connection, resource } = row;
    const itemKey = resourceKey(connection.id, resource);
    const isActive = selectedKey === itemKey;
    const draftCount = connection.can_edit ? (draftCounts?.[itemKey] ?? 0) : 0;
    const draftLabel =
      draftCount > 0
        ? countLabel(
            t,
            draftCount,
            "catalogUnsavedDescriptionOne",
            "catalogUnsavedDescriptionsMany",
          )
        : "";
    const Icon =
      resource.kind === "file" ? FileText : resource.is_view ? Eye : Table2;
    const pct =
      resource.total_columns > 0
        ? Math.round(
            (resource.described_columns / resource.total_columns) * 100,
          )
        : 0;
    const matchedHint = resource.matched_columns?.length
      ? `${t("columns")}: ${resource.matched_columns.join(", ")}`
      : undefined;
    return (
      <button
        key={row.key}
        type="button"
        className={`catalog-resource-row ${isActive ? "active" : ""}`}
        aria-current={isActive ? "true" : undefined}
        title={
          matchedHint ? `${resource.name} — ${matchedHint}` : resource.name
        }
        onClick={() =>
          onSelect({
            connection: connection.id,
            kind: resource.kind,
            schema: resource.schema,
            name: resource.name,
          })
        }
      >
        <Icon size={14} className="catalog-resource-icon" aria-hidden="true" />
        <span className="catalog-resource-name">{resource.name}</span>
        {draftCount > 0 && (
          <span className="catalog-sidebar-draft" title={draftLabel}>
            <span className="catalog-sidebar-draft-dot" aria-hidden="true" />
            <span className="sr-only">{draftLabel}</span>
          </span>
        )}
        {resource.total_columns > 0 && (
          <span
            className="catalog-coverage"
            aria-label={fill(t("catalogDescribedRatio"), {
              described: resource.described_columns,
              total: resource.total_columns,
            })}
          >
            <span className="catalog-coverage-fraction">
              {resource.described_columns}/{resource.total_columns}
            </span>
            <span className="catalog-coverage-bar" aria-hidden="true">
              <span style={{ width: `${pct}%` }} />
            </span>
          </span>
        )}
      </button>
    );
  }

  return (
    <aside
      className="catalog-sidebar"
      aria-label={t("catalogContents")}
      aria-busy={busy}
    >
      <PublishedDatasets
        datasets={datasets}
        selected={selectedDataset}
        onSelect={onSelectDataset}
      />
      <div className="catalog-sidebar-section-head">
        <span className="eyebrow">{t("connections")}</span>
        <span className="catalog-section-count">{visibleConnectionsCount}</span>
      </div>
      {connections.length === 0 ? (
        <p className="muted small catalog-sidebar-empty">
          {t("catalogNoConnections")}
        </p>
      ) : query &&
        connections.every((connection) => connection.resources.length === 0) ? (
        <p className="muted small catalog-sidebar-empty">
          {t("noSearchResults")}
        </p>
      ) : (
        <div
          ref={scrollRef}
          className={`catalog-tree ${virtualized ? "virtualized" : ""}`}
          role="region"
          aria-label={t("catalogTableList")}
          tabIndex={0}
          onKeyDown={handleListKeyDown}
          onScroll={
            virtualized
              ? (event) => setScrollTop(event.currentTarget.scrollTop)
              : undefined
          }
        >
          {virtualized && topPad > 0 && (
            <div style={{ height: topPad }} aria-hidden="true" />
          )}
          {visibleSlice.map(renderRow)}
          {virtualized && bottomPad > 0 && (
            <div style={{ height: bottomPad }} aria-hidden="true" />
          )}
        </div>
      )}
    </aside>
  );
}
