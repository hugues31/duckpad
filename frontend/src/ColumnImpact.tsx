import { lazy, Suspense, useEffect, useId, useMemo, useState } from "react";
import { Loader2 } from "lucide-react";
import { Link } from "react-router";
import { codeFileUrl } from "./navigation";
import { api, send, withQuery } from "./api";
import { countLabel, useLanguage, useT, type Translate } from "./i18n";
import { projectFileLanguage } from "./projectFiles";
import {
  resourceText,
  type LineageTarget,
  type Resource,
} from "./lineageGraph";
import type { LineageMap } from "./LineageSteps";
import { displayNodeName } from "./nodeNames";
import type { Snapshot } from "./types";
import { fill } from "./variables";
import { useApiResource } from "./useApiResource";
import { useLoadedWorktree } from "./worktree";
import { TypeSimulation } from "./SchemaImpact";

type Entry = {
  node: string;
  port?: string;
  column?: string;
  label?: string;
  kind?: string;
  definition?: "measure" | "relationship" | "grain" | "date" | "question";
  file?: string;
  excerpt?: string;
  expression?: string;
  parameters?: string[];
  resource?: Resource;
  instances?: number;
  reason?: string;
};
type Group =
  | "edit"
  | "follows"
  | "derived"
  | "exports"
  | "manual"
  | "unaffected"
  | "mentions";
export type Impact = Record<Group, Entry[]> & {
  revision: string;
  source: boolean;
  affected_columns: number;
  token?: string;
  changes?: { file: string; before: string; after: string }[];
};
const groups = {
  edit: "impactEdit",
  follows: "impactFollows",
  derived: "impactDerived",
  exports: "impactExports",
  manual: "impactManual",
  unaffected: "impactUnaffected",
  mentions: "impactMentions",
} as const;

/** A measure or a relationship by its name, the grain and the default date by theirs. */
function definitionLabel({ definition, label = "" }: Entry, t: Translate) {
  if (definition === "grain") return t("semanticsGrain");
  if (definition === "date") return t("semanticsDate");
  if (definition === "question") return fill(t("questionOf"), { name: label });
  return fill(t(definition === "measure" ? "measureOf" : "relationshipOf"), {
    name: label,
  });
}

/** What a rename edits, in words: nodes, shared views, then definitions. */
function edited(entries: Entry[], t: Translate) {
  const views = entries.filter((e) => e.file === "views.json");
  const definitions = entries.filter((e) => e.definition);
  const nodes = entries.filter(
    (e) => e.kind !== "setting" && e.file !== "views.json",
  );
  const counted = [
    [new Set(nodes.map((e) => e.node)).size, "impactNodeOne", "impactNodeMany"],
    [
      new Set(views.map((e) => e.label)).size,
      "impactViewOne",
      "impactViewMany",
    ],
    [definitions.length, "impactDefinitionOne", "impactDefinitionMany"],
  ] as const;
  const some = counted.filter(([count]) => count > 0);
  return (some.length ? some : counted.slice(0, 1)).map(([count, one, many]) =>
    countLabel(t, count, one, many),
  );
}

const CodeDiff = lazy(() =>
  import("./Editor").then((module) => ({ default: module.CodeDiff })),
);

/** An excerpt with every use of the column marked, whatever its case. */
function Marked({ text, name }: { text: string; name: string }) {
  const pattern = new RegExp(
    `(?<![\\w$])(${name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")})(?![\\w$])`,
    "gi",
  );
  return text
    .split(pattern)
    .map((part, index) => (index % 2 ? <mark key={index}>{part}</mark> : part));
}

/** One file of a rename preview; its diff editor exists only while open. */
function ChangedFile({
  file,
  before,
  after,
}: {
  file: string;
  before: string;
  after: string;
}) {
  const t = useT();
  const [open, setOpen] = useState(false);
  return (
    <details
      className="impact-file"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>{file}</summary>
      {open && (
        <Suspense fallback={<p>{t("loading")}</p>}>
          <CodeDiff
            before={before}
            after={after}
            language={projectFileLanguage(file)}
            originalLabel={t("impactBefore")}
            modifiedLabel={t("impactAfter")}
          />
        </Suspense>
      )}
    </details>
  );
}

