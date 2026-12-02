import { displayNodeName } from "./nodeNames";
import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import {
  Background,
  Controls,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
} from "@xyflow/react";
import type {
  ChangeCategory,
  ChangeStatus,
  ComparisonReport,
  EdgeChange,
  EntityChange,
  NodeChange,
} from "./gitTypes";
import { useT, useTranslateValue } from "./i18n";
import { projectFileLanguage } from "./projectFiles";
import Select from "./Select";
import type { FlowEdge } from "./types";

type Side = "before" | "after";

const CodeDiff = lazy(() =>
  import("./Editor").then((module) => ({ default: module.CodeDiff })),
);
const SYMBOL: Record<ChangeStatus, string> = {
  added: "+",
  removed: "−",
  modified: "~",
  unchanged: "=",
};
/** A field of a compared object or array; nothing for other values. */
const fieldOf = (value: unknown, field: string): unknown =>
  typeof value === "object" && value !== null
    ? (value as Record<string, unknown>)[field]
    : undefined;
const pathValue = (value: unknown, path: string): unknown =>
  path === "value" && (value === null || typeof value !== "object")
    ? value
    : path.split("/").reduce(fieldOf, value);
const valueText = (value: unknown) =>
  value === undefined || value === null
    ? "—"
    : typeof value === "string"
      ? value
      : JSON.stringify(value, null, 2);

/** "params.condition: a → b" for one changed value; texts and objects stay in the detail. */
function ChangeSummary({ entity }: { entity: EntityChange }) {
  if (entity.status !== "modified" || entity.fields.length !== 1) return null;
  const [field] = entity.fields;
  const values = [entity.before, entity.after].map((value) =>
    pathValue(value, field),
  );
  if (
    field === "sql" ||
    values.some(
      (value) =>
        (typeof value === "object" && value !== null) ||
        (typeof value === "string" && value.includes("\n")),
    )
  )
    return null;
  const text = `${field.replaceAll("/", ".")}: ${values.map(valueText).join(" → ")}`;
  return (
    <small className="change-summary" title={text}>
      {text}
    </small>
  );
}

function visibleFields(entity: EntityChange) {
  if (entity.status === "modified") return entity.fields;
  const value = entity.after ?? entity.before;
  return value !== null && typeof value === "object"
    ? Object.keys(value).sort()
    : ["value"];
}

