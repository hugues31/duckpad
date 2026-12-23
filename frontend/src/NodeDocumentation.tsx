import { Database, Folder } from "lucide-react";
import { useRef, useState } from "react";
import { useSaveShortcut } from "./useSaveShortcut";
import { retainedConflict } from "./api";
import {
  resourceDisplayName,
  type ResolvedOutput,
} from "./columnDocumentation";
import DescriptionOriginLine from "./DescriptionOrigin";
import { useT } from "./i18n";
import {
  DatasetDescription,
  sharedDatasetEditContext,
} from "./OutputDescriptions";
import { outputKey } from "./results";
import { useIdleSave, useRevisionDraft } from "./useRevisionDraft";
import type { Documentation, Snapshot } from "./types";
import { readableDocumentation } from "./readableDocumentation";

/**
 * The node's own documentation, plus the resolved source resource description
 * when inspecting a connection-backed source node.
 */
export default function NodeDocumentation({
  snapshot,
  fullNode,
  port = "result",
  resolvedOutput,
  resolvedStale,
  onSave,
  onOpenColumns,
}: {
  snapshot: Snapshot;
  fullNode: string;
  port?: string;
  resolvedOutput?: ResolvedOutput;
  resolvedStale?: boolean;
  onSave: (
    change: (documentation: Documentation) => void,
    base: Snapshot,
  ) => Promise<Snapshot>;
  onOpenColumns?: () => void;
}) {
  const t = useT();
  const editor = useRef<HTMLTextAreaElement>(null);
  const [error, setError] = useState("");
  const editable =
    !snapshot.worktree.read_only &&
    (snapshot.role === "admin" || snapshot.role === "editor");
  const docs = readableDocumentation(snapshot.bundle);
  const current = docs.nodes?.[fullNode] || "";
  // Notes are saved after a pause in typing, on blur, and when the tab closes.
  const { draft, dirty, update, persist, rejected, rejection } =
    useRevisionDraft(
      current,
      snapshot,
      (text, base) =>
        onSave((value) => {
          (value.nodes ??= {})[fullNode] = text;
        }, base),
      { autosave: editable },
    );
  async function save() {
    if (!editable) return;
    setError("");
    try {
      await persist();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  useIdleSave(draft, dirty && editable, () => {
    if (!rejected()) void save();
  });
  useSaveShortcut(() => {
    if (!retainedConflict(rejection())) return save();
  }, editor);

  const key = outputKey({ node: fullNode, port });
  const projectName = snapshot.bundle?.flow?.name || t("projectDocs");
  const saveProjectDocs = editable
    ? (change: (documentation: Documentation) => void) =>
        onSave(change, snapshot)
    : undefined;
  const datasetShared = sharedDatasetEditContext({
    worktree: snapshot.worktree.id,
    outputKey: key,
    resolvedOutput,
    projectName,
    hasProjectDescription: Boolean(docs.datasets?.[key]),
    onSaveDocumentation: saveProjectDocs,
    stale: resolvedStale,
  });

  const describedColumns = resolvedOutput
    ? Object.entries(resolvedOutput.columns).filter(
        ([, col]) => col.description,
      )
    : [];
  const ResourceIcon =
    resolvedOutput?.resource.kind === "file" ? Folder : Database;

  return (
    <>
      <textarea
        ref={editor}
        readOnly={!editable}
        className="documentation-editor"
        aria-label={t("nodeDocs")}
        value={draft}
        placeholder={t("documentationPlaceholder")}
        onChange={(e) => update(() => e.target.value)}
        onBlur={() => void save()}
      />
      {error && <div className="notice error">{error}</div>}
      {resolvedOutput && (
        <section className="inspector-source-docs">
          <div className="inspector-source-docs-head">
            <h4>{t("sourceResourceDocumentation")}</h4>
            {onOpenColumns && (
              <button
                type="button"
                className="text-button small"
                onClick={onOpenColumns}
              >
                {t("openColumnsTab")}
              </button>
            )}
          </div>
          <p className="inspector-source-resource muted small">
            <ResourceIcon size={12} aria-hidden="true" />
            <b>{resolvedOutput.resource.connection_name}</b>
            <span aria-hidden="true">›</span>
            <span>{resourceDisplayName(resolvedOutput.resource)}</span>
          </p>
          <DatasetDescription
            key={key}
            output={key}
            value={docs.datasets?.[key] || ""}
            shared={datasetShared}
            onSave={saveProjectDocs}
          />
          {describedColumns.length > 0 && (
            <>
              <dl className="inspector-source-columns">
                {describedColumns.slice(0, 12).map(([colName, col]) => (
                  <div key={colName} className="inspector-source-column">
                    <dt>
                      <code>{colName}</code>
                    </dt>
                    <dd>
                      <div>{col.description}</div>
                      <DescriptionOriginLine
                        resource={resolvedOutput.resource}
                        resolved={col}
                      />
                    </dd>
                  </div>
                ))}
              </dl>
              {describedColumns.length > 12 && (
                <p className="muted small">
                  {t("moreMessages").replace(
                    "{count}",
                    String(describedColumns.length - 12),
                  )}
                </p>
              )}
            </>
          )}
        </section>
      )}
    </>
  );
}
