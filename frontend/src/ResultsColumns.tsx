import {
  BarChart3,
  CircleCheck,
  Database,
  Folder,
  GitCompareArrows,
  GitBranch,
  Loader2,
  Share2,
} from "lucide-react";
import {
  memo,
  useCallback,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Link } from "react-router";
import { api, withQuery } from "./api";
import { ColumnFilter, useColumnFilter } from "./columnFilter";
import {
  inheritedDescription,
  resourceDisplayName,
  saveSharedDescriptions,
  useResolvedDocumentation,
  type InheritedDescription,
  type ResolvedText,
  type SharedResourceInfo,
} from "./columnDocumentation";
import type { ColumnOrigins } from "./ColumnLineage";
import { countLabel, useT } from "./i18n";
import {
  ColumnDescription,
  DatasetDescription,
  type SaveDocumentation,
  type SharedEditContext,
} from "./OutputDescriptions";
import { worktreeUrl } from "./navigation";
import Pager from "./Pager";
import {
  clock,
  outputKey,
  roundDecimals,
  seconds,
  type ResultsTarget,
} from "./results";
import ShareDescriptionsModal, {
  type ShareableDescriptionItem,
} from "./ShareDescriptionsModal";
import { toast } from "./toasts";
import type {
  ColumnStatistics,
  Dataset,
  ResultStatistics,
  Snapshot,
  Statuses,
} from "./types";
import { useApiResource } from "./useApiResource";
import { useAsyncAction } from "./useAsyncAction";
import { usePartitionQuery } from "./worktree";
import { readableDocumentation } from "./readableDocumentation";

const COLUMNS_PAGE_SIZE = 100;
const EMPTY_DESCRIPTIONS: Record<string, string> = {};
const EMPTY_RESOLVED: ResolvedText = {
  description: "",
  origin: null,
  project_description: "",
  shared_description: "",
  database_comment: "",
};

/**
 * The columns of a dataset with their type and description, shown at once, and
 * statistics of the whole result computed only when asked.
 */
