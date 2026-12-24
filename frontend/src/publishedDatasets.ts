import { useSyncExternalStore } from "react";
import { nodeInterface } from "./graph";
import { localDefinitions, nodeLocation } from "./nodeCode";
import type { NodeName } from "./nodeNames";
import type { VerifiedQuestion } from "./questions";
import type { PublishedSemantics } from "./semantics";
import type {
  Column,
  Environment,
  ErrorDetail,
  Json,
  ProjectRole,
  Snapshot,
} from "./types";

export type DatasetAccess = "members" | "everyone";

/** An output of a project that people read in the catalog. */
export interface PublishedOutput {
  id: string;
  name: string;
  node: string;
  port: string;
  access: DatasetAccess;
}

/** A published dataset as the catalog lists it; the project only for its members. */
export interface PublishedDatasetSummary {
  id: string;
  name: string;
  project: { id: string; name: string } | null;
  /** No run has updated it yet. */
  waiting: boolean;
  /** Its last update failed: readers keep the previous copy. */
  failed: boolean;
}

/** The copy readers get, with the run it comes from. */
export interface PublishedData {
  id: string;
  count: number;
  size: number;
  updated: string;
  run: string;
  commit: string;
  branch: string;
  tag: string | null;
  job: { slug: string; name: string } | null;
  launch_values: Record<string, Json>;
  tests: { name: string; status: string }[];
}

/** A dataset page. The optional fields are only sent to members of its project. */
export interface PublishedDataset extends PublishedSemantics {
  id: string;
  name: string;
  access: DatasetAccess;
  revision: string;
  role: ProjectRole | null;
  description: string;
  columns: (Column & { description: string })[];
  /** Accounts outside the project only get those that nothing puts in doubt. */
  questions: VerifiedQuestion[];
  environment: Environment | null;
  environment_name: string | null;
  data: PublishedData | null;
  failure: {
    at: string;
    error?: string;
    error_detail?: ErrorDetail | null;
    run?: string | null;
  } | null;
  project: { id: string; name: string; worktree: string } | null;
  node?: string;
  port?: string;
  /** The main branch no longer has this output. */
  output_missing?: boolean;
  /** Columns that appeared after the publication: excluded until someone shows them. */
  new_columns?: string[];
  hidden_columns?: string[];
  /** Columns someone showed, which the next update adds to the copy. */
  expected_columns?: string[];
}

/** Why an output cannot be published as it is. */
export type PublicationRefusal =
  | { code: "published_output_unmerged" }
  | {
      code: "published_output_partitioned";
      collectors: { node: string; name: NodeName }[];
    };

export interface ProposedColumn extends Column {
  description: string;
  /** The connection its description comes from, if any. */
  described_by: string | null;
}

/** What the Publish dialog shows for an output. */
export interface PublicationProposal {
  dataset: {
    id: string;
    name: string;
    access: DatasetAccess;
    shown: string[];
    hidden: string[];
    revision: string;
  } | null;
  can_publish: boolean;
  can_open: boolean;
  environment: Environment | null;
  refused: PublicationRefusal | null;
  description?: string;
  columns?: ProposedColumn[];
  last_run?: {
    id: string;
    status: string;
    finished: string | null;
    count: number | null;
  } | null;
  /** The columns that a test proves unique. */
  key?: { columns: string[]; test: string; passed: boolean } | null;
  /** How many measures are defined, and how many the nodes after the output suggest. */
  semantics?: {
    measures: number;
    suggested: number;
    nodes: { node: string; name: NodeName }[];
  };
}

let version = 0;
const listeners = new Set<() => void>();

/** Reload what the mounted views know of published datasets. */
export function notifyPublishedDatasetsChanged() {
  version += 1;
  for (const listener of listeners) listener();
}

export const usePublishedDatasetsVersion = () =>
  useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => version,
  );

/** The catalog page of a published dataset. */
export const publishedDatasetUrl = (id: string) =>
  `/catalog?${new URLSearchParams({ dataset: id })}`;

export const canEditDataset = (role: ProjectRole | null) =>
  role === "editor" || role === "admin";

/**
 * The permanent identifier derived from a name, such as `order_margin` for
 * "Order margin", or "" for a name without a letter from a to z.
 */
export const datasetIdentifier = (name: string) =>
  name
    .normalize("NFKD")
    .replace(/\p{Mark}/gu, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^[_0-9]+/, "")
    .slice(0, 80)
    .replace(/_+$/, "");

/** What readers who cannot ask the author need: shown before publishing, never required. */
export interface Readiness {
  described: number;
  total: number;
  /** Connections whose shared descriptions are used, with how many columns each describes. */
  sources: { name: string; count: number }[];
  /** The tested key, only when readers get all its columns. */
  key: { columns: string[]; test: string } | null;
}

export function readiness(
  columns: readonly ProposedColumn[],
  shown: readonly string[],
  key: PublicationProposal["key"],
): Readiness {
  const visible = columns.filter((column) => shown.includes(column.name));
  const described = visible.filter((column) => column.description.trim());
  const sources = new Map<string, number>();
  for (const { described_by: name } of described)
    if (name) sources.set(name, (sources.get(name) ?? 0) + 1);
  return {
    described: described.length,
    total: visible.length,
    sources: [...sources].map(([name, count]) => ({ name, count })),
    key:
      key?.passed && key.columns.every((name) => shown.includes(name))
        ? { columns: key.columns, test: key.test }
        : null,
  };
}

/**
 * Whether the project files on screen have an output, or null while they do not
 * tell: invalid files, or code that does not parse in the middle of an edit.
 */
export function hasOutput(snapshot: Snapshot, node: string, port: string) {
  const { bundle } = snapshot;
  if (!bundle) return null;
  const location = nodeLocation(bundle, node);
  if (!location) return false;
  const signature = nodeInterface(
    location.node,
    snapshot.parsed_templates,
    bundle.components,
    localDefinitions(snapshot, location.parent),
  );
  const { definition } = signature;
  if (!definition || ("error" in definition && definition.error)) return null;
  return signature.outputs.includes(port);
}