function ComparisonGraph({
  entities,
  scope,
  selected,
  onSelect,
}: {
  entities: EntityChange[];
  scope: string;
  selected: string;
  onSelect: (id: string) => void;
}) {
  const t = useT();
  const { fitView } = useReactFlow();
  const nodes = useMemo(
    () =>
      entities
        .filter((e): e is NodeChange => e.kind === "node" && e.scope === scope)
        .map((e, index) => {
          const node = e.after || e.before;
          return {
            id: e.id,
            position: node?.position || {
              x: (index % 4) * 210,
              y: Math.floor(index / 4) * 100,
            },
            selected: e.id === selected,
            className: `comparison-node change-${e.status}`,
            sourcePosition: Position.Right,
            targetPosition: Position.Left,
            data: { label: `${SYMBOL[e.status]} ${e.name} · ${t(e.status)}` },
          };
        }),
    [entities, scope, selected, t],
  );
  const edges = useMemo(
    () =>
      entities
        .filter((e): e is EdgeChange => e.kind === "edge" && e.scope === scope)
        .flatMap((e) => {
          const versions: [Side, FlowEdge | null][] =
            e.status === "modified"
              ? [
                  ["before", e.before],
                  ["after", e.after],
                ]
              : [
                  [
                    e.status === "removed" ? "before" : "after",
                    e.after || e.before,
                  ],
                ];
          return versions
            .filter((version): version is [Side, FlowEdge] => !!version[1])
            .map(([side, value]) => ({
              id: `${e.id}/${side}`,
              source: `${scope ? scope + "/" : ""}node/${value.source}`,
              target: `${scope ? scope + "/" : ""}node/${value.target}`,
              data: { entity: e.id },
              label: `${SYMBOL[e.status]} ${value.sourceHandle} → ${value.targetHandle} (${t(side)})`,
              selected: selected === e.id,
              style: {
                stroke:
                  e.status === "added"
                    ? "var(--success)"
                    : e.status === "removed"
                      ? "var(--danger)"
                      : "var(--muted)",
                strokeDasharray: side === "before" ? "6 4" : undefined,
                strokeWidth: selected === e.id ? 3 : 1.5,
              },
            }));
        }),
    [entities, scope, selected, t],
  );
  useEffect(() => {
    const timer = setTimeout(
      () => fitView({ padding: "8.3333%", maxZoom: 1 }),
      50,
    );
    return () => clearTimeout(timer);
  }, [scope, entities, fitView]);
  return (
    <div className="comparison-graph" aria-label={t("readOnlyGraph")}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodesDraggable={false}
        nodesConnectable={false}
        deleteKeyCode={null}
        onNodeClick={(_, node) => onSelect(node.id)}
        onEdgeClick={(_, edge) => onSelect(edge.data!.entity)}
        fitView
        fitViewOptions={{ padding: "8.3333%", maxZoom: 1 }}
        ariaLabelConfig={{
          "controls.ariaLabel": t("canvasControls"),
          "controls.zoomIn.ariaLabel": t("zoomIn"),
          "controls.zoomOut.ariaLabel": t("zoomOut"),
          "controls.fitView.ariaLabel": t("fitView"),
          "node.a11yDescription.default": t("readOnlyGraph"),
          "edge.a11yDescription.default": t("readOnlyGraph"),
        }}
        minZoom={0.1}
        proOptions={{ hideAttribution: true }}
      >
        <Background />
        <Controls showInteractive={false} />
      </ReactFlow>
      <button
        type="button"
        className="button secondary small comparison-focus"
        onClick={() => {
          const node = nodes.find((n) => n.id === selected);
          const edge = edges.find((e) => e.data.entity === selected);
          fitView({
            nodes: node
              ? [node]
              : edge
                ? nodes.filter(
                    (n) => n.id === edge.source || n.id === edge.target,
                  )
                : nodes,
            padding: "16.6667%",
            maxZoom: 1.4,
          });
        }}
      >
        {t("focusChange")}
      </button>
    </div>
  );
}

/** The filters of the change list, kept for the browser session. */
interface Filters {
  only: boolean;
  category: ChangeCategory | "all";
  search: string;
}

