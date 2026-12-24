import type { AssistantOptions } from "./assistantTypes";
import type { NodeName, NodeNames } from "./nodeNames";
import type { TypeParts } from "./parameterType";
import type {
  PartitionContext,
  PartitionDefinition,
  PartitionDescription,
} from "./partitions";
import type { ProjectExtension } from "./extensions";
import type { MergeConflict } from "./gitTypes";
/** A value that JSON can represent, such as a parameter set by a user. */
export type Json =
  string | number | boolean | null | Json[] | { [key: string]: Json };
export type Theme = "light" | "dark";
/** Curved links, or links with right angles. */
export type EdgeStyle = "curved" | "orthogonal";
export interface FlowNode {
  muted?: boolean;
  language?: "sql" | "python";
  partitions?: "all";
  outputs?: Record<string, { partition?: { by: string; column: string } }>;
  id: string;
  template?: string;
  origin?: string;
  /** Original palette appearance and guided form; never resolves executable code. */
  preset?: string;
  component?: string;
  label?: string;
  params: Record<string, Json>;
  position: { x: number; y: number };
}
export interface FlowEdge {
  id: string;
  source: string;
  target: string;
  source_handle: string;
  target_handle: string;
}
export interface Graph {
  nodes: FlowNode[];
  edges: FlowEdge[];
}
/** How a template node is shown, from its ports and writes. */
export type TemplateKind = "source" | "transform" | "export";
/**
 * A parameter declared by a template or exposed by a component. Parsed
 * templates also send the parts of its type; read them with `typeParts`.
 */
export interface Parameter extends Partial<TypeParts> {
  label?: string;
  description?: string;
  python_type?: string;
  ge?: number;
  gt?: number;
  lt?: number;
  le?: number;
  name: string;
  type: string;
  default?: Json;
}
/** A template's interface, or only the error that prevents parsing it. */
/**
 * Where a palette template comes from: the Duckpad release, the project's
 * unmodified copy of a released version (written when a node linked it), the
 * project's edited copy of a built-in, or the project alone.
 */
