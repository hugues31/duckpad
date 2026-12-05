import { withQuery } from "./api";
import { outputKey } from "./results";
import type { Snapshot, Statuses } from "./types";
import { useApiResource } from "./useApiResource";

type Origin = { node: string; port: string; column: string };
export type InheritedColumns = Record<string, Record<string, Origin>>;

export function useInheritedColumns(
  snapshot: Snapshot,
  environment: string,
  statuses: Statuses,
) {
  const hasDescriptions =
    Object.keys(snapshot.bundle?.documentation.columns || {}).length > 0;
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

export function inheritedDescription(snapshot: Snapshot, origin?: Origin) {
  if (!origin) return;
  const text =
    snapshot.bundle?.documentation.columns?.[outputKey(origin)]?.[
      origin.column
    ];
  if (text)
    return {
      text,
      source: `${origin.node} / ${origin.port} / ${origin.column}`,
    };
}
