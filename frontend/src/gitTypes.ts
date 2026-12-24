import type { NodeNames } from "./nodeNames";
import type {
  Diagnostic,
  ErrorDetail,
  FlowEdge,
  Json,
  VariableUsage,
} from "./types";

export type ChangeStatus = "added" | "removed" | "modified" | "unchanged";
export type ChangeCategory = "processing" | "documentation" | "layout";

/** An element of the project definitions, compared between two versions. */
interface Change<Kind extends string, Value> {
  id: string;
  kind: Kind;
  name: string;
  file: string;
  /** The component graph holding the element, or "" for the flow. */
  scope: string;
  /** The value in each version, or null where the element is absent. */
  before: Value | null;
  after: Value | null;
  status: ChangeStatus;
  /** Paths of the changed fields. */
  fields: string[];
  categories: ChangeCategory[];
}

/** A node as the comparison graph reads it; other fields are only listed. */
export type NodeChange = Change<
  "node",
  { position?: { x: number; y: number } }
>;
export type EdgeChange = Change<"edge", FlowEdge>;
/**
 * A compared element. Templates hold their SQL text; files hold their text, or
 * the value of a file that is not a valid definition; other elements hold
 * their definition.
 */
export type EntityChange =
  | NodeChange
  | EdgeChange
  | Change<"template", string>
  | (Change<"variable", Json> & { usages?: VariableUsage[] })
  | Change<"flow" | "component" | "documentation" | "file", Json>
  /** What a published dataset means, by output in semantics.json. */
  | Change<"measure" | "relationship" | "question" | "semantics", Json>;

/** The leaf node and port behind each port of a component instance. */
interface Boundary {
  inputs: Record<string, [node: string, port: string]>;
  outputs: Record<string, [node: string, port: string]>;
}

/** Static dependencies of the processing changes, without reading any source. */
interface Impact {
  status: "partial" | "not_applicable";
  reason: string;
  /** Node instances whose processing or wiring changed. */
  direct: string[];
  downstream: string[];
  /** Expansion errors, or the comparison diagnostics when files are malformed. */
  diagnostics: { node?: string; side?: "before" | "after"; message: string }[];
  before_wiring: FlowEdge[];
  after_wiring: FlowEdge[];
  /** Boundary ports of each component instance, shown as JSON. */
  before_scopes: Record<string, Boundary>;
  after_scopes: Record<string, Boundary>;
}

export interface ComparisonReport {
  entities: EntityChange[];
  counts: Partial<Record<ChangeStatus, number>>;
  categories: Record<ChangeCategory, number>;
  diagnostics: { side?: "before" | "after"; message: string }[];
  impact: Impact;
}

/** One side of a comparison: a commit, frozen working files or the empty tree. */
interface Revision {
  /** The resolved revision, which compares the same files again. */
  ref: string;
  name: string;
  /** The commit, or the HEAD of frozen files; null for the empty tree. */
  commit: string | null;
  parents: string[];
  /** Commit details, absent for the empty tree. */
  author?: string;
  assistant?: string;
  date?: string;
  message?: string;
  /** When the working files were frozen. */
  captured?: string;
}

export interface Comparison extends ComparisonReport {
  a: Revision;
  b: Revision;
}

export interface Commit {
  commit: string;
  author: string;
  assistant?: string;
  date: string;
  parents: string[];
  /** The subject line. */
  message: string;
  tags?: string[];
}

/** A commit that changed an element: it differs from every parent's version. */
export interface ElementChange extends Commit {
  status: Exclude<ChangeStatus, "unchanged">;
  /** What a modification changed; empty when added or removed. */
  categories: ChangeCategory[];
}

/** Who created a node or template and who changed it last. */
export interface ElementSummary {
  entity: string;
  head: string;
  /** Whether the element exists in the head commit. */
  exists: boolean;
  last: ElementChange | null;
  created: ElementChange | null;
  /** The number of commits its element history lists, merges included. */
  changes: number;
  /** Authors of these commits, the latest first. */
  authors: string[];
  /** False when the history is longer than the summary reads. */
  complete: boolean;
}

