import {
  AlertCircle,
  Database,
  Loader2,
  RefreshCw,
  Search,
  Settings2,
  X,
} from "lucide-react";
import {
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Link, useSearchParams } from "react-router";
import { api, send, withQuery } from "../api";
import CatalogDetail from "../CatalogDetail";
import {
  catalogResourceKey,
  clearCatalogDraft,
  columnDraftKey,
  setCatalogDraft,
  type CatalogDraftStore,
} from "../catalogDrafts";
import {
  CatalogFolderBrowserModal,
  CatalogHistoryModal,
  CatalogOverridesModal,
} from "../CatalogModals";
import CatalogSidebar from "../CatalogSidebar";
import { useSharedDescriptionsVersion } from "../columnDocumentation";
import type {
  CatalogConnectionSummary,
  CatalogOverview,
  CatalogResourceDetail,
  CatalogResourceKind,
} from "../dataCatalogTypes";
import { useT } from "../i18n";
import type { CatalogResourceRef } from "../navigation";
import PublishedDatasetDetail from "../PublishedDatasetDetail";
import {
  usePublishedDatasetsVersion,
  type PublishedDataset,
  type PublishedDatasetSummary,
} from "../publishedDatasets";
import { toast } from "../toasts";
import { useApiResource } from "../useApiResource";
import { DraftContext } from "../useRevisionDraft";
import { fill } from "../variables";

function firstResource(
  connections: CatalogConnectionSummary[],
): CatalogResourceRef | null {
  for (const conn of connections) {
    const first = conn.resources[0];
    if (first) {
      return {
        connection: conn.id,
        kind: first.kind,
        schema: first.schema,
        name: first.name,
      };
    }
  }
  return null;
}

