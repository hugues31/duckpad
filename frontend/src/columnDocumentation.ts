import { withQuery } from "./api";
import type { Translate } from "./i18n";
import { displayNodeName } from "./nodeNames";
import { outputKey } from "./results";
import type { Snapshot, Statuses } from "./types";
import { useApiResource } from "./useApiResource";
import { readableDocumentation } from "./readableDocumentation";

type Origin = { node: string; port: string; column: string };
export type InheritedColumns = Record<string, Record<string, Origin>>;

export function useInheritedColumns(
  snapshot: Snapshot,
  environment: string,
  statuses: Statuses,
) {
  const hasDescriptions =
    Object.keys(readableDocumentation(snapshot.bundle).columns || {}).length >
    0;
  const result = useApiResource<{
    revision: string;
    columns: InheritedColumns;
  }>(
    hasDescriptions
      ? withQuery(
          `/worktrees/${snapshot.worktree.id}/documentation/inherited-columns`,
          { environment },
        )
      : null,
    {
      refresh: JSON.stringify([
        snapshot.revision,
        Object.values(statuses.nodes).flatMap((node) =>
          Object.values(node.outputs).map((output) => [
            output.id,
            output.status,
          ]),
        ),
      ]),
    },
  );
  return result.data?.revision === snapshot.revision
    ? result.data?.columns
    : undefined;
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
  const text = readableDocumentation(snapshot.bundle).columns?.[
    outputKey(origin)
  ]?.[origin.column];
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