export default function ResultsColumns({
  snapshot,
  environment,
  statuses,
  target,
  dataset,
  canEdit,
  onSaveDocumentation,
  onColumn,
  onLineage,
}: {
  snapshot: Snapshot;
  environment: string;
  statuses: Statuses;
  target: ResultsTarget;
  dataset?: Dataset;
  canEdit: boolean;
  onSaveDocumentation: SaveDocumentation;
  onColumn: (column: string) => void;
  onLineage?: (column: string) => void;
}) {
  const t = useT();
  const partition = usePartitionQuery(target.node, target.port);
  const worktree = snapshot.worktree.id;
  const key = outputKey(target);
  const documentation = readableDocumentation(snapshot.bundle);
  const { data: resolvedDoc, refresh: refreshResolved } =
    useResolvedDocumentation(snapshot, environment, statuses);
  const resolvedOutput = resolvedDoc?.outputs?.[key];
  const inherited = resolvedDoc?.inherited?.[key];
  const descriptions = documentation?.columns?.[key] ?? EMPTY_DESCRIPTIONS;
  const projectName = snapshot.bundle?.flow?.name || t("projectDocs");
  const [shareOpen, setShareOpen] = useState(false);
  const [page, setPage] = useState({ scope: "", offset: 0 });

  const endpoint = withQuery(
    `/worktrees/${worktree}/statistics/${encodeURIComponent(target.node)}`,
    { environment, port: target.port, ...partition },
  );
  const loaded = useApiResource<ResultStatistics>(dataset ? endpoint : null, {
    refresh: dataset?.id,
  });
  const compute = useAsyncAction();
  const controller = useRef<AbortController | null>(null);
  const info = loaded.data?.dataset === dataset?.id ? loaded.data : null;
  const statistics = info?.statistics;
  const origins = useApiResource<ColumnOrigins>(
    !dataset
      ? withQuery(`/worktrees/${worktree}/lineage/columns`, {
          node: target.node,
          port: target.port,
          environment,
        })
      : null,
    { refresh: snapshot.revision },
  );
  const described = origins.data?.outputs[0]?.columns;
  const columns = useMemo(
    () =>
      dataset?.columns ||
      (described?.length ? described : null) ||
      // Without a result or a description from code, documented, shared and database-commented columns are listed.
      Object.keys({
        ...inherited,
        ...resolvedOutput?.columns,
        ...descriptions,
      }).map((name) => ({
        name,
        type: "",
      })),
    [
      dataset?.columns,
      described,
      inherited,
      resolvedOutput?.columns,
      descriptions,
    ],
  );
  const filter = useColumnFilter(columns);
  const pageScope = `${key}\0${filter.query}`;
  const pageOffset =
    page.scope === pageScope && page.offset < filter.items.length
      ? page.offset
      : 0;
  const visibleItems =
    filter.items.length > COLUMNS_PAGE_SIZE
      ? filter.items.slice(pageOffset, pageOffset + COLUMNS_PAGE_SIZE)
      : filter.items;
  const schema = info?.schema;
  const changes = schema
    ? schema.added.length + schema.removed.length + schema.retyped.length
    : 0;

  const shareableItems = useMemo<ShareableDescriptionItem[]>(() => {
    if (!resolvedOutput) return [];
    const items: ShareableDescriptionItem[] = [];
    const datasetProject = documentation?.datasets?.[key] || "";
    if (datasetProject) {
      items.push({
        id: "resource",
        target: "resource",
        outputColumn: "",
        sourceColumn: "",
        label: t(
          resolvedOutput.resource.kind === "table"
            ? "shareDescriptionsTableRow"
            : "shareDescriptionsFileRow",
        ),
        projectText: datasetProject,
        sharedText: resolvedOutput.dataset.shared_description,
      });
    }
    for (const [colName, projectText] of Object.entries(descriptions)) {
      if (!projectText) continue;
      const sourceColumn = resolvedOutput.all_passthrough
        ? colName
        : resolvedOutput.passthrough_columns[colName];
      if (!sourceColumn) continue;
      items.push({
        id: `col:${colName}`,
        target: "column",
        outputColumn: colName,
        sourceColumn,
        label: colName,
        projectText,
        sharedText: resolvedOutput.columns[colName]?.shared_description || "",
      });
    }
    return items;
  }, [resolvedOutput, documentation?.datasets, key, descriptions, t]);

  const datasetShared: SharedEditContext | undefined = resolvedOutput
    ? {
        resource: resolvedOutput.resource,
        resolved: resolvedOutput.dataset,
        projectName,
        onSaveShared:
          canEdit && resolvedOutput.resource.can_edit_shared
            ? async (text: string) => {
                await saveSharedDescriptions(
                  worktree,
                  resolvedOutput.resource,
                  [{ target: "resource", column: "", description: text }],
                );
                if (documentation?.datasets?.[key]) {
                  await onSaveDocumentation((docs) => {
                    delete docs.datasets?.[key];
                  });
                }
                refreshResolved();
              }
            : undefined,
        onUseShared: canEdit
          ? async () => {
              await onSaveDocumentation((docs) => {
                delete docs.datasets?.[key];
              });
              refreshResolved();
            }
          : undefined,
      }
    : undefined;

  const handleSaveSharedColumn = useCallback(
    async (sourceColumn: string, outputColumn: string, text: string) => {
      if (!resolvedOutput) return;
      await saveSharedDescriptions(worktree, resolvedOutput.resource, [
        { target: "column", column: sourceColumn, description: text },
      ]);
      if (descriptions[outputColumn]) {
        await onSaveDocumentation((docs) => {
          delete docs.columns?.[key]?.[outputColumn];
        });
      }
      refreshResolved();
    },
    [
      resolvedOutput,
      worktree,
      descriptions,
      onSaveDocumentation,
      key,
      refreshResolved,
    ],
  );

  const handleUseSharedColumn = useCallback(
    async (outputColumn: string) => {
      await onSaveDocumentation((docs) => {
        delete docs.columns?.[key]?.[outputColumn];
      });
      refreshResolved();
    },
    [onSaveDocumentation, key, refreshResolved],
  );

  const linkOrigin = useCallback(
    (node: string, name: string) => (
      <Link to={worktreeUrl(worktree, "flow", environment, { node })}>
        {name}
      </Link>
    ),
    [worktree, environment],
  );

  const resource = resolvedOutput?.resource;
  const BannerIcon = resource?.kind === "file" ? Folder : Database;

  return (
    <div className="results-columns">
      <div className="results-toolbar">
        <div className="dataset-description">
          <span className="muted small">{t("datasetLabel")}</span>
          <DatasetDescription
            key={key}
            output={key}
            value={documentation?.datasets?.[key] || ""}
            shared={datasetShared}
            onSave={canEdit ? onSaveDocumentation : undefined}
          />
        </div>
        <ColumnFilter filter={filter} />
        {filter.items.length > COLUMNS_PAGE_SIZE && (
          <Pager
            offset={pageOffset}
            total={filter.items.length}
            pageSize={COLUMNS_PAGE_SIZE}
            onOffset={(offset) => setPage({ scope: pageScope, offset })}
            className="row small muted"
          />
        )}
        {schema && (
          <span
            className={`schema-chip ${changes ? "changed" : ""}`}
            title={
              changes
                ? [
                    ...schema.added.map((name) => `+ ${name}`),
                    ...schema.removed.map((name) => `− ${name}`),
                    ...schema.retyped.map(
                      (item) => `${item.name}: ${item.before} → ${item.after}`,
                    ),
                  ].join("\n")
                : undefined
            }
          >
            {changes ? (
              <GitCompareArrows size={12} aria-hidden="true" />
            ) : (
              <CircleCheck size={12} aria-hidden="true" />
            )}
            {changes
              ? t("schemaChanges")
                  .replace("{added}", String(schema.added.length))
                  .replace("{removed}", String(schema.removed.length))
                  .replace("{retyped}", String(schema.retyped.length))
              : t("sameColumns")}
          </span>
        )}
        {statistics ? (
          <span className="muted small statistics-note">
            <BarChart3 size={12} aria-hidden="true" />
            {t("statisticsComputed")
              .replace("{count}", statistics.count.toLocaleString())
              .replace("{time}", clock(statistics.computed))
              .replace("{duration}", seconds(statistics.duration))}
          </span>
        ) : compute.pending ? (
          <>
            <span className="muted small">
              <Loader2 size={12} className="spin" aria-hidden="true" />{" "}
              {t("computingStatistics")}
            </span>
            <button
              className="button secondary small"
              onClick={() => {
                controller.current?.abort();
                void api(endpoint, { method: "DELETE" }).catch(() => undefined);
              }}
            >
              {t("cancel")}
            </button>
          </>
        ) : (
          dataset && (
            <button
              className="button secondary small"
              title={t("computeStatisticsHint")}
              onClick={() =>
                compute.run(async () => {
                  controller.current = new AbortController();
                  try {
                    const result = await api<ResultStatistics>(endpoint, {
                      method: "POST",
                      signal: controller.current.signal,
                    });
                    loaded.setData(result);
                  } catch (error) {
                    if ((error as Error).name === "AbortError") return;
                    throw error;
                  }
                })
              }
            >
              <BarChart3 size={13} aria-hidden="true" />
              {t("computeStatistics")}
            </button>
          )
        )}
      </div>
      {resource && (
        <div className="shared-table-banner">
          <BannerIcon size={13} aria-hidden="true" />
          <span>
            {t(
              resource.kind === "table"
                ? "descriptionsFollowTable"
                : "descriptionsFollowFile",
            )}
          </span>
          <b>{resource.connection_name}</b>
          <span className="sep" aria-hidden="true">
            ›
          </span>
          <span>{resourceDisplayName(resource)}</span>
          {resource.project_count !== undefined &&
            resource.project_count > 0 && (
              <>
                <span className="sep" aria-hidden="true">
                  ·
                </span>
                <span>
                  {countLabel(
                    t,
                    resource.project_count,
                    "readByProjectOne",
                    "readByProjects",
                  )}
                </span>
              </>
            )}
          <span className="spacer" />
          {canEdit && resource.can_edit_shared && shareableItems.length > 0 && (
            <button
              type="button"
              className="text-button shared-banner-action"
              onClick={() => setShareOpen(true)}
            >
              <Share2 size={12} aria-hidden="true" />
              {t("shareProjectDescriptions").replace(
                "{count}",
                String(shareableItems.length),
              )}
            </button>
          )}
        </div>
      )}
      {(compute.error || loaded.error) && (
        <div className="inline-error" role="alert">
          {compute.error || loaded.error}
        </div>
      )}
      {!dataset && (
        <p className="muted small results-note">{t("columnsWithoutResult")}</p>
      )}
      <div className="data-scroll">
        <table className="columns-table">
          <thead>
            <tr>
              <th>#</th>
              <th>{t("column")}</th>
              <th>{t("columnType")}</th>
              {statistics && (
                <>
                  <th className="number">{t("nulls")}</th>
                  <th className="number">{t("distinct")}</th>
                  <th>{t("range")}</th>
                  <th>{t("distribution")}</th>
                </>
              )}
              <th>{t("description")}</th>
            </tr>
          </thead>
          <tbody>
            {visibleItems.map(({ column, index }) => {
              const sourceColumn = resolvedOutput
                ? resolvedOutput.all_passthrough
                  ? column.name
                  : resolvedOutput.passthrough_columns[column.name]
                : undefined;
              const resolvedCol = resolvedOutput?.columns?.[column.name];
              const colInherited =
                resolvedOutput && sourceColumn
                  ? undefined
                  : inheritedDescription(
                      snapshot,
                      column.name,
                      inherited?.[column.name],
                      t,
                    );
              return (
                <ColumnRow
                  key={column.name}
                  index={index}
                  column={column}
                  outputKey={key}
                  hasDataset={Boolean(dataset)}
                  canEdit={canEdit}
                  projectName={projectName}
                  description={descriptions[column.name] || ""}
                  resource={sourceColumn ? resolvedOutput?.resource : undefined}
                  sourceColumn={sourceColumn}
                  resolvedCol={resolvedCol}
                  inherited={colInherited}
                  statistics={statistics?.columns[column.name]}
                  showStatistics={Boolean(statistics)}
                  onColumn={onColumn}
                  onLineage={onLineage}
                  linkOrigin={linkOrigin}
                  onSaveDocumentation={onSaveDocumentation}
                  onSaveSharedColumn={handleSaveSharedColumn}
                  onUseSharedColumn={handleUseSharedColumn}
                />
              );
            })}
          </tbody>
        </table>
        {!filter.items.length && !!columns.length && (
          <p className="empty-small">{t("noColumnMatches")}</p>
        )}
      </div>
      {shareOpen && resource && (
        <ShareDescriptionsModal
          resource={resource}
          projectName={projectName}
          items={shareableItems}
          onClose={() => setShareOpen(false)}
          onApply={async (sharedEntries, clearProject) => {
            if (sharedEntries.length > 0) {
              await saveSharedDescriptions(worktree, resource, sharedEntries);
            }
            if (clearProject.length > 0) {
              await onSaveDocumentation((docs) => {
                for (const item of clearProject) {
                  if (item.target === "resource") {
                    delete docs.datasets?.[key];
                  } else {
                    delete docs.columns?.[key]?.[item.outputColumn];
                  }
                }
              });
            }
            refreshResolved();
            toast.success(t("shareDescriptionsDone"));
          }}
        />
      )}
    </div>
  );
}