export function ColumnImpact({
  target,
  onMap,
  onHover,
  onOpen,
  onChange,
}: {
  target: LineageTarget;
  onMap: (map: LineageMap | null) => void;
  onHover: (node: string | null) => void;
  onOpen: (node: string) => void;
  onChange: (target: LineageTarget) => void;
}) {
  const t = useT();
  const language = useLanguage();
  const { id, environment, snapshot, statuses, canEdit, commit, settle } =
    useLoadedWorktree();
  const query = {
    node: target.node,
    port: target.port,
    column: target.column,
    environment,
  };
  const url = withQuery(`/worktrees/${id}/lineage/impact`, query);
  const { data, error, pending } = useApiResource<Impact>(url, {
    refresh: JSON.stringify([snapshot.revision, statuses.nodes]),
  });
  const [renaming, setRenaming] = useState(false);
  const [simulating, setSimulating] = useState(false);
  const field = useId();
  const [name, setName] = useState("");
  const [plan, setPlan] = useState<Impact | null>(null);
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  const map = useMemo(() => {
    if (!data) return null;
    const next: LineageMap = { [target.node]: { value: target.column } };
    for (const [group, badge] of [
      ["follows", t("impactFollowsBadge")],
      ["derived", "ƒ"],
      ["exports", t("impactFileBadge")],
      ["edit", t("impactEditBadge")],
      ["manual", "?"],
    ] as const) {
      for (const entry of data[group]) next[entry.node] = { value: badge };
    }
    return next;
  }, [data, target.node, target.column, t]);
  useEffect(() => {
    onMap(error ? null : map);
    return () => onMap(null);
  }, [map, error, onMap]);
  const nodeName = (node: string) =>
    displayNodeName(snapshot.node_names?.[node], node, t);
  const preview = async () => {
    setBusy(true);
    setFailure("");
    setPlan(null);
    try {
      await settle();
      setPlan(
        await api<Impact>(
          withQuery(`/worktrees/${id}/lineage/impact`, { ...query, name }),
        ),
      );
    } catch (e) {
      setFailure((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const apply = async () => {
    if (!plan?.token) return;
    setBusy(true);
    setFailure("");
    try {
      await commit(() =>
        api<Snapshot>(
          `/worktrees/${id}/lineage/rename`,
          send({ ...query, name, revision: plan.revision, token: plan.token }),
        ),
      );
      onChange({ ...target, column: name });
    } catch (e) {
      setFailure((e as Error).message);
      setPlan(null);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="column-impact">
      {(error || failure) && (
        <p className="notice error" role="alert">
          {error || failure}
        </p>
      )}
      {pending && (
        <Loader2 className="spin" size={16} aria-label={t("loading")} />
      )}
      {data && (
        <>
          <p>
            {t("impactSummary")
              .replace("{column}", target.column || "")
              .replace("{items}", () =>
                new Intl.ListFormat(language).format(edited(data.edit, t)),
              )
              .replace(
                "{columns}",
                countLabel(
                  t,
                  data.affected_columns,
                  "impactColumnOne",
                  "impactColumnMany",
                ),
              )
              .replace(
                "{exports}",
                countLabel(
                  t,
                  data.exports.length,
                  "impactExportOne",
                  "impactExportMany",
                ),
              )}
          </p>
          {/* One action at a time: its form opens under the two buttons. */}
          <div className="impact-toolbar">
            {canEdit && (
              <button
                className="button secondary small"
                aria-expanded={renaming}
                disabled={busy}
                onClick={() => {
                  setRenaming(!renaming);
                  setSimulating(false);
                  setPlan(null);
                }}
              >
                {t("impactRename")}
              </button>
            )}
            <button
              className="button secondary small"
              aria-expanded={simulating}
              disabled={busy}
              onClick={() => {
                setSimulating(!simulating);
                setRenaming(false);
                setPlan(null);
              }}
            >
              {t("schemaSimulate")}
            </button>
          </div>
          {simulating && (
            <TypeSimulation
              key={JSON.stringify([id, environment, target])}
              target={target}
            />
          )}
          {renaming && (
            <form
              className="impact-form"
              onSubmit={(e) => {
                e.preventDefault();
                void preview();
              }}
            >
              <label htmlFor={field}>{t("impactNewName")}</label>
              <div className="impact-field">
                <input
                  id={field}
                  value={name}
                  onChange={(e) => {
                    setName(e.target.value);
                    setPlan(null);
                  }}
                  autoComplete="off"
                  // The button which opened the form asked for this field.
                  autoFocus
                  disabled={busy}
                />
                <button
                  type="submit"
                  className={`button small ${plan ? "secondary" : "primary"}`}
                  disabled={busy || !name.trim()}
                >
                  {t("impactPreview")}
                </button>
              </div>
              {data.source && (
                <p className="notice warning">{t("impactSourceWarning")}</p>
              )}
              {!!data.manual.length && (
                <p className="notice warning">{t("impactManualWarning")}</p>
              )}
              {plan && (
                <>
                  <p>{t("impactSaveOnce")}</p>
                  {plan.changes?.map((change) => (
                    <ChangedFile key={change.file} {...change} />
                  ))}
                  <button
                    type="button"
                    className="button primary"
                    disabled={
                      busy ||
                      !plan.changes?.length ||
                      plan.revision !== snapshot.revision
                    }
                    onClick={() => void apply()}
                  >
                    {t("impactApply")}
                  </button>
                </>
              )}
            </form>
          )}
          {(Object.keys(groups) as Group[])
            // Only what there is to read: the references to edit are always stated.
            .filter((group) => group === "edit" || data[group].length)
            .map((group) => (
              <section key={group} className={`impact-group impact-${group}`}>
                <h3>
                  {t(groups[group])} <small>{data[group].length}</small>
                </h3>
                {!data[group].length && (
                  <p className="muted">{t("impactGroupEmpty")}</p>
                )}
                {data[group].map((entry, index) => (
                  <article
                    className="lineage-step impact-entry"
                    key={index}
                    onMouseEnter={() => onHover(entry.node)}
                    onMouseLeave={() => onHover(null)}
                  >
                    <header>
                      <button
                        className="text-button"
                        onClick={() => onOpen(entry.node)}
                        onFocus={() => onHover(entry.node)}
                        onBlur={() => onHover(null)}
                      >
                        {nodeName(entry.node)}
                      </button>
                    </header>
                    <div className="small muted">
                      {[
                        ...new Set(
                          [
                            entry.port,
                            entry.definition
                              ? definitionLabel(entry, t)
                              : entry.label,
                            entry.column,
                          ].filter(Boolean),
                        ),
                      ].join(" · ")}
                    </div>
                    {entry.excerpt && (
                      <pre>
                        {group === "edit" ? (
                          <Marked
                            text={entry.excerpt}
                            name={target.column || ""}
                          />
                        ) : (
                          entry.excerpt
                        )}
                      </pre>
                    )}
                    {entry.expression &&
                      group !== "follows" &&
                      group !== "derived" && <code>{entry.expression}</code>}
                    {entry.parameters?.map((param) => (
                      <div key={param}>
                        <code>{param}</code>
                      </div>
                    ))}
                    {entry.resource && (
                      <code>
                        {resourceText(entry.resource, snapshot.connections)}
                      </code>
                    )}
                    {(entry.instances || 0) > 1 && (
                      <p className="small">
                        {t("impactShared").replace(
                          "{count}",
                          String(entry.instances),
                        )}
                      </p>
                    )}
                    {group === "manual" && (
                      <p>
                        {t(
                          entry.reason === "python"
                            ? "lineageColumnPython"
                            : "lineageColumnIncomplete",
                        )}
                      </p>
                    )}
                    {entry.file && (
                      <div className="small impact-code">
                        {entry.file}
                        <Link to={codeFileUrl(id, entry.file, environment)}>
                          {t("impactOpenCode")}
                        </Link>
                      </div>
                    )}
                  </article>
                ))}
              </section>
            ))}
        </>
      )}
    </div>
  );
}
