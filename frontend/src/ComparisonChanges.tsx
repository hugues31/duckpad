import {
  BookOpen,
  Boxes,
  ChevronDown,
  FileCode,
  Link2,
  Shapes,
  Variable,
  Workflow,
  type LucideProps,
} from "lucide-react";
import type { ReactNode } from "react";
import { NodeIcon } from "./CanvasNode";
import {
  changeGroup,
  describeChange,
  elementName,
  isDefinition,
  displayStatus,
  versionInterface,
  type ChangeLine,
  type DisplayStatus,
  type Side,
  type VersionView,
} from "./comparisonModel";
import type { EntityChange } from "./gitTypes";
import { resolveNodePath } from "./graph";
import {
  countLabel,
  nodeLabel,
  useT,
  type Translate,
  type TranslationKey,
} from "./i18n";
import { fill } from "./variables";
import { nodeIconKind } from "./nodeAppearance";
import type { FlowNode } from "./types";

const STATUS_LABEL: Record<DisplayStatus, TranslationKey> = {
  added: "added",
  removed: "removed",
  modified: "modified",
  moved: "changeMoved",
  unchanged: "unchanged",
};
const STATUS_SIGN: Record<DisplayStatus, string> = {
  added: "+",
  removed: "−",
  modified: "~",
  moved: "↔",
  unchanged: "=",
};

/** The counts of changes in words, such as "2 modified · 1 added". */
export function changeSummary(
  counts: Partial<Record<DisplayStatus, number>>,
  moves: boolean,
  t: Translate,
) {
  return (
    (
      [
        ["modified", "modifiedOne", "modifiedMany"],
        ["added", "addedOne", "addedMany"],
        ["removed", "removedOne", "removedMany"],
        ["moved", "movedOne", "movedMany"],
      ] as const
    )
      .flatMap(([status, one, many]) =>
        counts[status] && (moves || status !== "moved")
          ? [countLabel(t, counts[status], one, many)]
          : [],
      )
      .join(" · ") || t("noDifferences")
  );
}

/** A change's status, with a sign that reads without color. */
export function StatusChip({
  status,
  conflict = false,
}: {
  status: DisplayStatus;
  conflict?: boolean;
}) {
  const t = useT();
  return conflict ? (
    <span className="change-chip conflict">! {t("mergeConflict")}</span>
  ) : (
    <span className={`change-chip ${status}`}>
      {STATUS_SIGN[status]} {t(STATUS_LABEL[status])}
    </span>
  );
}

/** The icon of a changed element: a node's own icon, else one per kind. */
export function EntityIcon({
  entity,
  views,
  ...props
}: LucideProps & {
  entity: EntityChange;
  views?: Record<Side, VersionView>;
}) {
  if (entity.kind === "node") {
    const side: Side = entity.after ? "after" : "before";
    const node = entity[side] as FlowNode | null;
    if (node) {
      const signature = views
        ? versionInterface(views[side], node, entity.scope)
        : undefined;
      return (
        <NodeIcon
          kind={nodeIconKind(node)}
          icon={
            signature?.kind === "component"
              ? undefined
              : signature?.definition?.icon
          }
          {...props}
        />
      );
    }
  }
  const Icon =
    entity.kind === "edge"
      ? Link2
      : entity.kind === "variable"
        ? Variable
        : entity.kind === "component"
          ? Boxes
          : entity.kind === "documentation"
            ? BookOpen
            : entity.kind === "flow"
              ? Workflow
              : isDefinition(entity)
                ? Shapes
                : FileCode;
  return <Icon {...props} />;
}

/** A line of change: what changed, and its values before and after. */
export function ChangeValues({ line }: { line: ChangeLine }) {
  return (
    <>
      <span className="change-line-label">{line.label}</span>
      {line.summary !== undefined && (
        <span className="change-line-values">{line.summary}</span>
      )}
      {line.before !== undefined && line.after !== undefined && (
        <span className="change-line-values">
          <del>{line.before}</del>
          <span aria-hidden="true"> → </span>
          <ins>{line.after}</ins>
        </span>
      )}
    </>
  );
}

/** Where an element sits, when it is not in the flow itself. */
export function entityPlace(
  entity: EntityChange,
  views: Record<Side, VersionView> | undefined,
) {
  if (!entity.scope || entity.kind === "component") return "";
  const key = entity.scope.slice("component/".length);
  return (
    views?.after.bundle.components?.[key]?.name ||
    views?.before.bundle.components?.[key]?.name ||
    key
  );
}