export type TemplateOrigin = "built-in" | "linked" | "customized" | "custom";
export interface ParsedTemplate {
  language?: "sql" | "python";
  /** Set on the templates of the palette, not on the code of nodes. */
  origin?: TemplateOrigin;
  error?: string;
  label?: string;
  description?: string;
  /** The names declared with `@icon` and `@color`, as written in lowercase. */
  icon?: string;
  color?: string;
  writes_external?: boolean;
  inputs?: string[];
  outputs?: string[];
  parameters?: Parameter[];
  /** The destination parameter and format of an export Duckpad can download. */
  download?: { parameter: string; format: string } | null;
  /** SQL blocks in declaration order; `-- @test` blocks carry their name. */
  blocks?: {
    output: string | null;
    test_name?: string;
    test_severity?: "warning" | "error";
  }[];
}
/** A port of a component, bound to a port of one of its nodes. */
export interface ComponentPort {
  node: string;
  port: string;
}
export interface ComponentDefinition extends Graph {
  name?: string;
  description?: string;
  inputs?: Record<string, ComponentPort>;
  outputs?: Record<string, ComponentPort>;
  parameters?: Record<
    string,
    Omit<Parameter, "name"> & { targets?: { node: string; param: string }[] }
  >;
  /** What new instances start with in semantics.json, by `node:port` of this component. */
  semantics?: Record<string, Json> | string | null;
}
/** Descriptions of the project's nodes, datasets and columns. */
export interface Documentation {
  project?: string;
  nodes?: Record<string, string>;
  datasets?: Record<string, string>;
  columns?: Record<string, Record<string, string>>;
}
export interface Bundle {
  flow: Graph & {
    partitions?: Record<string, PartitionDefinition>;
    id: string;
    name: string;
    description?: string;
  };
  /** The project's templates: its own ones and those replacing a built-in. */
  templates: Record<string, string>;
  node_sql?: Record<string, string>;
  components: Record<string, ComponentDefinition>;
  documentation: Documentation;
  pyproject?: string | null;
  /** The declarations of variables.json, its raw text when malformed, or null without the file. */
  variables?: Record<string, Json> | string | null;
  /** Requirements from extensions.json, preserved as raw text when malformed. */
  extensions?: Record<string, ProjectExtension> | string | null;
  /** Shared result views of views.json by `node:port`, its raw text when malformed. */
  views?: Record<string, Json> | string | null;
  /** Charts of charts.json by `node:port`, its raw text when malformed. */
  charts?: Record<string, Json> | string | null;
  /** What published datasets mean, by `node:port` in semantics.json, its raw text when malformed. */
  semantics?: Record<string, Json> | string | null;
}
/** A root flow node parameter or a shared result view filter using a project variable. */
export interface VariableUsage {
  name?: NodeName;
  /** The root flow node, or for a view the expanded ID of the node it shows. */
  node: string;
  label: string;
  /** The parameter bound to the variable; a view has none. */
  param?: string;
  /** Whether the parameter references the variable inside its expression text. */
  expression?: boolean;
  /** The shared result view whose filter references the variable. */
  view?: string;
  /** The `node:port` output that view shows. */
  output?: string;
}
/** A variable's value in one environment, or why it has none. */
export interface VariableValue {
  value?: Json;
  source?: "default" | "environment" | "node";
  from?: { node: string; port?: string; column: string };
  state?: "pending" | "ready" | "unavailable";
  resolution?: "calculated" | "retained";
  producer_run?: string;
  producer_commit?: string;
  source_dataset?: string;
  code?: string;
  source_stale?: boolean;
  last_error?: string;
  error?: string;
}
export interface VariableSummary {
  from?: { node: string; port?: string; column: string };
  type: string;
  description: string;
  default?: Json;
  environments: Record<string, Json>;
  errors: string[];
  warnings: string[];
  values: Record<string, VariableValue>;
  usages: VariableUsage[];
}
/** What the snapshot reports about variables.json, for the interface. */
export interface VariablesSummary {
  file_error: string | null;
  declarations: Record<string, VariableSummary>;
  /** References to variables that variables.json does not declare. */
  undeclared: Record<string, VariableUsage[]>;
  diagnostics: Json[];
  warnings: Json[];
}
export type ProjectRole = "admin" | "editor" | "operator" | "reader";
export interface Worktree {
  read_only?: boolean;
  id: string;
  project: string;
  branch: string;
}
/** A save that conflicted with concurrent edits, with both versions of the files. */
export interface Conflict {
  node_names?: NodeNames;
  id: string;
  revision: string;
  paths: string[];
  current: Record<string, string>;
  proposal: Record<string, string>;
  base: Record<string, string>;
  fields: MergeConflict[];
  /** Three-way merge with incoming conflict values and independent edits from both sides. */
  merged: Record<string, string>;
  /** Who saved the current version of the conflicting files last, and when. */
  current_author?: string | null;
  current_date?: string | null;
}
/**
 * The stable code of an error with its parameters, as sibling fields: the
 * `detail` of an API error, or the `error_detail` of a run, node or partition
 * record. Codes and their parameters are listed in `errorCodes.json`.
 */
