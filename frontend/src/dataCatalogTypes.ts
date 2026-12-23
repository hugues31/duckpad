import type { ConnectorFamily, Environment } from "./types";

export type CatalogResourceKind = "table" | "file";
export type CatalogOrigin = "shared" | "database";

export interface CatalogResourceSummary {
  kind: CatalogResourceKind;
  schema: string;
  name: string;
  is_view: boolean;
  total_columns: number;
  described_columns: number;
  matched_columns?: string[];
}

export interface CatalogConnectionMeta {
  id: string;
  name: string;
  connector: string;
  connector_name: string;
  family: ConnectorFamily;
  description_editors: "editors" | "admins";
  can_edit: boolean;
  edit_reason: "admins_only" | "project_role" | null;
  refreshed_at: string | null;
  truncated: boolean;
  last_error: string | null;
  last_error_at: string | null;
}

export interface CatalogConnectionSummary extends CatalogConnectionMeta {
  resources: CatalogResourceSummary[];
}

export interface CatalogOverview {
  environment: Environment | null;
  is_admin: boolean;
  query: string;
  connections: CatalogConnectionSummary[];
}

export interface CatalogColumnDetail {
  ordinal: number;
  name: string;
  type: string;
  description: string;
  origin: CatalogOrigin | null;
  shared_description: string;
  database_comment: string;
  updated_by_name: string | null;
  updated_at: string | null;
}

export interface CatalogReader {
  project_id: string;
  project_name: string;
  worktree_id: string;
  node_id: string;
  node_label: string;
}

export interface CatalogOverride {
  project_id: string;
  project_name: string;
  worktree_id: string;
  node_id: string;
  node_label: string;
  target: "resource" | "column";
  column: string;
  project_description: string;
  catalog_description: string;
  catalog_origin: CatalogOrigin | null;
}

export interface CatalogResourceDetail {
  connection: CatalogConnectionMeta;
  environment: Environment | null;
  resource: {
    kind: CatalogResourceKind;
    schema: string;
    name: string;
    is_view: boolean;
  };
  description: {
    text: string;
    origin: CatalogOrigin | null;
    shared_description: string;
    database_comment: string;
    updated_by_name: string | null;
    updated_at: string | null;
  };
  last_edited: {
    author_name: string;
    updated_at: string;
  } | null;
  column_count: number;
  described_count: number;
  columns: CatalogColumnDetail[];
  read_by: {
    readers: CatalogReader[];
    hidden_project_count: number;
  };
  overrides: {
    items: CatalogOverride[];
    hidden_project_count: number;
  };
}

export interface CatalogHistoryEntry {
  id: string;
  connection: string;
  resource_kind: CatalogResourceKind;
  schema_name: string;
  resource_name: string;
  target_kind: "resource" | "column";
  column_name: string;
  previous_description: string;
  description: string;
  author_id: string | null;
  author_name: string;
  changed_at: string;
}

export interface CatalogHistoryResponse {
  entries: CatalogHistoryEntry[];
  current?: {
    resource: string;
    columns: Record<string, string>;
  };
  can_edit: boolean;
  edit_reason: "admins_only" | "project_role" | null;
}

export interface CatalogFileEntry {
  name: string;
  kind: "folder" | "file";
  size: number | null;
  modified: string | null;
  full_path: string;
  known: boolean;
}

export interface CatalogFileListing {
  connection: string;
  environment: string;
  path: string;
  entries: CatalogFileEntry[];
  truncated: boolean;
}

export interface CatalogExportRow {
  kind: CatalogResourceKind;
  schema: string;
  resource: string;
  column: string;
  type: string;
  description: string;
  origin: CatalogOrigin | "";
  shared_description: string;
  database_comment: string;
}

export interface CatalogExportResponse {
  connection: {
    id: string;
    name: string;
    family: ConnectorFamily;
  };
  environment: Environment | null;
  scope: "resource" | "connection";
  rows: CatalogExportRow[];
}
