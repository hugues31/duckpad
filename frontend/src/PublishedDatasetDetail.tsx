import {
  AlertTriangle,
  ArrowRight,
  BadgeCheck,
  ChevronDown,
  ChevronRight,
  CircleCheck,
  Clock,
  Download,
  ExternalLink,
  FileText,
  Settings2,
  ShieldAlert,
  ShieldCheck,
  Table2,
  Users,
  Workflow,
} from "lucide-react";
import { useRef, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router";
import { ActionMenu } from "./ActionMenu";
import { apiUrl, withQuery } from "./api";
import DataGrid from "./DataGrid";
import { startDownload } from "./ExportDownload";
import { formatValue } from "./graph";
import { countLabel, useLanguage, useT } from "./i18n";
import { worktreeUrl } from "./navigation";
import Pager from "./Pager";
import { failureMessage, problemMessage } from "./problems";
import PublicationDialog from "./PublicationDialog";
import {
  canEditDataset,
  publishedDatasetUrl,
  type PublishedData,
  type PublishedDataset,
} from "./publishedDatasets";
import { useDayTime } from "./relativeTime";
import { toast } from "./toasts";
import TryQuestion from "./TryQuestion";
import type { Column, Json } from "./types";
import { useApiResource } from "./useApiResource";
import { fill } from "./variables";

const PAGE_SIZE = 100;

interface RowPage {
  data: string;
  count: number;
  offset: number;
  columns: Column[];
  rows: { id: number; values: Json[] }[];
}

/**
 * A published dataset for its readers. The server sends the project, its flow
 * and its excluded columns to members only: this page shows what it receives.
 */
export default function PublishedDatasetDetail({
  dataset,
}: {
  dataset: PublishedDataset;
}) {
  const t = useT();
  const [editing, setEditing] = useState(false);
  const [searchParams, setSearchParams] = useSearchParams();
  const { data, project, columns } = dataset;
  const environment =
    dataset.environment?.label ?? dataset.environment_name ?? "";
  const editor = canEditDataset(dataset.role);
  return (
    <section
      className="catalog-detail published-dataset"
      aria-labelledby="published-dataset-title"
    >
      <div className="catalog-detail-header">
        <div className="catalog-breadcrumb">
          <BadgeCheck size={13} aria-hidden="true" />
          <span>{t("publishedDatasets")}</span>
          <ChevronRight size={13} className="sep" aria-hidden="true" />
          <strong>{dataset.name}</strong>
        </div>
        <div className="catalog-title-row">
          <div className="catalog-title-main">
            <h2 id="published-dataset-title">{dataset.name}</h2>
            <span className="published-pill">
              <CircleCheck size={13} aria-hidden="true" />
              {t("published")}
            </span>
          </div>
          <div className="catalog-detail-actions">
            {editor && (
              <button
                type="button"
                className="button secondary small"
                onClick={() => setEditing(true)}
              >
                <Settings2 size={14} aria-hidden="true" />
                {t("publicationSettings")}
              </button>
            )}
            {data && <ExportButton id={dataset.id} />}
            {project && dataset.node && !dataset.output_missing && (
              <Link
                className="button secondary small"
                to={worktreeUrl(
                  project.worktree,
                  "flow",
                  dataset.environment?.id,
                  { node: dataset.node },
                )}
              >
                <ExternalLink size={14} aria-hidden="true" />
                {t("openInFlow")}
              </Link>
            )}
          </div>
        </div>
        <div className="catalog-resource-description">
          <p className={dataset.description ? undefined : "muted"}>
            {dataset.description || t("catalogNoDescription")}
          </p>
        </div>
        <Summary dataset={dataset} environment={environment} />
      </div>
      <Notices dataset={dataset} environment={environment} />
      <div className={data ? "published-body" : undefined}>
        <div className="published-main">
          {!!dataset.measures.length && (
            <Measures measures={dataset.measures} />
          )}
          {data && (
            <>
              <div className="published-section">
                <h3>
                  {t("results_columns")} <span>{columns.length}</span>
                </h3>
                <div className="published-box">
                  <table className="published-columns">
                    <thead className="sr-only">
                      <tr>
                        <th scope="col">{t("column")}</th>
                        <th scope="col">{t("columnType")}</th>
                        <th scope="col">{t("description")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {columns.map((column) => (
                        <tr key={column.name}>
                          <th scope="row">{column.name}</th>
                          <td>
                            <code>{column.type}</code>
                          </td>
                          <td>
                            {column.description}{" "}
                            <LeadsTo dataset={dataset} column={column.name} />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
              <DataPreview key={data.id} id={dataset.id} data={data} />
              <LastUpdate dataset={dataset} data={data} />
            </>
          )}
        </div>
        {data && (
          <TryQuestion
            dataset={dataset}
            environment={environment}
            opened={searchParams.get("question")}
          />
        )}
      </div>
      {editing && project && (
        <PublicationDialog
          output={{
            worktree: project.worktree,
            project: project.id,
            node: dataset.node!,
            port: dataset.port!,
          }}
          label={dataset.name}
          onClose={() => setEditing(false)}
          onUnpublished={() =>
            setSearchParams(
              (current) => {
                const next = new URLSearchParams(current);
                next.delete("dataset");
                next.delete("question");
                return next;
              },
              { replace: true },
            )
          }
        />
      )}
    </section>
  );
}

/** What everyone computes the same way on the dataset. */
function Measures({ measures }: { measures: PublishedDataset["measures"] }) {
  const t = useT();
  return (
    <div className="published-section">
      <h3>
        {t("semanticsMeasures")} <span>{measures.length}</span>
      </h3>
      <div className="published-box">
        <table className="semantics-table">
          <thead>
            <tr>
              <th scope="col">{t("name")}</th>
              <th scope="col">{t("semanticsFormula")}</th>
              <th scope="col">{t("semanticsMeaning")}</th>
            </tr>
          </thead>
          <tbody>
            {measures.map((measure) => (
              <tr key={measure.name}>
                <th scope="row">{measure.name}</th>
                <td>
                  <code>{measure.formula}</code>
                </td>
                <td>{measure.description}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** The datasets that a column leads to. */
function LeadsTo({
  dataset,
  column,
}: {
  dataset: PublishedDataset;
  column: string;
}) {
  const t = useT();
  return dataset.relationships
    .filter(({ columns }) => Object.hasOwn(columns, column))
    .map((relationship) => (
      <span className="published-relationship" key={relationship.name}>
        <ArrowRight size={12} aria-hidden="true" />
        <Link
          to={publishedDatasetUrl(relationship.dataset)}
          aria-label={fill(t("datasetLeadsTo"), {
            dataset: relationship.dataset_name,
          })}
        >
          {relationship.dataset_name}
        </Link>
      </span>
    ));
}

/** Where the data comes from, how fresh it is and whether its tests pass, on one line. */
function Summary({
  dataset,
  environment,
}: {
  dataset: PublishedDataset;
  environment: string;
}) {
  const t = useT();
  const dayTime = useDayTime();
  const { data, project, columns } = dataset;
  const passed = data?.tests.filter((test) => test.status === "ok").length ?? 0;
  const allPass = passed === data?.tests.length;
  return (
    <div className="catalog-meta-row">
      <span className="catalog-meta-item">
        <Workflow size={13} aria-hidden="true" />
        {[project?.name, data?.tag ?? data?.branch, environment]
          .filter(Boolean)
          .join(" · ")}
      </span>
      {data && (
        <span className="catalog-meta-item good">
          <Clock size={13} aria-hidden="true" />
          {fill(t("datasetUpdated"), { when: dayTime(data.updated) })}
        </span>
      )}
      {!!data?.tests.length && (
        <span className={`catalog-meta-item ${allPass ? "good" : "warn"}`}>
          {allPass ? (
            <ShieldCheck size={13} aria-hidden="true" />
          ) : (
            <ShieldAlert size={13} aria-hidden="true" />
          )}
          {fill(t("datasetTests"), {
            passed: passed.toLocaleString(),
            total: data.tests.length.toLocaleString(),
          })}
        </span>
      )}
      {data && (
        <span className="catalog-meta-item">
          <Table2 size={13} aria-hidden="true" />
          {countLabel(t, data.count, "rowCountOne", "rowCountMany")} ·{" "}
          {countLabel(t, columns.length, "logColumnsOne", "logColumns")}
        </span>
      )}
      {project && (
        <span className="catalog-meta-item">
          <Users size={13} aria-hidden="true" />
          {t(
            dataset.access === "everyone" ? "accessEveryone" : "accessMembers",
          )}
        </span>
      )}
    </div>
  );
}

/** What a reader must know before trusting the data, then what a member can fix. */
function Notices({
  dataset,
  environment,
}: {
  dataset: PublishedDataset;
  environment: string;
}) {
  const t = useT();
  const dayTime = useDayTime();
  const { data, failure } = dataset;
  const added = dataset.new_columns ?? [];
  const expected = dataset.expected_columns ?? [];
  const notices: { key: string; text: ReactNode }[] = [];
  if (!data)
    notices.push({
      key: "waiting",
      text: environment
        ? fill(t("datasetWaiting"), { environment })
        : t("catalogNoEnvironmentTitle"),
    });
  if (failure)
    notices.push({
      key: "failure",
      text: (
        <>
          {fill(t(data ? "datasetUpdateFailed" : "datasetCopyFailed"), {
            when: dayTime(failure.at),
          })}
          {failure.error && <> {failureMessage(t, failure)}</>}
        </>
      ),
    });
  if (dataset.output_missing)
    notices.push({ key: "missing", text: t("datasetOutputMissing") });
  if (added.length)
    notices.push({
      key: "added",
      text: (
        <>
          {t(added.length === 1 ? "datasetNewColumn" : "datasetNewColumns")}{" "}
          <code>{added.join(", ")}</code>
        </>
      ),
    });
  if (expected.length)
    notices.push({
      key: "expected",
      text: (
        <>
          {t("datasetExpectedColumns")} <code>{expected.join(", ")}</code>
        </>
      ),
    });
  if (!notices.length) return null;
  return (
    <div className="published-notices">
      {notices.map(({ key, text }) => (
        <div className="notice warning" role="status" key={key}>
          <AlertTriangle size={15} aria-hidden="true" />
          <p>{text}</p>
        </div>
      ))}
    </div>
  );
}

function DataPreview({ id, data }: { id: string; data: PublishedData }) {
  const t = useT();
  const [offset, setOffset] = useState(0);
  // The page on screen stays until the next one arrives.
  const [shown, setShown] = useState<RowPage | null>(null);
  const page = useApiResource<RowPage>(
    withQuery(`/published-datasets/${id}/rows`, { offset, limit: PAGE_SIZE }),
  );
  if (page.data && page.data !== shown) setShown(page.data);
  const current = page.data ?? shown;
  return (
    <div className="published-section">
      <h3>{t("results_data")}</h3>
      {page.error && (
        <p className="notice error" role="alert">
          {page.error}
        </p>
      )}
      {current ? (
        <div className="published-box published-data" aria-busy={page.pending}>
          <DataGrid
            columns={current.columns}
            rows={current.rows}
            offset={current.offset}
            label={t("results_data")}
          />
          <div className="preview-footer">
            <span />
            <Pager
              offset={offset}
              total={data.count}
              pageSize={PAGE_SIZE}
              onOffset={setOffset}
            />
          </div>
        </div>
      ) : (
        !page.error && (
          <p className="muted" role="status">
            {t("loading")}
          </p>
        )
      )}
    </div>
  );
}

/** The run behind the copy: its version, its Job, the values it was launched with, its tests. */
function LastUpdate({
  dataset,
  data,
}: {
  dataset: PublishedDataset;
  data: PublishedData;
}) {
  const t = useT();
  const language = useLanguage();
  const { project } = dataset;
  const values = Object.entries(data.launch_values);
  const run = <code>{data.run}</code>;
  return (
    <div className="published-section">
      <h3>{t("datasetLastUpdate")}</h3>
      <dl className="published-origin">
        <div>
          <dt>{t("datasetRun")}</dt>
          <dd>
            {/* The history of a branch lists its own runs, not those of Jobs. */}
            {project && !data.job ? (
              <Link
                to={worktreeUrl(
                  project.worktree,
                  "history",
                  dataset.environment?.id,
                  { run: data.run },
                )}
              >
                {run}
              </Link>
            ) : (
              run
            )}
            <small>{new Date(data.updated).toLocaleString(language)}</small>
          </dd>
        </div>
        <div>
          <dt>{t("datasetVersion")}</dt>
          <dd>
            {data.tag ?? data.branch} <code>{data.commit.slice(0, 8)}</code>
          </dd>
        </div>
        {data.job && (
          <div>
            <dt>{t("job")}</dt>
            <dd>{data.job.name}</dd>
          </div>
        )}
        {!!values.length && (
          <div>
            <dt>{t("datasetLaunchValues")}</dt>
            <dd>
              {values.map(([name, value]) => (
                <span key={name} className="published-value">
                  <code>{name}</code> = {formatValue(value)}
                </span>
              ))}
            </dd>
          </div>
        )}
        {!!data.tests.length && (
          <div>
            <dt>{t("results_tests")}</dt>
            <dd>
              <ul>
                {data.tests.map((test) => {
                  const passed = test.status === "ok";
                  const Icon = passed ? CircleCheck : AlertTriangle;
                  return (
                    <li key={test.name} className={passed ? "good" : "warn"}>
                      <Icon size={13} aria-hidden="true" />
                      <code>{test.name}</code>
                      <span className="sr-only">
                        {t(passed ? "testOK" : "messageWarning")}
                      </span>
                    </li>
                  );
                })}
              </ul>
            </dd>
          </div>
        )}
      </dl>
    </div>
  );
}

function ExportButton({ id }: { id: string }) {
  const t = useT();
  const trigger = useRef<HTMLButtonElement>(null);
  const [position, setPosition] = useState<{ x: number; y: number } | null>(
    null,
  );
  const download = (format: "csv" | "parquet") =>
    startDownload(
      apiUrl(withQuery(`/published-datasets/${id}/export`, { format })),
      (body) => {
        // A refused export answers with JSON instead of a file.
        try {
          const { error, detail } = JSON.parse(body);
          toast.error(new Error(problemMessage(t, error, detail)));
        } catch {
          toast.error(new Error(t("datasetExportFailed")));
        }
      },
    );
  return (
    <>
      <button
        ref={trigger}
        type="button"
        className="button secondary small"
        aria-haspopup="menu"
        aria-expanded={!!position}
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
            {
              id: "csv",
              icon: FileText,
              label: "CSV",
              run: () => download("csv"),
            },
            {
              id: "parquet",
              icon: Table2,
              label: "Parquet",
              hint: t("datasetExportParquetHint"),
              run: () => download("parquet"),
            },
          ]}
        />
      )}
    </>
  );
}
