import {
  ArrowRight,
  ExternalLink,
  GitBranch,
  History,
  Tag,
} from "lucide-react";
import { useMemo, useState } from "react";
import { useNavigate } from "react-router";
import { api, send, withQuery } from "./api";
import ComparisonChanges, { changeSummary } from "./ComparisonChanges";
import {
  changeCounts,
  displayStatus,
  listedChanges,
  type ComparedReport,
} from "./comparisonModel";
import { compareUrl } from "./comparisonRoute";
import type { Branch, GitTag } from "./gitTypes";
import { useT } from "./i18n";
import { jobSlug } from "./jobs";
import { Job, Review, version } from "./jobTypes";
import JobScopeField, { type ScopeMode } from "./JobScopeField";
import JobVersionFields from "./JobVersionFields";
import { ModalForm } from "./modals";
import type { NodeNames } from "./nodeNames";
import { PageLoading } from "./pages/PageStates";
import Select from "./Select";
import { useWorkspace } from "./shell";
import type { Project } from "./types";
import { useApiResource } from "./useApiResource";

export function JobForm({
  project,
  job,
  onClose,
  onSaved,
}: {
  project: Project;
  job: Job | null;
  onClose: () => void;
  onSaved: (job: Job) => Promise<void>;
}) {
  const t = useT();
  const workspace = useWorkspace();
  const [targetKind, setKind] = useState<"tag" | "branch" | null>(null);
  const [chosenRef, setRef] = useState<string | null>(null);
  const [name, setName] = useState(job?.name || "");
  const [slug, setSlug] = useState<string | null>(null);
  const [scopeMode, setScopeMode] = useState<ScopeMode>(
    job?.scope ? "node" : "project",
  );
  const [scope, setScope] = useState(job?.scope || "");
  const tags = useApiResource<GitTag[]>(`/worktrees/${project.main}/git/tags`);
  const branches = useApiResource<Branch[]>(
    `/worktrees/${project.main}/git/branches`,
  );
  const kind = targetKind ?? (tags.data?.length ? "tag" : "branch");
  // Without tags, the Job targets the main branch until another is chosen.
  const ref =
    chosenRef ??
    (tags.data && kind === "branch"
      ? workspace.worktrees.find((item) => item.id === project.main)?.branch ||
        ""
      : "");
  const nodes = useApiResource<NodeNames>(
    job
      ? `/jobs/${job.slug}/nodes`
      : ref
        ? withQuery(`/projects/${project.id}/job-nodes`, { kind, ref })
        : null,
  );
  const scopeValid =
    scopeMode === "project" || (!!scope && !!nodes.data?.[scope]);
  return (
    <ModalForm
      title={t(job ? "editJob" : "newJob")}
      onClose={onClose}
      submitLabel={t(job ? "save" : "create")}
      disabled={
        nodes.pending ||
        !scopeValid ||
        (!job && (!ref || tags.pending || branches.pending))
      }
      onSubmit={async (form) => {
        const data = new FormData(form);
        const fields = {
          name: data.get("name"),
          description: data.get("description"),
          environment: data.get("environment"),
          scope: scopeMode === "node" ? scope : null,
        };

        const saved = await api<Job>(
          job ? `/jobs/${job.slug}` : `/projects/${project.id}/jobs`,
          send(
            job
              ? { ...fields, revision: job.revision }
              : {
                  ...fields,
                  slug: data.get("slug"),
                  target: { kind, ref },
                },
            job ? "PATCH" : "POST",
          ),
        );
        await onSaved(saved);
      }}
    >
      <label className="field">
        <span>{t("name")}</span>
        <input
          name="name"
          required
          maxLength={120}
          autoFocus
          value={name}
          onChange={(event) => setName(event.target.value)}
        />
      </label>
      {!job && (
        <label className="field">
          <span>{t("jobSlug")}</span>
          <input
            name="slug"
            aria-label={t("jobSlug")}
            aria-describedby="job-slug-help"
            required
            maxLength={80}
            pattern="[a-z0-9]+(-[a-z0-9]+)*"
            value={slug ?? jobSlug(name)}
            onChange={(event) => setSlug(event.target.value)}
          />
          <small className="muted" id="job-slug-help">
            {t("jobSlugHint")}
          </small>
        </label>
      )}
      <label className="field">
        <span>{t("jobDescription")}</span>
        <textarea
          name="description"
          maxLength={2000}
          defaultValue={job?.description}
        />
      </label>
      <label className="field">
        <span>{t("environment")}</span>
        <Select
          aria-label={t("environment")}
          name="environment"
          defaultValue={job?.environment || "dev"}
        >
          {workspace.catalog.environment_details.map((env) => (
            <option key={env.id} value={env.id}>
              {env.label}
            </option>
          ))}
        </Select>
      </label>
      {!job && (
        <JobVersionFields
          kind={kind}
          reference={ref}
          versions={(kind === "tag" ? tags.data : branches.data) || []}
          onKind={(value) => {
            setKind(value);
            setRef(null);
            setScope("");
          }}
          onReference={(value) => {
            // Keep the chosen target when tags finish loading afterwards.
            setKind(kind);
            setRef(value);
            setScope("");
          }}
        />
      )}
      <JobScopeField
        mode={scopeMode}
        node={scope}
        nodes={nodes.data}
        pending={nodes.pending}
        onMode={setScopeMode}
        onNode={setScope}
      />
      {(tags.error || branches.error || nodes.error) && (
        <p className="notice error" role="alert">
          {tags.error || branches.error || nodes.error}
        </p>
      )}
    </ModalForm>
  );
}

