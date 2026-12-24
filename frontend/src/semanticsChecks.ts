import { api, errorDetail, send } from "./api";
import { codeOf } from "./problems";
import type {
  MeasureCheck,
  Relationship,
  RelationshipCheck,
} from "./semantics";

type Output = { node: string; port: string };
const path = (worktree: string, kind: string) =>
  `/worktrees/${encodeURIComponent(worktree)}/semantics/${kind}`;

/** What a formula reads, and with `compute` its value on the copy readers get. */
export const checkMeasure = (
  worktree: string,
  { node, port }: Output,
  formula: string,
  compute = false,
  signal?: AbortSignal,
) =>
  api<MeasureCheck>(path(worktree, "measure"), {
    ...send({ node, port, formula, compute }),
    signal,
  });

/** The rows that find one in the other dataset, or an error when some would be repeated. */
export const checkRelationship = (
  worktree: string,
  { node, port }: Output,
  { dataset, columns }: Relationship,
) =>
  api<RelationshipCheck>(
    path(worktree, "relationship"),
    send({ node, port, dataset, columns }),
  );

/** What the copies cannot tell yet: the next update brings the data or the column. */
const UNKNOWN = [
  "published_dataset_waiting",
  "published_copy_missing",
  "relationship_unknown_column",
];

/**
 * Check a relationship before it is saved: one that repeats rows is refused,
 * and one that the copies cannot check yet is accepted without a measurement.
 */
export async function acceptedMatch(
  worktree: string,
  output: Output,
  relationship: Relationship,
) {
  try {
    return await checkRelationship(worktree, output, relationship);
  } catch (error) {
    if (UNKNOWN.includes(codeOf(errorDetail(error))?.code ?? "")) return null;
    throw error;
  }
}