export type ErrorDetail = { code: string } & Record<string, unknown>;
export interface Diagnostic {
  parameter?: string;
  file: string;
  message: string;
  code?: string;
  /** Set on warnings: what this release reads past, such as a field it does not know. */
  severity?: "warning";
  port?: string;
  variable?: string;
  node?: string;
  /** The line of a `python_contract` problem in the node's code. */
  line?: number;
}
type Capability = "read" | "write";
/** Databases are read as tables; file storage is a location for file nodes. */
export type ConnectorFamily = "database" | "storage";
export interface Snapshot {
  python_enabled?: boolean;
  shared_descriptions_revision?: number;
  node_names?: NodeNames;
  partitions?: Record<string, PartitionDescription>;
  role: ProjectRole;
  /** The connections granted to the project. */
  connections: {
    id: string;
    name: string;
    family: ConnectorFamily | null;
    capabilities: Capability[];
  }[];
  worktree: Worktree;
  revision: string;
  commit: string;
  /** In the answer to a save: the commit it created, or null when nothing changed. */
  change?: string | null;
  bundle: Bundle | null;
  files: Record<string, string>;
  diagnostics: Diagnostic[];
  /** Fields this release does not know: kept as written, never read. */
  warnings?: Diagnostic[];
  conflicts: Conflict[];
  /** The palette's templates: the release's built-ins, then the project's own ones. */
  parsed_templates: Record<string, ParsedTemplate>;
  /** The release's code of every built-in template, which projects hold only when they link or replace it. */
  builtin_templates: Record<string, string>;
  parsed_nodes?: Record<string, ParsedTemplate>;
  /** Null while the project files cannot be read. */
  variables: VariablesSummary | null;
}
export interface Project {
  updated?: string;
  last_run?: Pick<Run, "id" | "status" | "started" | "environment"> | null;
  role: ProjectRole;
  id: string;
  name: string;
  main: string;
  created: string;
}
interface ConnectorParameter {
  name: string;
  /** Text when omitted. */
  type?: string;
  default?: Json;
  secret?: boolean;
  /** The values a `choice` parameter accepts. */
  choices?: string[];
  /** Shown in the connection form instead of the name. */
  label?: string;
  description?: string;
}
/** A connection setup run outside execution sessions, for one environment. */
export interface ConnectionTest {
  /** Database connections list what they attached. */
  schemas?: string[];
  tables?: DatabaseObject[];
  /** Storage connections report their root. */
  root?: string | null;
}
/** A table or view of a database connection. */
interface DatabaseObject {
  schema: string;
  name: string;
  view: boolean;
}
export interface DatabaseObjects {
  schemas: string[];
  tables: DatabaseObject[];
  /** Only the first tables are listed. */
  truncated: boolean;
}
/** A connector definition, as written by an administrator. */
/** A connector definition opened in the JSON editor. */
export interface ConnectorEditor {
  title: string;
  value: string;
  /**
   * The identifier being edited. New definitions and duplicates have none: like
   * an edit that changes the identifier, saving them never replaces a connector.
   */
  identity?: string;
}
export interface Connector {
  id: string;
  name?: string;
  family?: ConnectorFamily;
  /**
   * Added by the catalog listing, not part of the definition: shipped with the
   * release, a built-in edited by an administrator, or an administrator's own type.
   */
  origin?: "built-in" | "customized" | "custom";
  description?: string;
  compatibility?: string;
  capabilities?: Capability[];
  parameters?: ConnectorParameter[];
}
export interface Connection {
  id: string;
  name: string;
  connector: string;
  /** Who may edit shared descriptions kept with this connection. */
  description_editors?: "editors" | "admins";
  /** Parameter values per environment; secrets are masked. */
  environments: Record<string, Record<string, Json>>;
}
/** An instance account, as shown to administrators. */
export interface User {
  id: string;
  username: string;
  role: "admin" | "member";
  active: boolean;
  /** Present for SSO identities and accounts that authenticate only with API tokens. */
  auth_method?: "oidc" | "service";
  description?: string;
}
/** The account behind a run request, and the token or app that asked with it. */
export interface RunApprovalRequester {
  id: string;
  username: string;
  /** A service account asked. */
  service: boolean;
  token_name: string;
}
/** A run that an agent asks for and that is waiting for a person's decision. */
export interface WaitingRunApproval {
  id: string;
  worktree: string;
  branch: string;
  environment: string;
  /** An ISO 8601 instant, like every time the API returns. */
  expires: string;
  requester: RunApprovalRequester;
}
/** What a run would execute and change, as shown before it is approved. */
export interface RunPlan {
  environment: string;
  /** The node to run with its inputs, or empty for the entire flow. */
  node: string;
  node_count: number;
  confirm_before_run: boolean;
  variables: Run["variables"];
  python_nodes: { node: string; label: string }[];
  exports: { node: string; label: string; connections: string[] }[];
  /** The published datasets it replaces; absent in requests of earlier releases. */
  published_datasets?: { id: string; name: string }[];
}
/** An agent's run request as its reviewers see it. */
export interface RunApproval {
  id: string;
  worktree: string;
  branch: string;
  commit: string;
  created: string;
  expires: string;
  decided: string | null;
  plan: RunPlan;
  /** `used`: a launch was refused, or its run is no longer kept. */
  status: "pending" | "approved" | "declined" | "launched" | "used" | "expired";
  requester: RunApprovalRequester;
  reviewer: { id: string; username: string } | null;
  /** The branch left the requested commit: the request can only be declined. */
  moved: boolean;
  run: string | null;
}
export interface Workspace {
  assistant?: AssistantOptions;
  user: User;
  projects: Project[];
  worktrees: Worktree[];
  /** The agents' run requests that this account can approve. */
  run_approvals: WaitingRunApproval[];
  catalog: {
    environments: string[];
    environment_details: Environment[];
    connectors: Connector[];
    connections: Connection[];
    shared_description_counts?: Record<string, number>;
    duckdb_version?: string;
  };
}
export interface Environment {
  id: string;
  label: string;
  color: string;
  confirm_before_run: boolean;
  feeds_catalog?: boolean;
}
export interface Column {
  name: string;
  type: string;
}
/** A materialized output of a node. */
export interface Dataset {
  partition_context?: PartitionContext;
  incomplete?: { available: number; total: number };
  id: string;
  node: string;
  port: string;
  columns: Column[];
  count: number;
  run: string;
  status: "valid" | "stale";
  created: string;
}
/** A SQL statement compiled from a template block. */
export interface Statement {
  output: string | null;
  sql: string;
  /** Parameter values bound to the statement's placeholders. */
  bindings: Record<string, Json>;
  /** What a run executed to store the statement's output. */
  materialization_sql?: string[];
  variables?: (VariableValue & {
    name: string;
    type: string | null;
    parameter: string;
    /** The named parameter binding a variable referenced inside an expression. */
    binding?: string;
  })[];
}
/** A page of rows of a node output, with the dataset holding them. */
export interface PreviewPage extends Dataset {
  results?: ExecutionResult[];
  rows: { id: number; values: Json[] }[];
  /** Rows to page through: the sample's rows, or every matching row. */
  filtered_count: number;
  /** Rows matching the sample filter and search, before the sample size. */
  matched_count?: number;
  offset: number;
  commit: string;
  environment: string;
  /** The error of the node's latest run, if it failed after this result. */
  error: string | null;
  error_detail?: ErrorDetail | null;
}
type RunStatus =
  | "preparing"
  | "running"
  | "canceling"
  | "success"
  | "partial_failure"
  | "failed"
  | "canceled"
  | "interrupted";
