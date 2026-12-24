import {
  AlertTriangle,
  ArrowRight,
  BadgeCheck,
  CircleCheck,
  Lightbulb,
  Loader2,
  MessageCircleQuestion,
  Pencil,
  Plus,
  Trash2,
  Workflow,
  X,
} from "lucide-react";
import { useRef, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { withQuery } from "./api";
import Filled from "./Filled";
import { useLanguage, useT } from "./i18n";
import { codeFileUrl, worktreeUrl } from "./navigation";
import { displayNodeName, type NodeName } from "./nodeNames";
import { InlineText } from "./OutputDescriptions";
import {
  publishedDatasetUrl,
  usePublishedDatasetsVersion,
  type PublishedDatasetSummary,
  type PublishedOutput,
} from "./publishedDatasets";
import { questionUrl } from "./questions";
import type { SaveProject } from "./results";
import {
  editSemantics,
  formatLabel,
  isTemporal,
  MAX_NAME_LENGTH,
  outputSemantics,
  provesUnique,
  relationshipName,
  SEMANTICS_FILE,
  storedMeasure,
  storedRelationship,
  withDefinition,
  type Measure,
  type Relationship,
  type RelationshipCheck,
  type Semantics,
  type SemanticsContext,
  type SemanticsProblem,
} from "./semantics";
import { acceptedMatch, checkRelationship } from "./semanticsChecks";
import { MeasureDialog, RelationshipDialog } from "./SemanticsDialogs";
import { useShell } from "./shell";
import type { Column, Snapshot } from "./types";
import { useApiResource } from "./useApiResource";
import { useAsyncAction } from "./useAsyncAction";
import { fill } from "./variables";
import { QuestionLine } from "./VerifiedQuestions";

type Editing =
  | { kind: "measure"; measure?: Measure }
  | { kind: "relationship"; relationship?: Relationship };

/** The rows found by relationships, by dataset and columns, on the copy updated at `copy`. */
type Measured = { copy: string; found: Record<string, RelationshipCheck> };
const matchKey = ({ dataset, columns }: Relationship) =>
  JSON.stringify([dataset, Object.entries(columns).sort()]);

/**
 * What a published output means to those who question it. The definitions are
 * read and saved in semantics.json; the server adds what the flow suggests and
 * what no longer matches the columns.
 */
export default function ResultsSemantics({
  snapshot,
  environment,
  published,
  canEdit,
  refresh,
  onSave,
}: {
  snapshot: Snapshot;
  environment: string;
  published: PublishedOutput;
  canEdit: boolean;
  /** Changes with the results of the project, which tell the columns and the tests. */
  refresh: string;
  onSave: SaveProject;
}) {
  const t = useT();
  const { openModal } = useShell();
  const worktree = snapshot.worktree.id;
  const { key, semantics } = outputSemantics(snapshot.bundle, published);
  const version = usePublishedDatasetsVersion();
  const loaded = useApiResource<SemanticsContext>(
    withQuery(`/worktrees/${encodeURIComponent(worktree)}/semantics`, {
      node: published.node,
      port: published.port,
    }),
    {
      refresh: `${snapshot.revision}:${version}:${refresh}`,
      keepDataOnError: true,
    },
  );
  const datasets = useApiResource<PublishedDatasetSummary[]>(
    "/published-datasets",
    { refresh: version, keepDataOnError: true },
  );
  const context = loaded.data;
  const [editing, setEditing] = useState<Editing | null>(null);
  const saving = useAsyncAction();
  // What was measured on a copy is forgotten once a run replaces it.
  const [measured, setMeasured] = useState<Measured>({ copy: "", found: {} });
  const copy = context?.dataset.updated ?? "";
  const matches = measured.copy === copy ? measured.found : {};
  const addMatch = (relationship: Relationship, match: RelationshipCheck) =>
    setMeasured({
      copy,
      found: { ...matches, [matchKey(relationship)]: match },
    });
  const file = snapshot.diagnostics.filter(
    (item) => item.file === SEMANTICS_FILE,
  );
  if (file.length)
    return (
      <div className="chart-invalid" role="alert">
        <strong>{t("semanticsInvalidFile")}</strong>
        <ul>
          {file.map((problem, index) => (
            <li key={index}>{problem.message}</li>
          ))}
        </ul>
        <p>
          <Link to={codeFileUrl(worktree, SEMANTICS_FILE, environment)}>
            {t("semanticsOpenFile")}
          </Link>
        </p>
      </div>
    );
  const edit = (change: (semantics: Semantics) => void) =>
    onSave((bundle) => editSemantics(bundle, key, change));
  const save = (change: (semantics: Semantics) => void) =>
    void saving.run(() => edit(change));
  const problemsOf = (kind: SemanticsProblem["kind"], name = "") =>
    context?.problems.filter(
      (problem) => problem.kind === kind && problem.name === name,
    ) ?? [];
  const nodeLink = (node: string, name: NodeName) => (
    <Link to={worktreeUrl(worktree, "flow", environment, { node })}>
      {displayNodeName(name, node, t)}
    </Link>
  );
  const datasetName = (id: string) =>
    datasets.data?.find((item) => item.id === id)?.name ?? id;
  const columns = context?.columns ?? [];
  const { grain, date } = semantics;
  return (
    <div className="semantics-tab">
      <p className="semantics-banner">
        <BadgeCheck size={14} aria-hidden="true" />
        <span>
          <Filled
            text={t("semanticsPublishedAs")}
            values={{ name: <strong>{published.name}</strong> }}
          />{" "}
          · {t("semanticsPurpose")}
          {context && !context.main && <> · {t("semanticsBranch")}</>}
        </span>
        <Link to={publishedDatasetUrl(published.id)}>{t("openInCatalog")}</Link>
      </p>
      {(saving.error || loaded.error) && (
        <div className="notice error" role="alert">
          {saving.error || loaded.error}
        </div>
      )}
      <div className="semantics-body">
        <div className="semantics-main">
          <Measures
            semantics={semantics}
            context={context}
            canEdit={canEdit}
            busy={saving.pending}
            problemsOf={problemsOf}
            nodeLink={nodeLink}
            datasetName={datasetName}
            onEdit={(measure) => setEditing({ kind: "measure", measure })}
            onSave={save}
            onShowColumns={
              canEdit
                ? () =>
                    openModal({
                      kind: "publication",
                      worktree,
                      node: published.node,
                      port: published.port,
                      label: published.name,
                    })
                : undefined
            }
          />
          <Relationships
            worktree={worktree}
            published={published}
            semantics={semantics}
            context={context}
            canEdit={canEdit}
            busy={saving.pending}
            problemsOf={problemsOf}
            nodeLink={nodeLink}
            datasetName={datasetName}
            matches={matches}
            onMatch={addMatch}
            onEdit={(relationship) =>
              setEditing({ kind: "relationship", relationship })
            }
            onSave={save}
          />
        </div>
        <div className="semantics-side">
          <section aria-labelledby="semantics-grain">
            <h3 id="semantics-grain">{t("semanticsGrainAndTime")}</h3>
            <Grain
              columns={columns}
              value={grain}
              disabled={!canEdit || saving.pending || !context}
              proved={provesUnique(context?.tested ?? null, grain)}
              known={!!context}
              onChange={(next) =>
                save((entry) => {
                  entry.grain = next;
                })
              }
            />
            <Problems problems={problemsOf("grain")} />
            {context?.suggestions.grain && !grain.length && canEdit && (
              <GrainSuggestion
                suggestion={context.suggestions.grain}
                dismissed={semantics.dismissed}
                busy={saving.pending}
                onSave={save}
              />
            )}
            <label className="semantics-setting">
              <span>{t("semanticsDate")}</span>
              <ColumnSelect
                columns={columns.filter(isTemporal)}
                value={date}
                empty={t("semanticsNoDate")}
                disabled={!canEdit || saving.pending || !context}
                onChange={(next) =>
                  save((entry) => {
                    entry.date = next;
                  })
                }
              />
              <small>{t("semanticsDateHint")}</small>
            </label>
            <Problems problems={problemsOf("date")} />
          </section>
          <section aria-labelledby="semantics-synonyms">
            <h3 id="semantics-synonyms">{t("semanticsSynonyms")}</h3>
            <Words
              words={semantics.synonyms}
              disabled={!canEdit || saving.pending}
              onChange={(next) =>
                save((entry) => {
                  entry.synonyms = next;
                })
              }
            />
          </section>
          <section aria-labelledby="semantics-notes">
            <h3 id="semantics-notes">{t("semanticsNotes")}</h3>
            <div className="semantics-notes">
              <InlineText
                value={semantics.notes}
                label={t("semanticsNotes")}
                placeholder={t("semanticsNotesPlaceholder")}
                renderText={(text) =>
                  text || (
                    <span className="muted">
                      {t("semanticsNotesPlaceholder")}
                    </span>
                  )
                }
                onSave={
                  canEdit
                    ? (text) =>
                        edit((entry) => {
                          entry.notes = text;
                        })
                    : undefined
                }
              />
            </div>
          </section>
          <Questions
            published={published}
            semantics={semantics}
            context={context}
            canEdit={canEdit}
            busy={saving.pending}
            onSave={save}
          />
        </div>
      </div>
      {editing?.kind === "measure" && (
        <MeasureDialog
          worktree={worktree}
          output={published}
          columns={columns}
          measure={editing.measure}
          others={semantics.measures.filter((m) => m !== editing.measure)}
          onSave={(measure) =>
            edit((entry) => {
              const previous = entry.measures.find(
                ({ name }) => name === editing.measure?.name,
              );
              entry.measures = withDefinition(
                entry.measures,
                storedMeasure(measure, previous),
                previous?.name,
              );
            })
          }
          onClose={() => setEditing(null)}
        />
      )}
      {editing?.kind === "relationship" && (
        <RelationshipDialog
          worktree={worktree}
          output={published}
          columns={columns}
          datasets={(datasets.data ?? []).filter(
            (item) => item.id !== published.id,
          )}
          relationship={editing.relationship}
          others={semantics.relationships.filter(
            (r) => r !== editing.relationship,
          )}
          onMatch={addMatch}
          onSave={(relationship) =>
            edit((entry) => {
              const previous = entry.relationships.find(
                ({ name }) => name === editing.relationship?.name,
              );
              entry.relationships = withDefinition(
                entry.relationships,
                storedRelationship(relationship, previous),
                previous?.name,
              );
            })
          }
          onClose={() => setEditing(null)}
        />
      )}
    </div>
  );
}

type SectionProps = {
  semantics: Semantics;
  context: SemanticsContext | null;
  canEdit: boolean;
  busy: boolean;
  problemsOf: (
    kind: SemanticsProblem["kind"],
    name?: string,
  ) => SemanticsProblem[];
  nodeLink: (node: string, name: NodeName) => ReactNode;
  datasetName: (id: string) => string;
  onSave: (change: (semantics: Semantics) => void) => void;
};

function Measures({
  semantics,
  context,
  canEdit,
  busy,
  problemsOf,
  nodeLink,
  datasetName,
  onEdit,
  onSave,
  onShowColumns,
}: SectionProps & {
  onEdit: (measure?: Measure) => void;
  /** Open the choice of the columns readers get. */
  onShowColumns?: () => void;
}) {
  const t = useT();
  const language = useLanguage();
  const { measures, dismissed, relationships } = semantics;
  const names = new Set(measures.map(({ name }) => name.toLowerCase()));
  // The answer of the server still offers what was just accepted or dismissed.
  const suggested = canEdit
    ? (context?.suggestions.measures ?? []).filter(
        (item) =>
          !dismissed.includes(item.key) && !names.has(item.name.toLowerCase()),
      )
    : [];
  return (
    <section aria-labelledby="semantics-measures">
      <div className="semantics-heading">
        <h3 id="semantics-measures">
          {t("semanticsMeasures")} <span>{measures.length}</span>
        </h3>
        {canEdit && (
          <button
            type="button"
            className="button secondary small"
            onClick={() => onEdit()}
          >
            <Plus size={13} aria-hidden="true" />
            {t("semanticsAddMeasure")}
          </button>
        )}
      </div>
      {measures.length || suggested.length ? (
        <div className="semantics-box">
          <table className="semantics-table semantics-measures">
            <thead>
              <tr>
                <th scope="col">{t("name")}</th>
                <th scope="col">{t("semanticsFormula")}</th>
                <th scope="col">{t("semanticsMeaning")}</th>
                <th scope="col">{t("semanticsFormat")}</th>
                <th scope="col">
                  <span className="sr-only">{t("actions")}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {measures.map((measure) => (
                <tr key={measure.name}>
                  <th scope="row">{measure.name}</th>
                  <td>
                    <code>{measure.formula}</code>
                  </td>
                  <td>
                    {measure.description}
                    <AlsoCalled words={measure.synonyms} />
                    <Problems problems={problemsOf("measure", measure.name)} />
                    <Waiting
                      columns={context?.waiting[measure.name] ?? []}
                      onShow={onShowColumns}
                    />
                  </td>
                  <td>{formatLabel(measure.format, t)}</td>
                  <td>
                    {canEdit && (
                      <RowActions
                        name={measure.name}
                        busy={busy}
                        onEdit={() => onEdit(measure)}
                        onRemove={() =>
                          onSave((entry) => {
                            entry.measures = entry.measures.filter(
                              ({ name }) => name !== measure.name,
                            );
                          })
                        }
                      />
                    )}
                  </td>
                </tr>
              ))}
              {suggested.map((item) => (
                <tr key={item.key} className="suggested">
                  <th scope="row">{item.name}</th>
                  <td>
                    <code>{item.formula}</code>
                  </td>
                  <td>
                    {item.description}
                    <Suggested>
                      {item.node ? (
                        <Filled
                          text={t("semanticsSuggestedFrom")}
                          values={{
                            node: nodeLink(item.node, item.node_name ?? []),
                          }}
                        />
                      ) : (
                        <Filled
                          text={t("semanticsSuggestedKey")}
                          values={{
                            column: <strong>{item.column}</strong>,
                            dataset: datasetName(
                              relationships.find(
                                ({ name }) => name === item.relationship,
                              )?.dataset ?? "",
                            ),
                          }}
                        />
                      )}
                    </Suggested>
                  </td>
                  <td>{formatLabel(item.format, t)}</td>
                  <td>
                    <SuggestionActions
                      name={item.name}
                      busy={busy}
                      onAccept={() =>
                        onSave((entry) => {
                          entry.measures.push(storedMeasure(item));
                        })
                      }
                      onDismiss={() =>
                        onSave((entry) => {
                          entry.dismissed.push(item.key);
                        })
                      }
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="semantics-empty">{t("semanticsNoMeasure")}</p>
      )}
      {context?.computed.map((item) => (
        <p className="semantics-origin" key={item.node}>
          <Workflow size={13} aria-hidden="true" />
          <span>
            <Filled
              text={t(
                item.measures.length === 1
                  ? "semanticsComputedOne"
                  : "semanticsComputed",
              )}
              values={{
                measures: new Intl.ListFormat(language)
                  .formatToParts(item.measures)
                  .map((part, index) =>
                    part.type === "element" ? (
                      <strong key={index}>{part.value}</strong>
                    ) : (
                      part.value
                    ),
                  ),
                node: nodeLink(item.node, item.node_name),
              }}
            />
          </span>
        </p>
      ))}
    </section>
  );
}

function Relationships({
  worktree,
  published,
  semantics,
  context,
  canEdit,
  busy,
  problemsOf,
  nodeLink,
  datasetName,
  matches,
  onMatch,
  onEdit,
  onSave,
}: SectionProps & {
  worktree: string;
  published: PublishedOutput;
  matches: Measured["found"];
  onMatch: (relationship: Relationship, match: RelationshipCheck) => void;
  onEdit: (relationship?: Relationship) => void;
}) {
  const t = useT();
  const { relationships, dismissed } = semantics;
  const declared = relationships.map(matchKey);
  const suggested = canEdit
    ? (context?.suggestions.relationships ?? []).filter(
        (item) =>
          !dismissed.includes(item.key) &&
          !declared.includes(matchKey({ ...item, name: "" })),
      )
    : [];
  const target = (name: string, columns: string[]) => (
    <>
      <strong>{name}</strong> ·{" "}
      <span className="semantics-code">{columns.join(", ")}</span>
    </>
  );
  const kind = (own: string[], name: string) =>
    fill(
      t(
        provesUnique(context?.tested ?? null, own) ||
          (semantics.grain.length > 0 &&
            semantics.grain.every((column) => own.includes(column)))
          ? "semanticsOneToOne"
          : "semanticsManyToOne",
      ),
      { dataset: name },
    );
  return (
    <section aria-labelledby="semantics-relationships">
      <div className="semantics-heading">
        <h3 id="semantics-relationships">
          {t("semanticsRelationships")} <span>{relationships.length}</span>
        </h3>
        {canEdit && (
          <button
            type="button"
            className="button secondary small"
            onClick={() => onEdit()}
          >
            <Plus size={13} aria-hidden="true" />
            {t("semanticsAddRelationship")}
          </button>
        )}
      </div>
      {relationships.length || suggested.length ? (
        <div className="semantics-box">
          <table className="semantics-table semantics-relationships">
            <thead>
              <tr>
                <th scope="col">{t("semanticsThisDataset")}</th>
                <th aria-hidden="true" />
                <th scope="col">{t("semanticsPublishedDataset")}</th>
                <th scope="col">{t("semanticsKind")}</th>
                <th scope="col">{t("semanticsEvidence")}</th>
                <th scope="col">
                  <span className="sr-only">{t("actions")}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {relationships.map((item) => {
                const own = Object.keys(item.columns);
                const name = datasetName(item.dataset);
                const joined = context?.joined[item.name];
                return (
                  <tr key={item.name}>
                    <th scope="row">
                      <span className="semantics-code">{own.join(", ")}</span>
                    </th>
                    <td>
                      <ArrowRight size={13} aria-hidden="true" />
                    </td>
                    <td>{target(name, Object.values(item.columns))}</td>
                    <td>{kind(own, name)}</td>
                    <td>
                      {joined && (
                        <Filled
                          text={t("semanticsJoined")}
                          values={{
                            node: nodeLink(joined.node, joined.node_name),
                          }}
                        />
                      )}
                      <Problems
                        problems={problemsOf("relationship", item.name)}
                      />
                      <Match
                        name={name}
                        match={matches[matchKey(item)]}
                        onMeasure={async () =>
                          onMatch(
                            item,
                            await checkRelationship(worktree, published, item),
                          )
                        }
                      />
                    </td>
                    <td>
                      {canEdit && (
                        <RowActions
                          name={item.name}
                          busy={busy}
                          onEdit={() => onEdit(item)}
                          onRemove={() =>
                            onSave((entry) => {
                              entry.relationships = entry.relationships.filter(
                                (other) => other.name !== item.name,
                              );
                            })
                          }
                        />
                      )}
                    </td>
                  </tr>
                );
              })}
              {suggested.map((item) => (
                <SuggestedRow
                  key={item.key}
                  worktree={worktree}
                  published={published}
                  relationship={{
                    name: relationshipName(item.dataset, relationships),
                    dataset: item.dataset,
                    columns: item.columns,
                  }}
                  target={target(
                    item.dataset_name,
                    Object.values(item.columns),
                  )}
                  kind={kind(Object.keys(item.columns), item.dataset_name)}
                  busy={busy}
                  onAccept={(relationship, match) => {
                    if (match) onMatch(relationship, match);
                    onSave((entry) => {
                      entry.relationships.push(relationship);
                    });
                  }}
                  onDismiss={() =>
                    onSave((entry) => {
                      entry.dismissed.push(item.key);
                    })
                  }
                >
                  <Filled
                    text={t("semanticsSuggestedJoin")}
                    values={{ node: nodeLink(item.node, item.node_name) }}
                  />
                </SuggestedRow>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="semantics-empty">{t("semanticsNoRelationship")}</p>
      )}
    </section>
  );
}

/** The questions whose answer someone checked: they are asked and answered in the catalog. */
function Questions({
  published,
  semantics: { questions },
  context,
  canEdit,
  busy,
  onSave,
}: Pick<
  SectionProps,
  "semantics" | "context" | "canEdit" | "busy" | "onSave"
> & { published: PublishedOutput }) {
  const t = useT();
  return (
    <section aria-labelledby="semantics-questions">
      <div className="semantics-heading">
        <h3 id="semantics-questions">
          {t("verifiedQuestions")} <span>{questions.length}</span>
        </h3>
        {context?.dataset.updated && (
          <Link
            className="button secondary small"
            to={questionUrl(published.id)}
          >
            <MessageCircleQuestion size={14} aria-hidden="true" />
            {t("questionAskOne")}
          </Link>
        )}
      </div>
      {questions.length ? (
        <ul className="question-list">
          {questions.map(({ question, author, verified }) => {
            const found = context?.questions.find(
              (item) => item.question === question,
            );
            const line = (
              <QuestionLine
                question={question}
                author={author}
                verified={verified}
                state={found?.state}
                measure={found?.measure}
                // Its answer is computed on the data of the published branch.
                status={
                  found?.state === "waiting" && !context?.main
                    ? t("questionAfterMerge")
                    : undefined
                }
              />
            );
            return (
              <li key={question}>
                {context?.main ? (
                  <Link
                    className="question-row"
                    to={questionUrl(published.id, question)}
                  >
                    {line}
                  </Link>
                ) : (
                  <div className="question-row">{line}</div>
                )}
                {canEdit && (
                  <button
                    type="button"
                    className="icon question-remove"
                    title={`${t("remove")}: ${question}`}
                    aria-label={`${t("remove")}: ${question}`}
                    disabled={busy}
                    onClick={() =>
                      onSave((entry) => {
                        entry.questions = entry.questions.filter(
                          (item) => item.question !== question,
                        );
                      })
                    }
                  >
                    <Trash2 size={13} aria-hidden="true" />
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="semantics-empty">{t("semanticsNoQuestion")}</p>
      )}
    </section>
  );
}

/** A relationship the flow suggests, checked on the copies before it is accepted. */
function SuggestedRow({
  worktree,
  published,
  relationship,
  target,
  kind,
  busy,
  onAccept,
  onDismiss,
  children,
}: {
  worktree: string;
  published: PublishedOutput;
  relationship: Relationship;
  target: ReactNode;
  kind: string;
  busy: boolean;
  onAccept: (
    relationship: Relationship,
    match: RelationshipCheck | null,
  ) => void;
  onDismiss: () => void;
  children: ReactNode;
}) {
  const t = useT();
  const checking = useAsyncAction();
  return (
    <tr className="suggested">
      <th scope="row">
        <span className="semantics-code">
          {Object.keys(relationship.columns).join(", ")}
        </span>
      </th>
      <td>
        <ArrowRight size={13} aria-hidden="true" />
      </td>
      <td>{target}</td>
      <td>{kind}</td>
      <td>
        <Suggested>{children}</Suggested>
        {checking.error && (
          <small className="semantics-problem" role="alert">
            <AlertTriangle size={12} aria-hidden="true" />
            <span>{checking.error}</span>
          </small>
        )}
      </td>
      <td>
        <SuggestionActions
          name={relationship.name}
          busy={busy || checking.pending}
          onAccept={() =>
            void checking.run(async () =>
              onAccept(
                relationship,
                await acceptedMatch(worktree, published, relationship),
              ),
            )
          }
          onDismiss={onDismiss}
        />
        {checking.pending && (
          <span className="sr-only" role="status">
            {t("semanticsMeasuring")}
          </span>
        )}
      </td>
    </tr>
  );
}

/** Where a definition comes from, under a suggested row. */
function Suggested({ children }: { children: ReactNode }) {
  return (
    <small className="semantics-suggested">
      <Lightbulb size={12} aria-hidden="true" />
      <span>{children}</span>
    </small>
  );
}

function SuggestionActions({
  name,
  busy,
  onAccept,
  onDismiss,
}: {
  name: string;
  busy: boolean;
  onAccept: () => void;
  onDismiss: () => void;
}) {
  const t = useT();
  return (
    <div className="semantics-actions">
      <button
        type="button"
        className="button primary small"
        aria-label={`${t("semanticsAccept")}: ${name}`}
        disabled={busy}
        onClick={onAccept}
      >
        {t("semanticsAccept")}
      </button>
      <button
        type="button"
        className="text-button"
        aria-label={`${t("semanticsDismiss")}: ${name}`}
        disabled={busy}
        onClick={onDismiss}
      >
        {t("semanticsDismiss")}
      </button>
    </div>
  );
}

function RowActions({
  name,
  busy,
  onEdit,
  onRemove,
}: {
  name: string;
  busy: boolean;
  onEdit: () => void;
  onRemove: () => void;
}) {
  const t = useT();
  return (
    <div className="semantics-actions quiet">
      <button
        type="button"
        className="icon"
        title={`${t("edit")}: ${name}`}
        aria-label={`${t("edit")}: ${name}`}
        disabled={busy}
        onClick={onEdit}
      >
        <Pencil size={13} aria-hidden="true" />
      </button>
      <button
        type="button"
        className="icon"
        title={`${t("remove")}: ${name}`}
        aria-label={`${t("remove")}: ${name}`}
        disabled={busy}
        onClick={onRemove}
      >
        <Trash2 size={13} aria-hidden="true" />
      </button>
    </div>
  );
}

/** The other names of a measure. */
function AlsoCalled({ words }: { words?: string[] }) {
  const t = useT();
  if (!words?.length) return null;
  return (
    <small className="semantics-also">
      {t("semanticsSynonyms")}
      {words.map((word) => (
        <span className="semantics-word" key={word}>
          {word}
        </span>
      ))}
    </small>
  );
}

/** What no longer matches the columns of the output or the other datasets. */
function Problems({ problems }: { problems: SemanticsProblem[] }) {
  const t = useT();
  return problems.map(({ column, reason, text }) => (
    <small className="semantics-problem" key={`${reason}:${column}`}>
      <AlertTriangle size={12} aria-hidden="true" />
      <span>
        {reason === "formula"
          ? // The reason comes from the parser of DuckDB, in English.
            text
          : fill(
              t(
                (
                  {
                    missing: "semanticsColumnMissing",
                    excluded: "semanticsColumnExcluded",
                    target: "semanticsColumnTarget",
                    dataset: "semanticsDatasetMissing",
                    measure_changed: "questionMeasureChanged",
                    measure_missing: "questionMeasureMissing",
                  } as const
                )[reason],
              ),
              { column: column ?? "" },
            )}
      </span>
    </small>
  ));
}

/** Columns a formula reads that readers get once someone shows them. */
function Waiting({
  columns,
  onShow,
}: {
  columns: string[];
  onShow?: () => void;
}) {
  const t = useT();
  if (!columns.length) return null;
  return (
    <small className="semantics-problem">
      <AlertTriangle size={12} aria-hidden="true" />
      <span>
        <Filled
          text={t("semanticsColumnsNew")}
          values={{ columns: <code>{columns.join(", ")}</code> }}
        />{" "}
        {onShow && (
          <button type="button" className="text-button" onClick={onShow}>
            {t("semanticsChooseColumns")}
          </button>
        )}
      </span>
    </small>
  );
}

/** How many rows find one in the other dataset, counted on the copies when asked for. */
function Match({
  name,
  match,
  onMeasure,
}: {
  name: string;
  match?: RelationshipCheck;
  onMeasure: () => Promise<void>;
}) {
  const t = useT();
  const measuring = useAsyncAction();
  if (match)
    return (
      <small
        className={`semantics-match${match.matched === match.rows ? " all" : ""}`}
        role="status"
      >
        {match.matched === match.rows ? (
          <CircleCheck size={12} aria-hidden="true" />
        ) : (
          <AlertTriangle size={12} aria-hidden="true" />
        )}
        <span>
          {fill(t("semanticsMatched"), {
            matched: match.matched.toLocaleString(),
            rows: match.rows.toLocaleString(),
            dataset: name,
          })}
        </span>
      </small>
    );
  return (
    <small className="semantics-match">
      <button
        type="button"
        className="text-button"
        disabled={measuring.pending}
        onClick={() => void measuring.run(onMeasure)}
      >
        {measuring.pending && (
          <Loader2 size={12} className="spin" aria-hidden="true" />
        )}
        {t(measuring.pending ? "semanticsMeasuring" : "semanticsMeasure")}
      </button>
      {measuring.error && (
        <span className="semantics-problem" role="alert">
          {measuring.error}
        </span>
      )}
    </small>
  );
}

function ColumnSelect({
  columns,
  value,
  empty,
  label,
  disabled,
  onChange,
}: {
  columns: Column[];
  value: string;
  /** The choice of no column. */
  empty: string;
  label?: string;
  disabled: boolean;
  onChange: (column: string) => void;
}) {
  const names = columns.map(({ name }) => name);
  return (
    <select
      className={value ? "semantics-code" : undefined}
      aria-label={label}
      value={value}
      disabled={disabled}
      onChange={(event) => onChange(event.target.value)}
    >
      <option value="">{empty}</option>
      {/* A column that is gone stays shown until someone replaces it. */}
      {(value && !names.includes(value) ? [value, ...names] : names).map(
        (name) => (
          <option key={name} value={name}>
            {name}
          </option>
        ),
      )}
    </select>
  );
}

/** The columns that identify a row, one choice each, and whether a test proves them unique. */
function Grain({
  columns,
  value,
  disabled,
  proved,
  known,
  onChange,
}: {
  columns: Column[];
  value: string[];
  disabled: boolean;
  proved: boolean;
  /** Whether the tests of the output are known. */
  known: boolean;
  onChange: (columns: string[]) => void;
}) {
  const t = useT();
  const [adding, setAdding] = useState(false);
  const shown = value.length && !adding ? value : [...value, ""];
  return (
    <div className="semantics-setting">
      <span>{t("semanticsGrain")}</span>
      <span className="semantics-choices">
        {shown.map((column, index) => (
          <ColumnSelect
            key={index}
            columns={columns.filter(
              ({ name }) => name === column || !value.includes(name),
            )}
            value={column}
            empty={t("semanticsNoGrain")}
            label={
              shown.length > 1
                ? `${t("semanticsGrain")} ${index + 1}`
                : t("semanticsGrain")
            }
            disabled={disabled}
            onChange={(next) => {
              setAdding(false);
              onChange(
                next
                  ? [...value.slice(0, index), next, ...value.slice(index + 1)]
                  : value.filter((_, other) => other !== index),
              );
            }}
          />
        ))}
      </span>
      {known && value.length > 0 && (
        <small className={proved ? "proved" : undefined}>
          {proved && <CircleCheck size={13} aria-hidden="true" />}
          {t(proved ? "semanticsUnique" : "semanticsUntested")}
          {!disabled && !adding && value.length < columns.length && (
            <button
              type="button"
              className="icon"
              title={t("semanticsGrainColumn")}
              aria-label={t("semanticsGrainColumn")}
              onClick={() => setAdding(true)}
            >
              <Plus size={13} aria-hidden="true" />
            </button>
          )}
        </small>
      )}
    </div>
  );
}

function GrainSuggestion({
  suggestion,
  dismissed,
  busy,
  onSave,
}: {
  suggestion: NonNullable<SemanticsContext["suggestions"]["grain"]>;
  dismissed: string[];
  busy: boolean;
  onSave: SectionProps["onSave"];
}) {
  const t = useT();
  if (dismissed.includes(suggestion.key)) return null;
  const columns = suggestion.columns.join(", ");
  return (
    <div className="semantics-grain-suggestion">
      <Suggested>
        <Filled
          text={t("semanticsSuggestedGrain")}
          values={{
            columns: <strong>{columns}</strong>,
            test: <code>{suggestion.test}</code>,
          }}
        />
      </Suggested>
      <SuggestionActions
        name={columns}
        busy={busy}
        onAccept={() =>
          onSave((entry) => {
            entry.grain = suggestion.columns;
          })
        }
        onDismiss={() =>
          onSave((entry) => {
            entry.dismissed.push(suggestion.key);
          })
        }
      />
    </div>
  );
}

/** Words as chips, with a field that opens to add one. */
function Words({
  words,
  disabled,
  onChange,
}: {
  words: string[];
  disabled: boolean;
  onChange: (words: string[]) => void;
}) {
  const t = useT();
  const [draft, setDraft] = useState<string | null>(null);
  // Escape leaves the field without adding what it holds.
  const cancelled = useRef(false);
  const add = () => {
    const added = (cancelled.current ? "" : (draft ?? ""))
      .split(",")
      .map((word) => word.trim())
      .filter((word) => word && !words.includes(word));
    setDraft(null);
    if (added.length) onChange([...words, ...new Set(added)]);
  };
  return (
    <div className="semantics-words">
      {words.map((word) => (
        <span className="semantics-word" key={word}>
          {word}
          {!disabled && (
            <button
              type="button"
              title={fill(t("removeListValue"), { item: word })}
              aria-label={fill(t("removeListValue"), { item: word })}
              onClick={() => onChange(words.filter((item) => item !== word))}
            >
              <X size={11} aria-hidden="true" />
            </button>
          )}
        </span>
      ))}
      {!words.length && disabled && <span className="muted">—</span>}
      {draft !== null ? (
        <input
          autoFocus
          aria-label={t("semanticsAddWord")}
          maxLength={MAX_NAME_LENGTH}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onBlur={add}
          onKeyDown={(event) => {
            if (event.key === "Enter") event.currentTarget.blur();
            else if (event.key === "Escape") {
              // The key closes the field, not the maximized panel.
              event.preventDefault();
              cancelled.current = true;
              event.currentTarget.blur();
            }
          }}
        />
      ) : (
        !disabled && (
          <button
            type="button"
            className="semantics-add-word"
            aria-label={t("semanticsAddWord")}
            onClick={() => {
              cancelled.current = false;
              setDraft("");
            }}
          >
            <Plus size={12} aria-hidden="true" />
            {t("add")}
          </button>
        )
      )}
    </div>
  );
}
