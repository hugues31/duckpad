import { useCallback, useState } from "react";
import { api, send, withQuery } from "./api";
import type { Translate } from "./i18n";
import { displayNodeName } from "./nodeNames";
import { outputKey } from "./results";
import type { Snapshot, Statuses } from "./types";
import { useApiResource } from "./useApiResource";
import { readableDocumentation } from "./readableDocumentation";

export type DescriptionOrigin = "project" | "shared" | "database";

export interface SharedResourceInfo {
  connection: string;
  connection_name: string;
  kind: "table" | "file";
  schema: string;
  name: string;
  can_edit_shared: boolean;
  edit_reason: "admins_only" | "project_role" | "read_only" | null;
  project_count?: number;
  other_projects?: { id: string; name: string }[];
  hidden_other_projects?: number;
}

export interface ResolvedText {
  description: string;
  origin: DescriptionOrigin | null;
  project_description: string;
  shared_description: string;
  database_comment: string;
}

export interface ResolvedColumnText extends ResolvedText {
  source_column: string;
}

export interface ResolvedOutput {
  resource: SharedResourceInfo;
  all_passthrough: boolean;
  passthrough_columns: Record<string, string>;
  dataset: ResolvedText;
  columns: Record<string, ResolvedColumnText>;
}

export type Origin = {
  node: string;
  port: string;
  column: string;
  description?: string;
  origin?: DescriptionOrigin;
};
export type InheritedColumns = Record<string, Record<string, Origin>>;

export interface ResolvedDocumentation {
  revision: string;
  shared_revision: number;
  outputs: Record<string, ResolvedOutput>;
  inherited: InheritedColumns;
}

export interface SharedDescriptionEntryPayload {
  target: "resource" | "column";
  column: string;
  description: string;
}

export function saveSharedDescriptions(
  worktree: string,
  resource: SharedResourceInfo,
  entries: SharedDescriptionEntryPayload[],
) {
  return api<{ changed: boolean; shared_revision: number }>(
    `/worktrees/${encodeURIComponent(worktree)}/shared-descriptions`,
    send(
      {
        connection: resource.connection,
        kind: resource.kind,
        schema: resource.schema,
        name: resource.name,
        entries,
      },
      "PUT",
    ),
  );
}

export function resourceDisplayName(resource: SharedResourceInfo): string {
  return resource.kind === "table" && resource.schema
    ? `${resource.schema}.${resource.name}`
    : resource.name;
}

/**
 * Subtitle under "Every project that reads this table/file": names visible other
 * projects and counts the remaining ones without disclosing hidden project names.
 */
export function formatOtherProjects(
  resource: SharedResourceInfo,
  t: Translate,
): string {
  const kept = t("saveScopeKeptWith").replace(
    "{connection}",
    resource.connection_name,
  );
  const visible = (resource.other_projects || []).map((item) => item.name);
  const hidden = resource.hidden_other_projects || 0;
  const shown = visible.slice(0, 3);
  const rest = hidden + Math.max(0, visible.length - shown.length);
  if (shown.length === 0 && rest === 0) return kept;
  let others: string;
  if (shown.length === 0) {
    others =
      rest === 1
        ? t("saveScopeHiddenOnlyOne")
        : t("saveScopeHiddenOnly").replace("{count}", String(rest));
  } else if (rest > 0) {
    others = (
      rest === 1
        ? t("saveScopeOtherAndMoreOne")
        : t("saveScopeOtherAndMore").replace("{count}", String(rest))
    ).replace("{projects}", shown.join(", "));
  } else if (shown.length === 1) {
    others = t("saveScopeOtherOne").replace("{project}", shown[0]);
  } else if (shown.length === 2) {
    others = t("saveScopeOtherTwo")
      .replace("{first}", shown[0])
      .replace("{second}", shown[1]);
  } else {
    others = t("saveScopeOtherList")
      .replace("{projects}", shown.slice(0, -1).join(", "))
      .replace("{last}", shown[shown.length - 1]);
  }
  return `${kept} ${others}`;
}

export function useResolvedDocumentation(
  snapshot: Snapshot,
  environment: string,
  statuses: Statuses,
) {
  const [localVersion, setLocalVersion] = useState(0);
  const hasDescriptions =
    Object.keys(readableDocumentation(snapshot.bundle).columns || {}).length >
    0;
  const hasConnections = (snapshot.connections?.length || 0) > 0;
  const shouldFetch =
    Boolean(snapshot.bundle) && (hasDescriptions || hasConnections);
  const result = useApiResource<ResolvedDocumentation>(
    shouldFetch
      ? withQuery(`/worktrees/${snapshot.worktree.id}/documentation/resolved`, {
          environment,
        })
      : null,
    {
      refresh: JSON.stringify([
        snapshot.revision,
        snapshot.shared_descriptions_revision ?? 0,
        localVersion,
        Object.values(statuses.nodes).flatMap((node) =>
          Object.values(node.outputs).map((output) => [
            output.id,
            output.status,
          ]),
        ),
      ]),
    },
  );
  const refresh = useCallback(() => {
    setLocalVersion((value) => value + 1);
  }, []);
  const data =
    result.data?.revision === snapshot.revision ? result.data : undefined;
  return { data, refresh };
}

export function useInheritedColumns(
  snapshot: Snapshot,
  environment: string,
  statuses: Statuses,
) {
  return useResolvedDocumentation(snapshot, environment, statuses).data
    ?.inherited;
}

/** A definition a column takes from the upstream column it carries unchanged. */
export interface InheritedDescription {
  text: string;
  /** The node the definition was written on. */
  node: string;
  /** That node as readers know it, with its output when it is not the default one. */
  source: string;
  /** The column's name there, when a query renamed it on the way. */
  column?: string;
}

export function inheritedDescription(
  snapshot: Snapshot,
  column: string,
  origin: Origin | undefined,
  t: Translate,
): InheritedDescription | undefined {
  if (!origin) return;
  const text =
    origin.description ||
    readableDocumentation(snapshot.bundle).columns?.[outputKey(origin)]?.[
      origin.column
    ];
  if (!text) return;
  const name = displayNodeName(
    snapshot.node_names?.[origin.node],
    origin.node,
    t,
  );
  return {
    text,
    node: origin.node,
    source: origin.port === "result" ? name : `${name} · ${origin.port}`,
    ...(origin.column !== column ? { column: origin.column } : {}),
  };
}
