import { History, Maximize2, X } from "lucide-react";
import { lazy, Suspense, useState, type ReactNode } from "react";
import { Link } from "react-router";
import {
  EntityIcon,
  StatusChip,
  ChangeValues,
  definedOutput,
  entityPlace,
} from "./ComparisonChanges";
import {
  describeChange,
  elementName,
  displayStatus,
  isLongText,
  pathValue,
  valueText,
  versionInterface,
  type Side,
  type VersionView,
} from "./comparisonModel";
import type { EntityChange } from "./gitTypes";
import { useT } from "./i18n";
import { Modal } from "./modals";
import { projectFileLanguage } from "./projectFiles";
import type { FlowNode, Json } from "./types";
import { usageText } from "./variables";

const CodeDiff = lazy(() =>
  import("./Editor").then((module) => ({ default: module.CodeDiff })),
);

/** The code of an element in each version, when it has some. */
function codeOf(entity: EntityChange) {
  const text = (value: unknown) =>
    value === null || value === undefined
      ? ""
      : typeof value === "string"
        ? value
        : JSON.stringify(value, null, 2);
  if (entity.kind === "template" || entity.kind === "file")
    return {
      before: text(entity.before),
      after: text(entity.after),
      language: projectFileLanguage(entity.file),
    };
  if (
    entity.kind === "documentation" &&
    (typeof entity.before === "string" || typeof entity.after === "string")
  ) {
    const before = text(entity.before);
    const after = text(entity.after);
    // Short descriptions already read in full beside their label.
    return isLongText(before) || isLongText(after)
      ? { before, after, language: "markdown" }
      : null;
  }
  if (entity.kind !== "node") return null;
  const before = pathValue(entity.before, "sql");
  const after = pathValue(entity.after, "sql");
  if (typeof before !== "string" && typeof after !== "string") return null;
  const python = (entity.after ?? entity.before) as FlowNode | null;
  return {
    before: text(before),
    after: text(after),
    language: python?.language === "python" ? "python" : "sql",
  };
}

/** The code before and after, in the panel, or as wide as the window. */
function CodeChange({
  code,
  name,
}: {
  code: { before: string; after: string; language: string };
  name: string;
}) {
  const t = useT();
  const [shown, setShown] = useState(false);
  const [wide, setWide] = useState(false);
  const diff = (
    <Suspense fallback={<p className="muted">{t("loading")}</p>}>
      <CodeDiff
        before={code.before}
        after={code.after}
        language={code.language}
        originalLabel={t("before")}
        modifiedLabel={t("after")}
      />
    </Suspense>
  );
  return (
    <section className="comparison-code">
      <div className="row gap">
        <button
          type="button"
          className="button secondary small"
          aria-expanded={shown}
          onClick={() => setShown(!shown)}
        >
          {t(shown ? "hideCodeChange" : "showCodeChange")}
        </button>
        {shown && (
          <button
            type="button"
            className="button secondary small"
            onClick={() => setWide(true)}
          >
            <Maximize2 size={13} aria-hidden="true" /> {t("expand")}
          </button>
        )}
      </div>
      {shown && !wide && diff}
      {wide && (
        <Modal title={name} wide onClose={() => setWide(false)}>
          {diff}
        </Modal>
      )}
    </section>
  );
}

/** The parameters of an added or removed node, as its inspector lists them. */
function NodeParameters({
  entity,
  views,
}: {
  entity: EntityChange;
  views?: Record<Side, VersionView>;
}) {
  const t = useT();
  const side: Side = entity.after ? "after" : "before";
  const node = entity[side] as FlowNode | null;
  const params = Object.entries(node?.params || {});
  if (!node || !params.length) return null;
  const parameters = views
    ? versionInterface(views[side], node, entity.scope).parameters
    : [];
  return (
    <dl className="element-values">
      <dt className="element-values-title">{t("parameters")}</dt>
      {params.map(([name, value]) => (
        <div key={name}>
          <dt>{parameters?.find((p) => p.name === name)?.label || name}</dt>
          <dd>{valueText(value as Json)}</dd>
        </div>
      ))}
    </dl>
  );
}