export interface GitTag {
  name: string;
  ref: string;
  commit: string;
  message: string;
  tagger: { name: string; email: string } | null;
  date: string | null;
}

export interface HistoryPage {
  items: Commit[];
  /** The resolved starting commit, from which the next pages are read. */
  head: string;
  /** Offset of the next page, or null on the last one. */
  next: number | null;
  /** False when an element history lists only the changes of the latest commits. */
  complete: boolean;
}

type SyncState =
  | "disconnected"
  | "unverified"
  | "new_remote_branch"
  | "remote_deleted"
  | "unrelated"
  | "up_to_date"
  | "ahead"
  | "behind"
  | "diverged";

export interface Branch {
  /** Full reference name, under refs/heads or refs/remotes/origin. */
  ref: string;
  name: string;
  head: string;
  /** Fetched from origin rather than local. */
  remote: boolean;
  current: boolean;
  /** The worktree open on this local branch. */
  worktree: string | null;
  state: "pending" | "clean" | "closed";
  /** The origin branch that this branch's worktree synchronizes with. */
  upstream: string | null;
  ahead: number | null;
  behind: number | null;
  sync_state: SyncState | null;
  /** The author, date and subject of the branch's latest version. */
  author: string;
  date: string;
  message: string;
  /** A local branch that never changed since Duckpad created it. */
  untouched: boolean;
  /** Its worktree holds simultaneous saves to choose between. */
  edit_conflicts: boolean;
  /** How the branch diverged from the branch it merges into; null for main. */
  base: BranchBase | null;
  /** Present when cleanup was checked against a selected destination. */
  cleanup_error?: string | null;
  /** The coded reason of `cleanup_error`, which the interface translates. */
  cleanup_detail?: ErrorDetail | null;
}

/** A branch compared with the branch it merges into: its created-from branch, or main. */
export interface BranchBase {
  branch: string;
  /** Their merge base, null for unrelated histories. */
  commit: string | null;
  /** Versions of the branch that the base lacks, and the reverse. */
  ahead: number | null;
  behind: number | null;
  /** Changes a merge would leave to choose; null when they cannot be counted. */
  conflicts: number | null;
}

/** The origin of a project and its synchronization with a worktree's branch. */
export interface RemoteStatus {
  url: string | null;
  config_revision: string;
  local_branch: string;
  remote_branch: string | null;
  local_head: string;
  remote_head: string | null;
  state: SyncState;
  ahead: number | null;
  behind: number | null;
  /** When origin was last fetched. */
  checked: string | null;
  /** Why the worktree cannot synchronize yet, such as pending saves. */
  pending: string | null;
}

export type MergeChoice = "base" | "current" | "incoming";

export interface ConflictValue {
  /** False when the field does not exist in this version. */
  present: boolean;
  /** The field's value, or null when absent. */
  value: Json;
}

/** A field changed on both sides, with its value in each version. */
export interface MergeConflict {
  path: string;
  choice: MergeChoice | null;
  base: ConflictValue;
  current: ConflictValue;
  incoming: ConflictValue;
}

/** A merge proposed into a worktree, with the changes it would make there. */
export interface MergeReview {
  node_names?: NodeNames;
  id: string;
  /** The destination worktree. */
  worktree: string;
  /** The reviewed branch, under refs/heads or refs/remotes. */
  source_ref: string;
  source: string;
  destination: string;
  /** The worktree open on a local source branch. */
  source_worktree: string | null;
  base_head: string;
  source_head: string;
  target_head: string;
  choices: Record<string, MergeChoice>;
  conflicts: MergeConflict[];
  /** Paths of the conflicts without a choice. */
  unresolved: string[];
  diagnostics: Diagnostic[];
  proposal_revision: string;
  comparison: ComparisonReport;
}