/** What a definition is, and the output that it is about: "Measure · Order margin". */
export function definedOutput(
  entity: EntityChange,
  views: Record<Side, VersionView> | undefined,
  t: Translate,
) {
  if (!isDefinition(entity)) return "";
  const key = entity.id.split("/")[1];
  const id = key.slice(0, key.lastIndexOf(":"));
  const found =
    views &&
    (["after", "before"] as const).flatMap((side) => {
      const path = resolveNodePath(views[side].bundle, id);
      return path
        ? [
            [
              ...path.path.map((part) => part.label),
              nodeLabel(
                path.node,
                versionInterface(
                  views[side],
                  path.node,
                  path.parent ? `component/${path.parent}` : "",
                ),
                t,
              ),
            ].join(" / "),
          ]
        : [];
    });
  const output = found?.[0] ?? id;
  return entity.kind === "semantics"
    ? output
    : fill(
        t(
          entity.kind === "measure"
            ? "measureOf"
            : entity.kind === "question"
              ? "questionOf"
              : "relationshipOf",
        ),
        { name: output },
      );
}

function ChangeItem({
  entity,
  views,
  selected,
  conflict,
  onSelect,
}: {
  entity: EntityChange;
  views?: Record<Side, VersionView>;
  selected: boolean;
  conflict: boolean;
  onSelect: (id: string) => void;
}) {
  const t = useT();
  const status = displayStatus(entity);
  const lines = describeChange(entity, t, views).slice(0, 2);
  const place = entityPlace(entity, views);
  const output = definedOutput(entity, views, t);
  return (
    <li>
      <button
        type="button"
        className={`change-item ${status}${selected ? " active" : ""}`}
        aria-pressed={selected}
        onClick={() => onSelect(entity.id)}
      >
        <span className="change-item-icon">
          <EntityIcon entity={entity} views={views} size={16} />
        </span>
        <span className="change-item-text">
          <span className="change-item-title">
            <strong title={entity.name}>{elementName(entity, place, t)}</strong>
            <StatusChip status={status} conflict={conflict} />
          </span>
          {place && (
            <small className="muted">
              {t("insideComponent").replace("{name}", place)}
            </small>
          )}
          {output && <small className="muted">{output}</small>}
          {lines.map((line) => (
            <small className="change-line" key={line.fields.join("|")}>
              <ChangeValues line={line} />
            </small>
          ))}
        </span>
      </button>
    </li>
  );
}

const GROUPS: { key: ReturnType<typeof changeGroup>; title: TranslationKey }[] =
  [
    { key: "processing", title: "changeGroupProcessing" },
    { key: "documentation", title: "changeGroupDocumentation" },
    { key: "layout", title: "changeGroupLayout" },
  ];

/** The changes of a comparison in words, grouped by what they change. */
export default function ComparisonChanges({
  title,
  summary,
  entities,
  views,
  selected,
  conflicts,
  moves,
  onMoves,
  onSelect,
  children,
}: {
  title: string;
  /** A sentence over the list, such as the counts of changes. */
  summary: ReactNode;
  /** The changes listed, already filtered and ordered. */
  entities: EntityChange[];
  views?: Record<Side, VersionView>;
  selected: string | null;
  conflicts: Set<string>;
  /** Whether moves count as changes. */
  moves: boolean;
  onMoves: (shown: boolean) => void;
  onSelect: (id: string) => void;
  /** Shown before the changes, such as the conflicts of a merge. */
  children?: ReactNode;
}) {
  const t = useT();
  const moved = entities.filter((entity) => changeGroup(entity) === "layout");
  return (
    <aside className="comparison-panel comparison-changes" aria-label={title}>
      <header className="comparison-panel-title">
        <h2>{title}</h2>
        {/* An empty list says so itself. */}
        {entities.length > 0 && <p>{summary}</p>}
      </header>
      <div className="comparison-panel-body">
        {children}
        {/* Conflicts alone are differences too. */}
        {entities.length === 0 && !children && (
          <p className="muted comparison-empty">{t("noDifferences")}</p>
        )}
        {GROUPS.filter((group) => group.key !== "layout").map((group) => {
          const items = entities.filter(
            (entity) => changeGroup(entity) === group.key,
          );
          return (
            items.length > 0 && (
              <section key={group.key} className="change-group">
                <h3>
                  {t(group.title)}{" "}
                  <span className="counter">{items.length}</span>
                </h3>
                <ul>
                  {items.map((entity) => (
                    <ChangeItem
                      key={entity.id}
                      entity={entity}
                      views={views}
                      selected={entity.id === selected}
                      conflict={conflicts.has(entity.id)}
                      onSelect={onSelect}
                    />
                  ))}
                </ul>
              </section>
            )
          );
        })}
        <section className="change-group layout">
          <label className="change-moves">
            <input
              type="checkbox"
              checked={moves}
              onChange={(event) => onMoves(event.target.checked)}
            />{" "}
            {t("showMoves")}
          </label>
          {moves && moved.length > 0 && (
            <details open>
              <summary>
                <ChevronDown size={13} aria-hidden="true" />
                {countLabel(t, moved.length, "movedOne", "movedMany")}
              </summary>
              <ul>
                {moved.map((entity) => (
                  <ChangeItem
                    key={entity.id}
                    entity={entity}
                    views={views}
                    selected={entity.id === selected}
                    conflict={false}
                    onSelect={onSelect}
                  />
                ))}
              </ul>
            </details>
          )}
        </section>
      </div>
    </aside>
  );
}