const ColumnRow = memo(function ColumnRow({
  index,
  column,
  outputKey: key,
  hasDataset,
  canEdit,
  projectName,
  description,
  resource,
  sourceColumn,
  resolvedCol,
  inherited,
  statistics,
  showStatistics,
  onColumn,
  onLineage,
  linkOrigin,
  onSaveDocumentation,
  onSaveSharedColumn,
  onUseSharedColumn,
}: {
  index: number;
  column: { name: string; type: string };
  outputKey: string;
  hasDataset: boolean;
  canEdit: boolean;
  projectName: string;
  description: string;
  resource?: SharedResourceInfo;
  sourceColumn?: string;
  resolvedCol?: ResolvedText;
  inherited?: InheritedDescription;
  statistics?: ColumnStatistics;
  showStatistics: boolean;
  onColumn: (column: string) => void;
  onLineage?: (column: string) => void;
  linkOrigin: (node: string, name: string) => ReactNode;
  onSaveDocumentation: SaveDocumentation;
  onSaveSharedColumn: (
    sourceColumn: string,
    outputColumn: string,
    text: string,
  ) => Promise<void>;
  onUseSharedColumn: (outputColumn: string) => Promise<void>;
}) {
  const t = useT();
  const colShared: SharedEditContext | undefined = useMemo(
    () =>
      resource && sourceColumn
        ? {
            resource,
            resolved: resolvedCol || EMPTY_RESOLVED,
            projectName,
            onSaveShared:
              canEdit && resource.can_edit_shared
                ? (text: string) =>
                    onSaveSharedColumn(sourceColumn, column.name, text)
                : undefined,
            onUseShared: canEdit
              ? () => onUseSharedColumn(column.name)
              : undefined,
          }
        : undefined,
    [
      resource,
      sourceColumn,
      resolvedCol,
      projectName,
      canEdit,
      onSaveSharedColumn,
      onUseSharedColumn,
      column.name,
    ],
  );
  return (
    <tr>
      <td className="muted">{index + 1}</td>
      <td>
        {hasDataset ? (
          <button
            className="column-name"
            title={t("showColumn")}
            onClick={() => onColumn(column.name)}
          >
            {column.name}
          </button>
        ) : (
          <strong>{column.name}</strong>
        )}
        {onLineage && (
          <button
            className="text-button column-lineage-button"
            aria-label={`${t("lineage")}: ${column.name}`}
            title={t("lineage")}
            onClick={() => onLineage(column.name)}
          >
            <GitBranch size={13} />
            {t("lineage")}
          </button>
        )}
      </td>
      <td>
        <code className="column-type">{column.type}</code>
      </td>
      {showStatistics && <StatisticCells value={statistics} />}
      <td className="description-cell">
        <ColumnDescription
          value={description}
          output={key}
          column={column.name}
          shared={colShared}
          inherited={colShared ? undefined : inherited}
          linkOrigin={linkOrigin}
          onSave={canEdit ? onSaveDocumentation : undefined}
        />
      </td>
    </tr>
  );
});