/** What changed in the selected element, in words first, its code and raw values on demand. */
export function ElementDetails({
  entity,
  views,
  conflict,
  impacted,
  historyUrl,
  versions,
  onClose,
}: {
  entity: EntityChange;
  views?: Record<Side, VersionView>;
  conflict: boolean;
  /** An upstream processing change may change its results. */
  impacted: boolean;
  /** The element's history, for the elements Git can follow. */
  historyUrl?: string;
  /** The names of the versions compared, for added and removed elements. */
  versions: { before: string; after: string };
  onClose: () => void;
}) {
  const t = useT();
  const status = displayStatus(entity);
  const lines = describeChange(entity, t, views);
  const code = codeOf(entity);
  const place = entityPlace(entity, views);
  const output = definedOutput(entity, views, t);
  return (
    <aside
      className="comparison-panel comparison-details"
      aria-label={t("changeDetails")}
    >
      <header className="comparison-panel-title row">
        <span className="change-item-icon">
          <EntityIcon entity={entity} views={views} size={18} />
        </span>
        <div className="panel-heading">
          <h2 title={entity.name}>{elementName(entity, place, t)}</h2>
          <span>
            <StatusChip status={status} conflict={conflict} />
            {place && (
              <small className="muted">
                {" "}
                {t("insideComponent").replace("{name}", place)}
              </small>
            )}
            {output && <small className="muted"> {output}</small>}
          </span>
        </div>
        <button
          type="button"
          className="icon"
          aria-label={t("close")}
          title={t("close")}
          onClick={onClose}
        >
          <X size={16} />
        </button>
      </header>
      <div className="comparison-panel-body">
        {status === "added" && (
          <p>{t("elementAddedIn").replace("{version}", versions.after)}</p>
        )}
        {status === "removed" && (
          <p>{t("elementRemovedIn").replace("{version}", versions.after)}</p>
        )}
        {status === "unchanged" && !conflict && (
          <p className="muted">{t("elementUnchanged")}</p>
        )}
        {impacted && <p className="notice">{t("mayChangeHint")}</p>}
        {conflict && <p className="notice warning">{t("conflictOnElement")}</p>}
        {lines.length > 0 && (
          <ul className="comparison-lines">
            {lines.map((line) => (
              <li key={line.fields.join("|")}>
                <ChangeValues line={line} />
              </li>
            ))}
          </ul>
        )}
        {(status === "added" || status === "removed") && (
          <NodeParameters entity={entity} views={views} />
        )}
        {code && code.before !== code.after && (
          <CodeChange code={code} name={entity.name} />
        )}
        {entity.kind === "variable" && (
          <p className="comparison-usages">
            <strong>{t("usedBy")}</strong>:{" "}
            {entity.usages?.length
              ? entity.usages.map((usage) => usageText(usage, t)).join(", ")
              : t("notUsed")}
          </p>
        )}
        {historyUrl && (
          <Link className="button secondary small" to={historyUrl}>
            <History size={13} aria-hidden="true" /> {t("elementHistory")}
          </Link>
        )}
        <details className="comparison-technical">
          <summary>{t("technicalDetails")}</summary>
          <p className="muted">
            <code>{entity.id}</code> · <code>{entity.file}</code>
          </p>
          {entity.fields.length > 0 && (
            <p className="muted">
              {t("changedFields")}:{" "}
              {entity.fields.map((field) => (
                <code key={field}>{field.replaceAll("/", ".")} </code>
              ))}
            </p>
          )}
          {entity.kind !== "template" && entity.kind !== "file" && (
            <div className="git-wiring">
              {(["before", "after"] as const).map((side) => (
                <section key={side}>
                  <h4>{t(side)}</h4>
                  <pre>
                    {entity[side] === null
                      ? "—"
                      : JSON.stringify(entity[side], null, 2)}
                  </pre>
                </section>
              ))}
            </div>
          )}
        </details>
      </div>
    </aside>
  );
}

/** The right panel when nothing is selected: what the comparison or the merge amounts to. */
export function ComparisonOverview({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  return (
    <aside className="comparison-panel comparison-details" aria-label={title}>
      <header className="comparison-panel-title">
        <h2>{title}</h2>
      </header>
      <div className="comparison-panel-body">{children}</div>
    </aside>
  );
}