export function VersionModal({
  job,
  project,
  initialTag = "",
  onClose,
  onSaved,
}: {
  job: Job;
  project: Project;
  initialTag?: string;
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const t = useT();
  const [tag, setTag] = useState(initialTag);
  const [kind, setKind] = useState<"tag" | "branch">(
    initialTag ? "tag" : job.target.kind,
  );
  const tags = useApiResource<GitTag[]>(`/worktrees/${project.main}/git/tags`);
  const branches = useApiResource<Branch[]>(
    `/worktrees/${project.main}/git/branches`,
  );
  const review = useApiResource<Review>(
    tag ? withQuery(`/jobs/${job.slug}/version`, { kind, ref: tag }) : null,
  );
  const navigate = useNavigate();
  const [moves, setMoves] = useState(false);
  const report = review.data?.comparison;
  const changes = useMemo(
    () => (report ? listedChanges(report, true) : []),
    [report],
  );
  const listed = changes.filter(
    (item) => moves || displayStatus(item) !== "moved",
  );
  const summary = report
    ? changeSummary(changeCounts(report, moves), moves, t)
    : "";
  /** Open the comparison on the flow of the main branch, at one change when given. */
  const show = (change?: string) => {
    if (!review.data) return;
    onClose();
    void navigate(
      compareUrl(project.main, {
        from: review.data.previous_commit,
        to: review.data.commit,
        change,
      }),
    );
  };
  const current = version(job.target);
  const CurrentIcon = job.target.kind === "tag" ? Tag : GitBranch;
  return (
    <ModalForm
      title={t("changeJobVersion")}
      onClose={onClose}
      wide
      submitLabel={t("confirmJobVersion")}
      disabled={!review.data || review.pending}
      onSubmit={async () => {
        const { revision, previous_commit, commit } = review.data!;
        await api(
          `/jobs/${job.slug}/version`,
          send({
            revision,
            previous_commit,
            commit,
            target: { kind, ref: tag },
          }),
        );
        await onSaved();
      }}
    >
      <div className="job-version-change">
        <div>
          <span className="job-version-label">{t("jobCurrentVersion")}</span>
          <div className="job-version-box">
            <small>
              {t(
                job.target.kind === "tag" ? "jobTagTarget" : "jobBranchTarget",
              )}
            </small>
            <strong>
              <CurrentIcon size={14} aria-hidden="true" />
              {current}
            </strong>
          </div>
        </div>
        <ArrowRight
          className="job-version-arrow"
          size={16}
          aria-hidden="true"
        />
        <div>
          <span className="job-version-label">{t("jobNewVersion")}</span>
          <JobVersionFields
            kind={kind}
            reference={tag}
            versions={(kind === "tag" ? tags.data : branches.data) || []}
            onKind={(value) => {
              setKind(value);
              setTag("");
            }}
            onReference={setTag}
          />
        </div>
      </div>
      {(review.error || tags.error || branches.error) && (
        <p className="notice error" role="alert">
          {review.error || tags.error || branches.error}
        </p>
      )}
      {review.pending && <PageLoading />}
      {review.data && (
        <section className="job-version-changes">
          <header>
            <h3>{t("whatChanges")}</h3>
            {listed.length > 0 && <p>{summary}</p>}
            <button
              type="button"
              className="text-button"
              onClick={() => show()}
            >
              <ExternalLink size={13} aria-hidden="true" />
              {t("seeOnFlow")}
            </button>
          </header>
          <ComparisonChanges
            title={t("whatChanges")}
            summary={summary}
            entities={listed}
            views={(review.data.comparison as ComparedReport).sides}
            selected={null}
            conflicts={new Set()}
            moves={moves}
            onMoves={setMoves}
            onSelect={(change) => show(change)}
          />
        </section>
      )}
      <p className="job-version-callout">
        <History size={14} aria-hidden="true" />
        <span>{t("jobResultsKept")}</span>
      </p>
    </ModalForm>
  );
}