function StatisticCells({ value }: { value?: ColumnStatistics }) {
  const t = useT();
  if (!value)
    return (
      <>
        <td />
        <td />
        <td />
        <td />
      </>
    );
  const peak = Math.max(1, ...(value.histogram || []));
  const bounds =
    value.min !== undefined && value.max !== undefined
      ? [value.min, value.max]
      : [];
  const range = bounds.join(" … ");
  const rounded = bounds.map(roundDecimals).join(" … ");
  return (
    <>
      <td className="number">
        {value.nulls === null ? "" : `${value.nulls} %`}
      </td>
      <td className="number">{value.distinct.toLocaleString()}</td>
      {/* Long decimals are rounded; hovering shows the exact bounds. */}
      <td className="range" title={rounded !== range ? range : undefined}>
        {rounded}
      </td>
      <td>
        {/* Numbers and dates keep their distribution; unique text has no top values. */}
        {value.histogram ? (
          <span className="histogram" aria-label={t("distribution")}>
            {value.histogram.map((count, index) => (
              <span
                key={index}
                style={{ height: `${Math.max(8, (count / peak) * 100)}%` }}
                title={String(count)}
              />
            ))}
          </span>
        ) : value.unique ? (
          <span className="muted">{t("uniqueValues")}</span>
        ) : (
          <span className="top-values">
            {(value.top || []).map((item) => (
              <span key={item.value} className="top-value">
                {item.value} <strong>{item.rows.toLocaleString()}</strong>
              </span>
            ))}
          </span>
        )}
      </td>
    </>
  );
}