type NodeRunStatus =
  | "pending"
  | "running"
  | "success"
  | "failed"
  | "blocked"
  | "canceled"
  | "interrupted"
  /** A partition key that a stopped or canceled run never admitted. */
  | "not_started";
/** A redacted result emitted by a message block or another execution check. */
export interface ExecutionResult {
  level: "info" | "warning" | "error";
  message: string;
  /** SQL messages name their code block; Python sends "Python" or "Python stdout/stderr". */
  origin: { kind: string; block?: number | string; name?: string };
  output?: string | null;
  observed?: Json;
  status?: "ok" | "warning" | "error";
  /** A final summary preserves counts for results beyond the display limit. */
  omitted?: number;
  counts?: Partial<Record<ExecutionResult["level"], number>>;
}
export interface TestExecution {
  run: string;
  started: string;
  results: ExecutionResult[];
}
export interface SqlDiagnostic {
  phase?: "compilation" | "execution";
  message: string;
  source: string;
  line: number;
  column: number;
  executed_sql: string;
}

/** What became of a node's write outside Duckpad, such as an export. */
export type ExternalOutcome =
  "completed" | "failed" | "partial_or_unknown" | "unknown";

/** What a run did with one node, as runs and the polled statuses show it. */
export interface NodeRun {
  label: string;
  status: NodeRunStatus;
  /** The node ran as a passthrough, without its code. */
  muted?: boolean;
  partitioned?: boolean;
  /**
   * The run kept the node's valid result and did not run it: the earlier run that computed
   * it, or the number of keys of a partitioned node, each with its own result.
   */
  kept?: {
    run?: string;
    created?: string;
    partitions?: number;
    /** The duration of the node, kept for estimates. */
    duration?: number;
  };
  /** Previous successful duration in this worktree and environment, in seconds. */
  estimated_duration?: number;
  started?: string;
  finished?: string;
  duration?: number;
  error?: string;
  error_detail?: ErrorDetail | null;
  results?: ExecutionResult[];
  external_outcome?: ExternalOutcome;
  /** What the run did to the published datasets that read this node. */
  published_datasets?: {
    id: string;
    name: string;
    /** `unchanged`: the copy already held this result. */
    status: "updated" | "unchanged" | "failed";
    error?: string | null;
    error_detail?: ErrorDetail | null;
  }[];
  /** Parameter -> the variable bound to it. */
  variables?: Record<string, string>;
  /** Parameter -> the variables its expression references. */
  references?: Record<string, string[]>;
}
/** Everything the Log tab shows of one node in one run. */
export interface NodeRunDetail extends NodeRun {
  /** The outputs the node read, with the rows they held then; absent in runs of earlier releases. */
  inputs?: { node: string; port: string; count: number }[];
  /** Each output with its row and column counts and the seconds its statement took. */
  outputs: Record<
    string,
    { count: number; column_count: number; created: string; duration?: number }
  >;
  statements: (Statement & {
    test_name?: string;
    test_severity?: "warning" | "error";
    message_block?: number;
    message_output?: string | null;
  })[];
  /** The run kept a copy of a file the node wrote, to download. */
  artifact: boolean;
}
/** One node of a run, with the run it belongs to. */
export interface RunNode {
  run: RunSummary;
  node: NodeRunDetail;
}
/** The project definitions a run executed, named as in the project bundle. */
export interface RunDefinitions {
  flow: Bundle["flow"];
  templates: Record<string, string>;
  node_sql: Record<string, string>;
  components: Record<string, ComponentDefinition>;
}
export interface PreparationStatus {
  state:
    | "unprepared"
    | "resolving"
    | "locked"
    | "installing"
    | "ready"
    | "error"
    | "canceled";
  stage?: "waiting" | "runtime" | "resolving" | "installing" | "sdk" | "cached";
  operation?: string;
  elapsed_seconds?: number;
  python?: string;
  duckdb?: string;
  error?: string | null;
  log?: string;
  log_truncated?: boolean;
}
/** A run as lists show it: who ran what, where and how it ended. */
export interface RunSummary {
  id: string;
  project: string;
  worktree: string;
  branch: string;
  environment: string;
  commit: string;
  tag: string | null;
  /** The node whose subtree ran, or null for the whole project. */
  scope: string | null;
  scope_name: NodeName;
  /** Only the upstream nodes of `scope` ran, for its preview. */
  ancestors: boolean;
  trigger: "manual" | "job";
  /** What an API client or a scenario declared as the cause of a Job run. */
  external_trigger: { source: string; reference: string | null } | null;
  entry_point: "ui" | "api" | "assistant";
  status: RunStatus;
  started: string;
  finished: string | null;
  duration: number | null;
  /** Why the run stopped before or between its nodes. */
  error: string | null;
  error_detail: ErrorDetail | null;
  warning_count: number;
  /** How many nodes kept their result. */
  kept_results: number;
  requester: {
    id: string;
    username: string;
    token_name: string | null;
    /** A service account asked for the run. */
    service: boolean;
  } | null;
  /** The agent's request behind this run, and the person who approved it. */
  approval: { id: string; reviewer: { id: string; username: string } } | null;
  job: {
    slug: string;
    name: string;
    tag: string | null;
    branch: string | null;
    commit: string;
    /** The scenario run that launched this Job run. */
    scenario?: { slug: string; name: string; run: string };
  } | null;
}
/** A connection a run used; `settings`, its non-secret values, only for instance administrators. */
export interface RunConnection {
  name: string;
  family: ConnectorFamily | null;
  settings?: Record<string, Json>;
}
/** A run with its nodes, variables and the connections it used. */
export interface Run extends RunSummary {
  phase: "values" | "consumers" | "publishing" | null;
  variables: Record<string, VariableValue & { type: string | null }>;
  partitions: {
    phase: "values" | "consumers" | "finished" | "failed";
    manifest?: string;
    started?: string;
    total: number;
    selected: number;
    completed: number;
    failed: number;
    not_started: number;
    active?: string[];
    active_keys?: { type: string; value: string | number | boolean }[];
    execution: { parallelism: number; on_error: "stop" | "continue" };
  } | null;
  /** The keys the launch selected; null when it selected none, so every key. */
  partition_selection: {
    mode: "all" | "failed" | "missing" | "selected";
    keys?: { type: string; value: string | number | boolean }[];
  } | null;
  preparation: PreparationStatus[];
  nodes: Record<string, NodeRun>;
  connections: Record<string, RunConnection>;
}
/** The latest results of a node in an environment. */
export interface NodeResult {
  /** The failures that blocked this node in its run, as keys of the statuses' causes. */
  error_causes?: string[];
  diagnostic?: SqlDiagnostic | null;
  results?: ExecutionResult[];
  result_run?: string;
  /** The failed execution, which can differ from the last successful output generation. */
  error_run?: string;
  outputs: Record<string, Dataset>;
  error: string | null;
  error_detail?: ErrorDetail | null;
  execution_status?: NodeRunStatus | null;
}
/** The run in progress as the polled statuses carry it: its view without connections. */
export type ActiveRun = Omit<Run, "connections">;
export interface Statuses {
  nodes: Record<string, NodeResult>;
  /** The failures behind blocked nodes, each held once however many nodes it blocked. */
  causes?: Record<string, NodeResult & { node: string }>;
  active: ActiveRun | null;
}
/** Statistics of one column over a whole retained result. */
export interface ColumnStatistics {
  type: string;
  nulls: number | null;
  distinct: number;
  count: number;
  unique: boolean;
  min?: string;
  max?: string;
  /** Row counts of equal-width bins between min and max. */
  histogram?: number[];
  top?: { value: string; rows: number }[];
}
/** Columns of a result, statistics when computed, and changes since the previous run. */
export interface ResultStatistics {
  dataset: string;
  status: Dataset["status"];
  count: number;
  columns: Column[];
  statistics: {
    computed: string;
    duration: number;
    count: number;
    columns: Record<string, ColumnStatistics>;
  } | null;
  schema: {
    previous_run: string;
    added: string[];
    removed: string[];
    retyped: { name: string; before: string; after: string }[];
  } | null;
}
/** A page of the failing rows of a data test, recomputed from the retained result. */
export interface TestRows {
  test: string;
  run: string;
  severity: "warning" | "error";
  output: string | null;
  columns: Column[];
  rows: { id: number; values: Json[] }[];
  filtered_count: number;
  offset: number;
}