export default function CatalogPage() {
  const t = useT();
  const [searchParams, setSearchParams] = useSearchParams();
  const sharedVersion = useSharedDescriptionsVersion();
  const publishedVersion = usePublishedDatasetsVersion();
  const [refreshTick, setRefreshTick] = useState(0);
  const [refreshingId, setRefreshingId] = useState<string | null>(null);
  const [inspectingFile, setInspectingFile] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [overridesOpen, setOverridesOpen] = useState(false);
  const [browsingConnection, setBrowsingConnection] =
    useState<CatalogConnectionSummary | null>(null);
  const [draftStore, setDraftStore] = useState<CatalogDraftStore>({});
  const [openColumns, setOpenColumns] = useState<Record<string, string>>({});

  const urlQuery = searchParams.get("q") || "";
  const [queryInput, setQueryInput] = useState(urlQuery);
  const [debouncedQuery, setDebouncedQuery] = useState(urlQuery);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(queryInput.trim());
    }, 150);
    return () => window.clearTimeout(timer);
  }, [queryInput]);

  const urlSelection = useMemo<CatalogResourceRef | null>(() => {
    const connection = searchParams.get("connection");
    const name = searchParams.get("name");
    const kind = searchParams.get("kind");
    if (!connection || !name || (kind !== "table" && kind !== "file")) {
      return null;
    }
    return {
      connection,
      kind: kind as CatalogResourceKind,
      schema: searchParams.get("schema") || "",
      name,
    };
  }, [searchParams]);

  const overviewEndpoint = withQuery("/data-catalog", {
    q: debouncedQuery || undefined,
  });
  const overview = useApiResource<CatalogOverview>(overviewEndpoint, {
    refresh: `${refreshTick}:${sharedVersion}`,
  });

  const datasetList = useApiResource<PublishedDatasetSummary[]>(
    withQuery("/published-datasets", { q: debouncedQuery || undefined }),
    { refresh: `${refreshTick}:${publishedVersion}` },
  );

  // The lists on screen stay until both have answered a new search, so that the
  // open detail stays too, with the description someone is writing in it.
  const [shown, setShown] = useState<{
    catalog: CatalogOverview | null;
    datasets: PublishedDatasetSummary[];
  } | null>(null);
  const loading = overview.pending || datasetList.pending;
  if (!loading) {
    const latest = {
      catalog: overview.data ?? shown?.catalog ?? null,
      datasets: datasetList.data ?? shown?.datasets ?? [],
    };
    if (latest.catalog !== shown?.catalog || latest.datasets !== shown.datasets)
      setShown(latest);
  }
  const catalog = shown?.catalog;
  const datasets = shown?.datasets ?? [];
  const connections = useMemo(() => catalog?.connections ?? [], [catalog]);
  // What the lists on screen answer, rather than what is being typed.
  const query = catalog?.query ?? "";
  // Published datasets come first: without a target in the URL, the first one opens.
  const selectedDataset =
    searchParams.get("dataset") ||
    (urlSelection ? null : (datasets[0]?.id ?? null));
  const dataset = useApiResource<PublishedDataset>(
    selectedDataset
      ? `/published-datasets/${encodeURIComponent(selectedDataset)}`
      : null,
    { refresh: `${refreshTick}:${publishedVersion}` },
  );
  const selectDataset = useCallback(
    (id: string) =>
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams({ dataset: id });
          const q = prev.get("q");
          if (q) next.set("q", q);
          return next;
        },
        { replace: true },
      ),
    [setSearchParams],
  );

  // Use the URL target when present, otherwise fall back to the first visible resource.
  const selected = useMemo<CatalogResourceRef | null>(() => {
    if (selectedDataset) return null;
    if (urlSelection) {
      if (
        !catalog ||
        connections.some((conn) => conn.id === urlSelection.connection)
      ) {
        return urlSelection;
      }
    }
    return firstResource(connections);
  }, [selectedDataset, urlSelection, catalog, connections]);

  const selectResource = useCallback(
    (target: CatalogResourceRef) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          next.delete("dataset");
          next.set("connection", target.connection);
          next.set("kind", target.kind);
          if (target.schema) next.set("schema", target.schema);
          else next.delete("schema");
          next.set("name", target.name);
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  // Typing in a detail that opened by itself names it in the URL, as a click in
  // the list does. Otherwise a search would open its first result instead.
  const keepOpen = () => {
    if (selectedDataset) {
      if (!searchParams.get("dataset")) selectDataset(selectedDataset);
    } else if (selected && selected !== urlSelection) selectResource(selected);
  };

  const detailEndpoint = selected
    ? withQuery("/data-catalog/resource", {
        connection: selected.connection,
        kind: selected.kind,
        schema: selected.schema || "",
        name: selected.name,
      })
    : null;
  const detail = useApiResource<CatalogResourceDetail>(detailEndpoint, {
    refresh: `${refreshTick}:${sharedVersion}`,
  });

  const matchedColumns = useMemo(() => {
    if (!selected) return undefined;
    const conn = connections.find((c) => c.id === selected.connection);
    const item = conn?.resources.find(
      (r) =>
        r.kind === selected.kind &&
        r.schema === (selected.schema || "") &&
        r.name === selected.name,
    );
    return item?.matched_columns;
  }, [selected, connections]);

  const reload = useCallback(() => {
    setRefreshTick((n) => n + 1);
  }, []);

  const setDetailData = detail.setData;
  // An answer that arrives after another resource was opened is not shown in its place.
  const openedEndpoint = useRef(detailEndpoint);
  useLayoutEffect(() => {
    openedEndpoint.current = detailEndpoint;
  });
  const refreshSelected = useCallback(async () => {
    setRefreshTick((n) => n + 1);
    if (!detailEndpoint) return;
    try {
      const fresh = await api<CatalogResourceDetail>(detailEndpoint);
      if (openedEndpoint.current === detailEndpoint) setDetailData(fresh);
    } catch {
      // The tick above triggers the normal resource reload with error handling.
    }
  }, [detailEndpoint, setDetailData]);

  const handleRefreshConnection = useCallback(
    async (connectionId: string) => {
      setRefreshingId(connectionId);
      try {
        const result = await api<{ table_count: number }>(
          `/data-catalog/connections/${encodeURIComponent(connectionId)}/refresh`,
          { method: "POST" },
        );
        toast.success(
          fill(t("catalogRefreshedSuccess"), { count: result.table_count }),
        );
      } catch (error) {
        toast.error(error);
      } finally {
        setRefreshingId(null);
        reload();
      }
    },
    [reload, t],
  );

  const handleInspectFile = useCallback(async () => {
    if (!selected || selected.kind !== "file") return;
    setInspectingFile(true);
    try {
      await api(
        `/data-catalog/connections/${encodeURIComponent(selected.connection)}/files/inspect`,
        send({ path: selected.name }, "POST"),
      );
      toast.success(t("catalogFileInspected"));
      reload();
    } catch (error) {
      toast.error(error);
    } finally {
      setInspectingFile(false);
    }
  }, [selected, reload, t]);

  const handleDraftChange = useCallback(
    (
      resourceKey: string,
      fieldKey: string,
      text: string,
      currentText: string,
      currentShared: string,
      keepUnchanged?: boolean,
    ) => {
      setDraftStore((prev) =>
        setCatalogDraft(
          prev,
          resourceKey,
          fieldKey,
          text,
          currentText,
          currentShared,
          keepUnchanged,
        ),
      );
    },
    [],
  );

  const handleDraftClear = useCallback(
    (resourceKey: string, fieldKey: string) => {
      setDraftStore((prev) => clearCatalogDraft(prev, resourceKey, fieldKey));
      setOpenColumns((prev) => {
        const active = prev[resourceKey];
        if (!active || columnDraftKey(active) !== fieldKey) return prev;
        const next = { ...prev };
        delete next[resourceKey];
        return next;
      });
    },
    [],
  );

  const handleEditingColumnChange = useCallback(
    (resourceKey: string, column: string | null) => {
      setOpenColumns((prev) => {
        if (column === null) {
          if (!Object.hasOwn(prev, resourceKey)) return prev;
          const next = { ...prev };
          delete next[resourceKey];
          return next;
        }
        if (prev[resourceKey] === column) return prev;
        return { ...prev, [resourceKey]: column };
      });
    },
    [],
  );

  const draftCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const [key, fields] of Object.entries(draftStore)) {
      const count = Object.keys(fields).length;
      if (count > 0) counts[key] = count;
    }
    return counts;
  }, [draftStore]);

  const registerDraft = useContext(DraftContext);
  const hasDrafts = Object.keys(draftCounts).length > 0;
  const discardAllDrafts = useCallback(() => {
    setDraftStore({});
    setOpenColumns({});
  }, []);
  useEffect(() => {
    if (!hasDrafts || !registerDraft) return;
    return registerDraft({
      scope: "page",
      autosave: false,
      persist: async () => undefined,
      discard: discardAllDrafts,
    });
  }, [hasDrafts, registerDraft, discardAllDrafts]);

  const detailResourceKey = detail.data
    ? catalogResourceKey(detail.data.connection.id, detail.data.resource)
    : null;

  const firstUnrefreshedDb = useMemo(
    () =>
      connections.find(
        (c) => c.family === "database" && c.resources.length === 0,
      ),
    [connections],
  );

  const hasEnvironment = Boolean(catalog?.environment);

  return (
    <main className="catalog-page" aria-labelledby="catalog-heading">
      <div className="catalog-content">
        <header className="catalog-header">
          <div>
            <span className="eyebrow">{t("workspace")}</span>
            <h1 id="catalog-heading">{t("catalog")}</h1>
            <p className="catalog-subtitle">{t("catalogSubtitle")}</p>
          </div>
          <label className="catalog-search">
            <Search size={15} aria-hidden="true" />
            <input
              type="search"
              value={queryInput}
              placeholder={t("catalogSearchPlaceholder")}
              aria-label={t("catalogSearchPlaceholder")}
              onChange={(event) => setQueryInput(event.target.value)}
            />
            {queryInput && (
              <button
                type="button"
                className="icon"
                aria-label={t("clearSearch")}
                onClick={() => {
                  setQueryInput("");
                  setDebouncedQuery("");
                }}
              >
                <X size={13} aria-hidden="true" />
              </button>
            )}
          </label>
        </header>

        {(overview.error || datasetList.error) && (
          <p className="notice error" role="alert">
            {overview.error || datasetList.error}
          </p>
        )}

        {catalog && !catalog.environment && (
          <div className="notice warning catalog-env-banner" role="status">
            <AlertCircle size={16} aria-hidden="true" />
            <div className="grow">
              <strong>{t("catalogNoEnvironmentTitle")}</strong>
              <p>
                {t(
                  catalog.is_admin
                    ? "catalogNoEnvironmentAdmin"
                    : "catalogNoEnvironmentMember",
                )}
              </p>
            </div>
            {catalog.is_admin && (
              <Link
                to="/instance-settings/environments"
                className="button secondary small"
              >
                <Settings2 size={14} aria-hidden="true" />
                {t("catalogChooseEnvironment")}
              </Link>
            )}
          </div>
        )}

        {!shown ? (
          <div className="catalog-loading">
            <Loader2 size={18} className="spin" aria-hidden="true" />
            <span>{t("loading")}</span>
          </div>
        ) : (
          <div className="catalog-layout">
            <CatalogSidebar
              // Each search starts from the top of its results.
              key={query}
              busy={loading}
              datasets={datasets}
              selectedDataset={selectedDataset}
              onSelectDataset={selectDataset}
              connections={connections}
              hasEnvironment={hasEnvironment}
              query={query}
              selected={selected}
              draftCounts={draftCounts}
              refreshingId={refreshingId}
              onSelect={selectResource}
              onRefreshConnection={(id) => void handleRefreshConnection(id)}
              onBrowseConnection={(conn) => setBrowsingConnection(conn)}
            />
            <div className="catalog-main" onChange={keepOpen}>
              {selectedDataset ? (
                dataset.data ? (
                  <PublishedDatasetDetail
                    key={dataset.data.id}
                    dataset={dataset.data}
                  />
                ) : (
                  <section className="catalog-empty-panel">
                    {dataset.error ? (
                      <p className="notice error" role="alert">
                        {dataset.error}
                      </p>
                    ) : (
                      <span className="muted" role="status">
                        {t("loading")}
                      </span>
                    )}
                  </section>
                )
              ) : detail.error ? (
                <section className="catalog-empty-panel">
                  <p className="notice error" role="alert">
                    {detail.error}
                  </p>
                </section>
              ) : detail.data && detailResourceKey ? (
                <CatalogDetail
                  key={detailResourceKey}
                  detail={detail.data}
                  matchedColumns={matchedColumns}
                  drafts={draftStore[detailResourceKey]}
                  initialEditingColumn={openColumns[detailResourceKey] ?? null}
                  onDraftChange={handleDraftChange}
                  onDraftClear={handleDraftClear}
                  onEditingColumnChange={handleEditingColumnChange}
                  onChanged={refreshSelected}
                  onInspectFile={
                    detail.data.resource.kind === "file"
                      ? handleInspectFile
                      : undefined
                  }
                  inspectingFile={inspectingFile}
                  onOpenHistory={() => setHistoryOpen(true)}
                  onOpenOverrides={() => setOverridesOpen(true)}
                />
              ) : detail.pending && selected ? (
                <section className="catalog-empty-panel">
                  <Loader2 size={18} className="spin" aria-hidden="true" />
                  <span className="muted">{t("loading")}</span>
                </section>
              ) : (
                <section className="catalog-empty-panel">
                  <Database size={32} aria-hidden="true" />
                  <h2>
                    {t(
                      query
                        ? "noSearchResults"
                        : connections.length === 0
                          ? "catalogEmptyNoConnectionsTitle"
                          : "catalogEmptySelectTitle",
                    )}
                  </h2>
                  <p className="muted">
                    {t(
                      query
                        ? "catalogSearchEmptyHint"
                        : connections.length === 0
                          ? catalog?.is_admin
                            ? "catalogEmptyAdminHint"
                            : "catalogEmptyMemberHint"
                          : "catalogEmptySelectHint",
                    )}
                  </p>
                  {!query && firstUnrefreshedDb && hasEnvironment && (
                    <button
                      type="button"
                      className="button primary small"
                      disabled={refreshingId === firstUnrefreshedDb.id}
                      onClick={() =>
                        void handleRefreshConnection(firstUnrefreshedDb.id)
                      }
                    >
                      <RefreshCw
                        size={13}
                        className={
                          refreshingId === firstUnrefreshedDb.id
                            ? "spin"
                            : undefined
                        }
                        aria-hidden="true"
                      />
                      {fill(t("catalogRefreshConnection"), {
                        connection: firstUnrefreshedDb.name,
                      })}
                    </button>
                  )}
                  {!query && connections.length === 0 && catalog?.is_admin && (
                    <Link
                      to="/instance-settings/connections"
                      className="button primary small"
                    >
                      {t("connections")}
                    </Link>
                  )}
                </section>
              )}
            </div>
          </div>
        )}
      </div>

      {historyOpen && detail.data && (
        <CatalogHistoryModal
          detail={detail.data}
          onRestored={refreshSelected}
          onClose={() => setHistoryOpen(false)}
        />
      )}
      {overridesOpen && detail.data && (
        <CatalogOverridesModal
          detail={detail.data}
          onClose={() => setOverridesOpen(false)}
        />
      )}
      {browsingConnection && (
        <CatalogFolderBrowserModal
          connection={browsingConnection}
          onSelectFile={(fullPath) =>
            selectResource({
              connection: browsingConnection.id,
              kind: "file",
              schema: "",
              name: fullPath,
            })
          }
          onClose={() => setBrowsingConnection(null)}
        />
      )}
    </main>
  );
}