export default function ComparisonView({
  report,
  storageKey,
  onHistory,
}: {
  report: ComparisonReport;
  storageKey: string;
  onHistory?: (entity: string) => void;
}) {
  const t = useT();
  const translateValue = useTranslateValue();
  const [filters, setFilters] = useState<Filters>(() => {
    try {
      return {
        only: true,
        category: "all",
        search: "",
        ...JSON.parse(sessionStorage.getItem(storageKey) || "{}"),
      };
    } catch {
      return { only: true, category: "all", search: "" };
    }
  });
  const [selected, setSelected] = useState("");
  const [scope, setScope] = useState("");
  useEffect(() => {
    sessionStorage.setItem(storageKey, JSON.stringify(filters));
  }, [storageKey, filters]);
  const entities = report.entities;
  if (
    scope &&
    !entities.some(
      (entity) => entity.kind === "component" && entity.id === scope,
    )
  )
    setScope("");
  const filtered = entities.filter(
    (e) =>
      (!filters.only || e.status !== "unchanged") &&
      (filters.category === "all" || e.categories.includes(filters.category)) &&
      `${e.name} ${e.id} ${e.fields.join(" ")}`
        .toLowerCase()
        .includes(filters.search.toLowerCase()),
  );
  const active = entities.find((e) => e.id === selected) || filtered[0];
  const choose = (id: string) => {
    setSelected(id);
    const entity = entities.find((e) => e.id === id);
    if (entity) setScope(entity.scope);
  };
  const index = filtered.findIndex((e) => e.id === active?.id);
  return (
    <div className="comparison-view">
      <div className="git-controls">
        <label>
          <input
            type="checkbox"
            checked={filters.only}
            onChange={(e) => setFilters({ ...filters, only: e.target.checked })}
          />{" "}
          {t("onlyChanges")}
        </label>
        <label>
          {t("changeCategory")}{" "}
          <Select
            aria-label={t("changeCategory")}
            value={filters.category}
            onChange={(e) =>
              setFilters({
                ...filters,
                category: e.target.value as Filters["category"],
              })
            }
          >
            {(["all", "processing", "documentation", "layout"] as const).map(
              (c) => (
                <option key={c} value={c}>
                  {t(c)}
                  {c !== "all" ? ` (${report.categories[c] || 0})` : ""}
                </option>
              ),
            )}
          </Select>
        </label>
        <input
          type="search"
          aria-label={t("searchChanges")}
          placeholder={t("searchChanges")}
          value={filters.search}
          onChange={(e) => setFilters({ ...filters, search: e.target.value })}
          // The view can sit in a dialog form, which Enter must not submit.
          onKeyDown={(e) => {
            if (e.key === "Enter") e.preventDefault();
          }}
        />
        <span aria-live="polite">
          {filtered.length} {t("elements")}
        </span>
        <button
          type="button"
          className="button secondary small"
          disabled={index <= 0}
          onClick={() => choose(filtered[index - 1].id)}
        >
          {t("previousChange")}
        </button>
        <button
          type="button"
          className="button secondary small"
          disabled={index < 0 || index >= filtered.length - 1}
          onClick={() => choose(filtered[index + 1].id)}
        >
          {t("nextChange")}
        </button>
      </div>
      <div className="git-legend">
        {(["added", "removed", "modified", "unchanged"] as const).map(
          (status) => (
            <span key={status}>
              {SYMBOL[status]} {t(status)}: {report.counts[status] || 0}
            </span>
          ),
        )}
      </div>
      {report.diagnostics?.map((d, i) => (
        <p className="notice error" key={i}>
          {d.side}: {d.message}
        </p>
      ))}
      <div className="comparison-body">
        <nav className="change-list" aria-label={t("changedElements")}>
          {filtered.length === 0 && <p className="muted">{t("noChanges")}</p>}
          {filtered.map((e) => (
            <button
              type="button"
              key={e.id}
              className={`change-row change-${e.status} ${active?.id === e.id ? "active" : ""}`}
              aria-pressed={active?.id === e.id}
              onClick={() => choose(e.id)}
            >
              <strong>
                {SYMBOL[e.status]} {e.name}
              </strong>
              <small>
                {translateValue(e.kind)} ·{" "}
                {e.categories.map(translateValue).join(", ")}
              </small>
              <small>{e.scope || e.file}</small>
              <ChangeSummary entity={e} />
            </button>
          ))}
        </nav>
        <div className="comparison-detail">
          <label className="git-scope">
            {t("componentScope")}{" "}
            <Select value={scope} onChange={(e) => setScope(e.target.value)}>
              <option value="">{t("flow")}</option>
              {entities
                .filter((e) => e.kind === "component")
                .map((e) => (
                  <option key={e.id} value={e.id}>
                    {e.name} · {e.id}
                  </option>
                ))}
            </Select>
          </label>
          <ReactFlowProvider>
            <ComparisonGraph
              entities={entities}
              scope={scope}
              selected={active?.id || ""}
              onSelect={choose}
            />
          </ReactFlowProvider>
          {active && (
            <section
              className="comparison-inspector"
              aria-label={t("beforeAfter")}
            >
              <div className="row gap">
                <h3>
                  {SYMBOL[active.status]} {active.name}
                </h3>
                {onHistory && (
                  <button
                    type="button"
                    className="button secondary small"
                    onClick={() => onHistory(active.id)}
                  >
                    {t("elementHistory")}
                  </button>
                )}
              </div>

              {active.kind === "template" || active.kind === "file" ? (
                <Suspense fallback={<p>{t("loading")}</p>}>
                  <CodeDiff
                    before={valueText(
                      active.before === null ? "" : active.before,
                    )}
                    after={valueText(active.after === null ? "" : active.after)}
                    language={projectFileLanguage(active.file)}
                  />
                </Suspense>
              ) : (
                <table className="comparison-values">
                  <thead>
                    <tr>
                      <th>{t("field")}</th>
                      <th>{t("before")}</th>
                      <th>{t("after")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleFields(active)
                      .filter(
                        (field) => active.kind !== "node" || field !== "sql",
                      )
                      .map((field) => (
                        <tr key={field}>
                          <th>{field.replaceAll("/", ".")}</th>
                          {[active.before, active.after].map((value, i) => (
                            <td key={i}>
                              <pre>{valueText(pathValue(value, field))}</pre>
                            </td>
                          ))}
                        </tr>
                      ))}
                  </tbody>
                </table>
              )}
              {active.kind === "node" &&
                fieldOf(active.before, "sql") !==
                  fieldOf(active.after, "sql") &&
                [active.before, active.after].some(
                  (value) => typeof fieldOf(value, "sql") === "string",
                ) && (
                  <Suspense fallback={<p>{t("loading")}</p>}>
                    <CodeDiff
                      before={valueText(fieldOf(active.before, "sql") ?? "")}
                      after={valueText(fieldOf(active.after, "sql") ?? "")}
                      language="sql"
                    />
                  </Suspense>
                )}
              <details>
                <summary>{t("gitFullDefinition")}</summary>
                <p className="muted">
                  {active.id} · {active.file}
                </p>
                {/* Code is already shown whole in its diff. */}
                {active.kind !== "template" && active.kind !== "file" && (
                  <div className="git-wiring">
                    <section>
                      <h4>{t("before")}</h4>
                      <pre>{valueText(active.before)}</pre>
                    </section>
                    <section>
                      <h4>{t("after")}</h4>
                      <pre>{valueText(active.after)}</pre>
                    </section>
                  </div>
                )}
              </details>
              {active.kind === "variable" && (
                <p className="comparison-usages">
                  <strong>{t("affectedNodes")}</strong>:{" "}
                  {active.usages?.length
                    ? active.usages
                        .map(
                          (usage) =>
                            `${displayNodeName(usage.name, usage.label, t)} (${usage.param})`,
                        )
                        .join(", ")
                    : t("notUsed")}
                </p>
              )}
            </section>
          )}
        </div>
      </div>
      {report.impact && (
        <details className="git-impact">
          <summary>
            {t("potentialImpact")} ·{" "}
            {t(
              report.impact.status === "partial"
                ? "analysisPartial"
                : report.impact.status,
            )}{" "}
            · {report.impact.downstream.length} {t("downstreamElements")}
          </summary>
          <p>
            {t(
              report.impact.status === "not_applicable"
                ? "noProcessingImpact"
                : "staticImpactHint",
            )}
          </p>
          <p>
            <strong>{t("directChanges")}</strong>:{" "}
            {report.impact.direct.join(", ") || "—"}
          </p>
          <p>
            <strong>{t("downstreamElements")}</strong>:{" "}
            {report.impact.downstream.join(", ") || "—"}
          </p>
          {report.impact.diagnostics.map((d, i) => (
            <p key={i}>
              {d.node}: {d.message}
            </p>
          ))}
          <div className="git-wiring">
            {(["before", "after"] as const).map((side) => (
              <section key={side}>
                <h4>
                  {t(side)} · {t("wiring")}
                </h4>
                {report.impact[`${side}_wiring`].map((edge) => (
                  <p key={edge.id}>
                    <code>
                      {edge.source}.{edge.sourceHandle} → {edge.target}.
                      {edge.targetHandle}
                    </code>
                  </p>
                ))}
                <h4>{t("instanceScopes")}</h4>
                <pre>
                  {JSON.stringify(report.impact[`${side}_scopes`], null, 2)}
                </pre>
              </section>
            ))}
          </div>
        </details>
      )}
    </div>
  );
}
