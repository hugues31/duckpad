import {
  AlertTriangle,
  Check as CheckIcon,
  CircleCheck,
  Trash2,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import { useNavigate } from "react-router";
import { api, send, withQuery } from "./api";
import ColumnChecklist from "./ColumnChecklist";
import { countLabel, useLanguage, useT } from "./i18n";
import { ConfirmModal, Modal, ModalForm } from "./modals";
import { displayNodeName } from "./nodeNames";
import {
  datasetIdentifier,
  notifyPublishedDatasetsChanged,
  publishedDatasetUrl,
  readiness,
  type DatasetAccess,
  type PublicationProposal,
  type PublishedDataset,
} from "./publishedDatasets";
import { translatedError } from "./problems";
import { useDayTime } from "./relativeTime";
import { toast } from "./toasts";
import { useApiResource } from "./useApiResource";
import { fill } from "./variables";

interface Output {
  /** The working branch it is seen from: the main branch is the one published. */
  worktree: string;
  project: string;
  node: string;
  port: string;
}

const sameNames = (left: string[], right: string[]) =>
  left.length === right.length && left.every((name) => right.includes(name));

/** Publish an output, or change how it is published once it is. */
export default function PublicationDialog({
  output,
  label,
  onReview,
  onClose,
  onUnpublished,
}: {
  output: Output;
  /** The name of the output, proposed for the dataset. */
  label: string;
  /** Show the suggested measures once the dataset is published, when a view can. */
  onReview?: () => void;
  onClose: () => void;
  /** Leave a page that shows the dataset, which no longer exists. */
  onUnpublished?: () => void;
}) {
  const t = useT();
  const proposal = useApiResource<PublicationProposal>(
    withQuery(`/worktrees/${encodeURIComponent(output.worktree)}/publication`, {
      node: output.node,
      port: output.port,
    }),
  );
  const { data } = proposal;
  const title = fill(t(data?.dataset ? "publicationOf" : "publishNamed"), {
    name: data?.dataset?.name ?? label,
  });
  if (!data || (data.refused && !data.dataset))
    return (
      <Modal title={title} onClose={onClose}>
        <div className="modal-content">
          {proposal.error ? (
            <p className="notice error" role="alert">
              {proposal.error}
            </p>
          ) : !data ? (
            <p role="status">{t("loading")}</p>
          ) : (
            <Refusal refused={data.refused!} />
          )}
        </div>
        <footer>
          <button type="button" className="button secondary" onClick={onClose}>
            {t("close")}
          </button>
        </footer>
      </Modal>
    );
  return (
    <PublicationForm
      title={title}
      output={output}
      label={label}
      proposal={data}
      onReview={onReview}
      onClose={onClose}
      onUnpublished={onUnpublished}
    />
  );
}

/** Why this output cannot be published, and what to do instead. */
function Refusal({
  refused,
}: {
  refused: NonNullable<PublicationProposal["refused"]>;
}) {
  const t = useT();
  if (refused.code === "published_output_unmerged")
    return <p>{t("publishUnmerged")}</p>;
  const names = refused.collectors.map((collector) =>
    displayNodeName(collector.name, collector.node, t),
  );
  return (
    <>
      <p>{t("publishPartitioned")}</p>
      <p>
        {names.length ? t("publishCollector") : t("publishNoCollector")}{" "}
        <strong>{names.join(", ")}</strong>
      </p>
    </>
  );
}

function PublicationForm({
  title,
  output,
  label,
  proposal,
  onReview,
  onClose,
  onUnpublished,
}: {
  title: string;
  output: Output;
  label: string;
  proposal: PublicationProposal;
  onReview?: () => void;
  onClose: () => void;
  onUnpublished?: () => void;
}) {
  const t = useT();
  const navigate = useNavigate();
  const { dataset, columns = [], environment } = proposal;
  const [name, setName] = useState(dataset?.name ?? label);
  const [description, setDescription] = useState(proposal.description ?? "");
  const [access, setAccess] = useState<DatasetAccess>(
    dataset?.access ?? "members",
  );
  const [shown, setShown] = useState(
    () => dataset?.shown ?? columns.map((column) => column.name),
  );
  const [unpublishing, setUnpublishing] = useState(false);
  const [reviewing, setReviewing] = useState(false);
  const identifier = dataset?.id ?? datasetIdentifier(name);
  // The columns of an output that left the main branch are unknown: only its access changes.
  const known = !proposal.refused;

  async function submit() {
    const choice = {
      shown: columns.map((c) => c.name).filter((c) => shown.includes(c)),
      hidden: columns.map((c) => c.name).filter((c) => !shown.includes(c)),
    };
    // Changing columns can wait for a run that writes the copy; a name or an access never does.
    const chosen =
      known &&
      !(
        dataset &&
        sameNames(choice.shown, dataset.shown) &&
        sameNames(choice.hidden, dataset.hidden)
      );
    let saved: PublishedDataset;
    try {
      saved = await (dataset
        ? api<PublishedDataset>(
            `/published-datasets/${dataset.id}`,
            send(
              {
                revision: dataset.revision,
                name: name.trim(),
                access,
                ...(chosen ? choice : {}),
              },
              "PATCH",
            ),
          )
        : api<PublishedDataset>(
            `/projects/${encodeURIComponent(output.project)}/published-datasets`,
            send({
              id: identifier,
              name: name.trim(),
              node: output.node,
              port: output.port,
              access,
              description: description.trim(),
              ...choice,
            }),
          ));
    } catch (error) {
      throw translatedError(t, error);
    }
    notifyPublishedDatasetsChanged();
    if (dataset) return;
    if (reviewing) onReview?.();
    toast.success(fill(t("datasetPublished"), { name: saved.name }), {
      description: saved.data
        ? undefined
        : environment
          ? fill(t("datasetWaiting"), { environment: environment.label })
          : t("catalogNoEnvironmentTitle"),
      action: {
        label: t("openInCatalog"),
        run: () => void navigate(publishedDatasetUrl(saved.id)),
      },
    });
  }

  if (unpublishing && dataset)
    return (
      <UnpublishDialog
        id={dataset.id}
        name={dataset.name}
        onClose={() => setUnpublishing(false)}
        onDone={() => {
          onClose();
          onUnpublished?.();
        }}
      />
    );
  return (
    <ModalForm
      title={title}
      className="publication-form"
      submitLabel={t(dataset ? "save" : "publish")}
      disabled={!name.trim() || !identifier || (known && !shown.length)}
      onSubmit={submit}
      onClose={onClose}
      actions={
        dataset && (
          <button
            type="button"
            className="button secondary danger publication-remove"
            onClick={() => setUnpublishing(true)}
          >
            <Trash2 size={14} aria-hidden="true" />
            {t("unpublish")}
          </button>
        )
      }
    >
      {!dataset && <p>{t("publishIntro")}</p>}
      {environment ? (
        <p>{fill(t("publishUpdates"), { environment: environment.label })}</p>
      ) : (
        <p className="notice warning">{t("publishNoEnvironment")}</p>
      )}
      {proposal.refused && (
        <div className="notice warning">
          <Refusal refused={proposal.refused} />
        </div>
      )}
      <div className="publication-fields">
        <label className="field">
          <span>{t("name")}</span>
          <input
            required
            data-autofocus
            maxLength={120}
            value={name}
            aria-describedby="publication-identifier"
            onChange={(event) => setName(event.target.value)}
          />
          <small id="publication-identifier" className="muted">
            {identifier ? (
              <>
                {t("publishIdentifier")} <code>{identifier}</code>
                {!dataset && <> · {t("publishIdentifierPermanent")}</>}
              </>
            ) : (
              t("publishIdentifierMissing")
            )}
          </small>
        </label>
        <label className="field">
          <span>{t("publishAccess")}</span>
          <select
            value={access}
            aria-describedby="publication-access"
            onChange={(event) => setAccess(event.target.value as DatasetAccess)}
          >
            <option value="members">{t("accessMembers")}</option>
            <option
              value="everyone"
              disabled={!proposal.can_open && dataset?.access !== "everyone"}
            >
              {t("accessEveryone")}
            </option>
          </select>
          <small id="publication-access" className="muted">
            {t(
              access === "everyone"
                ? "accessEveryoneHint"
                : proposal.can_open
                  ? "accessMembersHint"
                  : "accessAdminHint",
            )}
          </small>
        </label>
      </div>
      {!dataset && (
        <label className="field">
          <span>{t("description")}</span>
          <textarea
            rows={3}
            maxLength={10_000}
            value={description}
            onChange={(event) => setDescription(event.target.value)}
          />
        </label>
      )}
      {known &&
        (columns.length ? (
          <div className="publication-columns">
            <ColumnChecklist
              legend={t("results_columns")}
              columns={columns}
              value={shown}
              onChange={setShown}
            />
            <small className="muted">{t("publishColumnsHint")}</small>
          </div>
        ) : (
          <p className="notice warning">
            {t("error_published_columns_unknown")}
          </p>
        ))}
      {!dataset && known && (
        <Checklist
          proposal={proposal}
          description={description}
          shown={shown}
          reviewing={reviewing}
          onReviewing={onReview && setReviewing}
        />
      )}
    </ModalForm>
  );
}

/** What is ready for readers who cannot ask the author. Nothing here blocks a publication. */
function Checklist({
  proposal,
  description,
  shown,
  reviewing,
  onReviewing,
}: {
  proposal: PublicationProposal;
  description: string;
  shown: string[];
  /** Whether the suggested measures open once the dataset is published. */
  reviewing: boolean;
  onReviewing?: (reviewing: boolean) => void;
}) {
  const t = useT();
  const language = useLanguage();
  const dayTime = useDayTime();
  const { last_run: run, environment } = proposal;
  const ready = readiness(proposal.columns ?? [], shown, proposal.key);
  const succeeded = run?.status === "success";
  const names = new Intl.ListFormat(language).format(
    ready.sources.map((source) => source.name),
  );
  const inherited = ready.sources.reduce((sum, { count }) => sum + count, 0);
  const environmentName = environment?.label ?? "";
  const { measures = 0, suggested = 0, nodes = [] } = proposal.semantics ?? {};
  const suggesting = new Intl.ListFormat(language).format(
    nodes.map(({ node, name }) => displayNodeName(name, node, t)),
  );
  return (
    <section
      className="publication-checks"
      aria-labelledby="publication-checks-title"
    >
      <h3 id="publication-checks-title">{t("publishReady")}</h3>
      <ul>
        <Check done={!!description.trim()}>
          {t(
            description.trim()
              ? "publishHasDescription"
              : "publishLacksDescription",
          )}
        </Check>
        <Check
          done={ready.total > 0 && ready.described === ready.total}
          detail={
            inherited > 0 &&
            fill(t("publishDescribedBy"), {
              count: inherited.toLocaleString(),
              connection: names,
            })
          }
        >
          {fill(t("publishDescribed"), {
            described: ready.described.toLocaleString(),
            total: ready.total.toLocaleString(),
          })}
        </Check>
        <Check
          done={!!ready.key}
          detail={
            ready.key && fill(t("publishKeyTest"), { test: ready.key.test })
          }
        >
          {ready.key ? (
            <>
              {t("publishRowPer")} <code>{ready.key.columns.join(", ")}</code>
            </>
          ) : (
            t("publishNoKey")
          )}
        </Check>
        <Check
          done={succeeded}
          detail={
            run?.finished &&
            [
              dayTime(run.finished),
              run.count !== null &&
                countLabel(t, run.count, "rowCountOne", "rowCountMany"),
            ]
              .filter(Boolean)
              .join(", ")
          }
        >
          {fill(
            t(
              !run
                ? "publishNoRun"
                : succeeded
                  ? "publishRunSucceeded"
                  : "publishRunFailed",
            ),
            { environment: environmentName },
          )}
        </Check>
        <Check
          done={measures > 0}
          detail={
            suggested > 0 && (
              <>
                {suggesting
                  ? fill(t("publishSuggestedFrom"), {
                      count: suggested.toLocaleString(),
                      nodes: suggesting,
                    })
                  : fill(t("publishSuggested"), {
                      count: suggested.toLocaleString(),
                    })}
                {onReviewing && (
                  <button
                    type="button"
                    className="text-button"
                    aria-pressed={reviewing}
                    onClick={() => onReviewing(!reviewing)}
                  >
                    {reviewing && <CheckIcon size={12} aria-hidden="true" />}
                    {t("publishReview")}
                  </button>
                )}
              </>
            )
          }
        >
          {measures
            ? countLabel(t, measures, "publishMeasuresOne", "publishMeasures")
            : t("publishNoMeasure")}
        </Check>
      </ul>
    </section>
  );
}

function Check({
  done,
  detail,
  children,
}: {
  done: boolean;
  detail?: ReactNode;
  children: ReactNode;
}) {
  const t = useT();
  const Icon = done ? CircleCheck : AlertTriangle;
  return (
    <li className={done ? "done" : "todo"}>
      <Icon size={16} aria-hidden="true" />
      <span>
        <span className="sr-only">{t(done ? "checkDone" : "checkTodo")} </span>
        {children}
        {detail && <small> · {detail}</small>}
      </span>
    </li>
  );
}

function UnpublishDialog({
  id,
  name,
  onClose,
  onDone,
}: {
  id: string;
  name: string;
  onClose: () => void;
  onDone: () => void;
}) {
  const t = useT();
  const [done, setDone] = useState(false);
  return (
    <ConfirmModal
      title={fill(t("unpublishNamed"), { name })}
      confirmLabel={t("unpublish")}
      onConfirm={async () => {
        await api(`/published-datasets/${id}`, { method: "DELETE" }).catch(
          (error: unknown) => {
            throw translatedError(t, error);
          },
        );
        setDone(true);
        notifyPublishedDatasetsChanged();
        toast.success(fill(t("datasetUnpublished"), { name }));
        onDone();
      }}
      onClose={() => {
        if (!done) onClose();
      }}
    >
      <p>{t("unpublishHint")}</p>
    </ConfirmModal>
  );
}
