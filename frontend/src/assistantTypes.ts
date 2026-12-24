import type { Area, WorkspaceTab } from "./navigation";

export type ProviderKind =
  | "openai"
  | "anthropic"
  | "google"
  | "mistral"
  | "deepseek"
  | "ollama"
  | "custom";
export interface AssistantProvider {
  id: string;
  kind: ProviderKind;
  base_url: string;
  models: string[];
  has_key?: boolean;
  api_key?: string;
  auth?: "api_key" | "oauth2";
  token_url?: string;
  client_id?: string;
  client_secret?: string;
  has_secret?: boolean;
  scope?: string;
  streaming?: boolean;
}
export interface QuickPrompt {
  label: string;
  prompt: string;
}
export interface AssistantSettings {
  quick_prompts: QuickPrompt[] | null;
  enabled: boolean;
  allow_data: boolean;
  max_rows: number;
  providers: AssistantProvider[];
  default_provider: string;
  default_model: string;
}
export interface AssistantOptions {
  quick_prompts?: QuickPrompt[] | null;
  enabled: boolean;
  allow_data: boolean;
  max_rows: number;
  models: { provider: string; kind: ProviderKind; model: string }[];
  default_provider: string;
  default_model: string;
}
export interface AssistantContext {
  page: Area;
  tab?: WorkspaceTab;
  section?: string;
  project: string | null;
  worktree: string;
  branch: string;
  node: string;
  file: string;
  environment: string;
  run?: string;
  node_name?: string;
  project_name?: string;
}
export interface AssistantTool {
  id: string;
  name: string;
  args: Record<string, unknown>;
  status: string;
  summary: string;
  /** What the call read: branches, published datasets, or connection details as an instance administrator. */
  reads?: {
    dataset?: string;
    instance?: boolean;
    project?: string;
    worktree?: string;
    project_name?: string;
    branch?: string;
  }[];
  action?: AssistantAction;
  approval?: {
    decision: boolean | null;
    error?: string;
    /** An edit to confirm, with its exact file changes; otherwise a run. */
    kind?: "edit";
    changes?: AssistantAction["changes"];
    change_count?: number;
    diffs?: AssistantAction["sql_diffs"];
    environment?: string;
    node?: string;
    node_count?: number;
    confirm_before_run?: boolean;
    variables?: import("./types").Run["variables"];
    python_nodes?: { node: string; label: string }[];
    exports?: { node: string; label: string; connections: string[] }[];
  };
  run?: Pick<
    import("./types").Run,
    "id" | "environment" | "scope" | "status" | "entry_point" | "commit"
  >;
}
export interface AssistantAction {
  id: string;
  before: string;
  commit: string;
  status: "applied" | "undone" | "conflict" | "undo_conflict" | "discarded";
  conflict?: string;
  undo_commit?: string;
  affected_nodes?: number;
  change_count: number;
  changes: {
    id: string;
    name: string;
    kind: string;
    status: "added" | "removed" | "modified";
  }[];
  sql_diffs: { path: string; diff: string; truncated: boolean }[];
}
export interface AssistantTurn {
  id?: string;
  user: string;
  text: string;
  tools: AssistantTool[];
  context: AssistantContext;
  provider: string;
  model: string;
  status: string;
  error: string;
}
/** A conversation follows its author from page to page; each turn keeps its own page context. */
export interface Conversation {
  id: string;
  title: string;
  updated: string;
  turns: AssistantTurn[];
}
export type AssistantEvent =
  /** The server saved the turn: it is in the conversation from now on. */
  | { type: "start"; conversation: string; turn: string }
  | { type: "text"; text: string }
  | { type: "tool"; tool: AssistantTool }
  | { type: "done"; turn: AssistantTurn };
