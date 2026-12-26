"""Instance-wide Data Catalog: cached connection schemas, search, history, and bulk import/export.

Viewing the catalog never queries external databases or scans full storage buckets. Database
tables, views, columns and comments come from the latest cached schema discovery in the single
environment configured with `feeds_catalog`, refreshed on demand. Storage connections show files
already read by projects on `main` or already described, and browse additional folders one level
at a time.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Literal

from . import connection_probe, storage_listing
from .catalog import database_files, redact
from .reshape import identifier_key
from .shared_descriptions import ResourceKey, normalize_storage_path
from .templates import URI
from .types import Record
from .util import Problem

if TYPE_CHECKING:
    from .engine import Engine

ResourceKind = Literal["table", "file"]
MAX_MATCHED_COLUMNS = 5


def fold_text(text: str) -> str:
    """Case- and accent-insensitive normalization for catalog search."""
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn").casefold()


@dataclass(frozen=True)
class _SearchEntry:
    kind: ResourceKind
    schema: str
    name: str
    resource_folded: str
    columns: tuple[tuple[str, str], ...]


class DataCatalog:
    """Permission-scoped catalog queries, on-demand schema refresh, and batch descriptions."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._lock = RLock()
        self._search_cache_key: tuple[str, int, int, int, frozenset[ResourceKey]] | None = None
        self._search_index: dict[str, list[_SearchEntry]] = {}

    def catalog_environment(self) -> Record | None:
        """The single environment configured to feed the catalog, or None."""
        return self.engine.catalog.catalog_environment()

    def _visible_projects_map(self, user: Record) -> dict[str, Record]:
        return {p["id"]: p for p in self.engine.store.visible_projects(user)}

    def _granted_connection_ids(self, visible_projects: dict[str, Record]) -> set[str]:
        if not self.engine.enforce_access:
            return {c["id"] for c in self.engine.store.all("connection")}
        granted: set[str] = set()
        for project_id in visible_projects:
            granted.update(self.engine.access.record(project_id)["connections"])
        return granted

    def visible_connections(self, user: Record) -> list[Record]:
        """Connections this account may view in the catalog, in creation order."""
        connections = self.engine.store.all("connection")
        if user["role"] == "admin" or not self.engine.enforce_access:
            return connections
        visible = self._visible_projects_map(user)
        granted = self._granted_connection_ids(visible)
        return [conn for conn in connections if conn["id"] in granted]

    def can_edit_connection(
        self, user: Record, connection: Record, visible_projects: dict[str, Record] | None = None
    ) -> tuple[bool, str | None]:
        """Whether `user` may edit shared descriptions on `connection`, and why not."""
        if user["role"] == "admin":
            return True, None
        if connection.get("description_editors", "editors") == "admins":
            return False, "admins_only"
        visible = visible_projects if visible_projects is not None else self._visible_projects_map(user)
        if not self.engine.enforce_access:
            if any(p.get("role") in ("editor", "admin") for p in visible.values()):
                return True, None
            return False, "project_role"
        for project_id, project in visible.items():
            if project.get("role") not in ("editor", "admin"):
                continue
            if connection["id"] in self.engine.access.record(project_id)["connections"]:
                return True, None
        return False, "project_role"

    def _connection_info(
        self,
        user: Record,
        connection: Record,
        visible_projects: dict[str, Record],
        state: Record | None = None,
    ) -> Record:
        definition = self.engine.catalog.connector(connection["connector"]) or {}
        family = definition.get("family") or "database"
        connector_name = definition.get("name") or definition.get("id") or connection["connector"]
        can_edit, edit_reason = self.can_edit_connection(user, connection, visible_projects)
        return {
            "id": connection["id"],
            "name": connection["name"],
            "connector": connection["connector"],
            "connector_name": connector_name,
            "family": family,
            "description_editors": connection.get("description_editors", "editors"),
            "can_edit": can_edit,
            "edit_reason": edit_reason,
            "refreshed_at": state.get("refreshed_at") if state else None,
            "truncated": bool(state.get("truncated")) if state else False,
            "last_error": state.get("last_error") if state else None,
            "last_error_at": state.get("last_error_at") if state else None,
        }

    def require_connection_visible(self, user: Record, connection_id: str) -> tuple[Record, Record]:
        """Return `(connection, connector_definition)` if visible to `user`, else raise 404."""
        visible = self.visible_connections(user)
        connection = next((c for c in visible if c["id"] == connection_id), None)
        if connection is None:
            raise Problem("Connection not found", 404)
        definition = self.engine.catalog.connector(connection["connector"]) or {}
        return connection, definition

    def require_connection_editable(self, user: Record, connection_id: str) -> tuple[Record, Record]:
        """Verify connection visibility and shared description edit rights."""
        connection, definition = self.require_connection_visible(user, connection_id)
        allowed, reason = self.can_edit_connection(user, connection)
        if not allowed:
            if reason == "admins_only":
                raise Problem(
                    "Only instance administrators can edit shared descriptions on this connection",
                    403,
                    {"code": "shared_descriptions_admin_only", "connection": connection["name"]},
                )
            raise Problem("Your project role does not allow this action", 403)
        return connection, definition

    def _require_catalog_environment(self) -> Record:
        env = self.catalog_environment()
        if env is None:
            raise Problem(
                "No environment feeds the catalog. Ask an instance administrator to choose one in Environments.",
                409,
                {"code": "catalog_environment_missing"},
            )
        return env

    def _projects_for_connection(self, connection_id: str) -> list[Record]:
        if not self.engine.enforce_access:
            return self.engine.store.all("project")
        return self.engine.store.projects_with_connection(connection_id)

    def _validate_local_roots(self, user: Record, connection_id: str, captured: Record) -> None:
        """Validate local filesystem roots, allowing sample/resource folders of granted projects."""
        if not self.engine.isolated:
            return
        projects = self._projects_for_connection(connection_id)
        if user["role"] != "admin" and self.engine.enforce_access:
            visible = self._visible_projects_map(user)
            projects = [project for project in projects if project["id"] in visible]
        granted_resources = [
            self.engine.store.paths.resources(project["id"]).resolve() for project in projects
        ]

        def validate_path(path: Path) -> None:
            for resource in granted_resources:
                if path.is_relative_to(resource):
                    self.engine.access.validate_local_root(path, resource)
                    return
            self.engine.access.validate_local_root(path, None)

        definition = captured["definition"]
        values = captured["values"]
        if definition.get("family") == "storage":
            root = values.get("root")
            if isinstance(root, str) and root and not URI.match(root):
                validate_path(Path(root).expanduser().resolve())
        else:
            for name, path in database_files(definition, values).items():
                try:
                    validate_path(path.parent)
                except Problem as error:
                    raise Problem(
                        f"Connection {captured['name']}, file parameter {name}: {error}. "
                        "Choose an existing dedicated database directory outside the instance "
                        "and its parent directories.",
                        422,
                    ) from None

    def _project_resources_by_connection(
        self, connection_ids: list[str], environment_id: str | None
    ) -> dict[str, set[ResourceKey]]:
        """Known resources read on `main` by projects granted each connection."""
        result: dict[str, set[ResourceKey]] = {cid: set() for cid in connection_ids}
        if not environment_id or not connection_ids:
            return result
        cid_set = set(connection_ids)
        unique_projects: dict[str, Record] = {}
        for cid in connection_ids:
            for project in self._projects_for_connection(cid):
                unique_projects.setdefault(project["id"], project)
        for project in unique_projects.values():
            details = self.engine.shared_descriptions.worktree_source_details(
                project["main"], environment_id, project["id"]
            )
            for rkey in details:
                if rkey.connection in cid_set:
                    result[rkey.connection].add(rkey)
        return result

    def _connection_resources(
        self,
        connections: list[Record],
        environment_id: str | None,
    ) -> tuple[
        dict[str, Record],
        dict[str, list[Record]],
        dict[tuple[str, str, str, str], set[str]],
        dict[tuple[str, str, str, str], int],
        dict[tuple[str, str, str, str], dict[str, str]],
        dict[tuple[str, str, str, str], dict[str, str]],
    ]:
        """Assemble cached tables, known storage files, and column coverage counts for `connections`."""
        conn_ids = [c["id"] for c in connections]
        store = self.engine.store
        states = store.catalog_connection_states(conn_ids, environment_id) if environment_id else {}
        cached_tables = (
            store.catalog_tables_for_connections(conn_ids, environment_id) if environment_id else []
        )
        col_counts = store.catalog_column_counts(conn_ids, environment_id) if environment_id else {}
        shared_rows = store.shared_descriptions_for_connections(conn_ids)
        comment_rows = (
            store.database_comments_for_connections(conn_ids, environment_id) if environment_id else []
        )
        project_resources = self._project_resources_by_connection(conn_ids, environment_id)

        family_by_id: dict[str, str] = {}
        for conn in connections:
            defn = self.engine.catalog.connector(conn["connector"]) or {}
            family_by_id[conn["id"]] = defn.get("family") or "database"

        # Group shared descriptions and database comments by resource key.
        described_cols: dict[tuple[str, str, str, str], set[str]] = {}
        shared_resource_desc: dict[tuple[str, str, str, str], dict[str, str]] = {}
        db_resource_comment: dict[tuple[str, str, str, str], dict[str, str]] = {}
        known_by_conn: dict[str, dict[tuple[str, str, str], bool]] = {cid: {} for cid in conn_ids}

        for row in cached_tables:
            cid = row["connection"]
            if family_by_id.get(cid) != "database":
                continue
            known_by_conn[cid][("table", row["schema_name"], row["table_name"])] = bool(row["is_view"])

        for (cid, kind, schema_name, resource_name), count in col_counts.items():
            if count <= 0:
                continue
            expected_kind = "table" if family_by_id.get(cid) == "database" else "file"
            if kind == expected_kind:
                known_by_conn.setdefault(cid, {}).setdefault((kind, schema_name, resource_name), False)

        for row in shared_rows:
            cid = row["connection"]
            expected_kind = "table" if family_by_id.get(cid) == "database" else "file"
            if row["resource_kind"] != expected_kind:
                continue
            rkey = (cid, row["resource_kind"], row["schema_name"], row["resource_name"])
            known_by_conn.setdefault(cid, {}).setdefault(
                (row["resource_kind"], row["schema_name"], row["resource_name"]), False
            )
            if row["target_kind"] == "resource" and row["description"]:
                shared_resource_desc[rkey] = {
                    "description": row["description"],
                    "updated_by_name": row["updated_by_name"],
                    "updated_at": row["updated_at"],
                }
            elif row["target_kind"] == "column" and row["description"]:
                described_cols.setdefault(rkey, set()).add(identifier_key(row["column_name"]))

        for row in comment_rows:
            cid = row["connection"]
            if family_by_id.get(cid) != "database":
                continue
            rkey = (cid, "table", row["schema_name"], row["table_name"])
            known_by_conn.setdefault(cid, {}).setdefault(
                ("table", row["schema_name"], row["table_name"]), False
            )
            if row["target_kind"] == "resource" and row["comment"]:
                db_resource_comment[rkey] = {"comment": row["comment"]}
            elif row["target_kind"] == "column" and row["comment"]:
                described_cols.setdefault(rkey, set()).add(identifier_key(row["column_name"]))

        for cid, rkeys in project_resources.items():
            expected_kind = "table" if family_by_id.get(cid) == "database" else "file"
            for item in rkeys:
                if item.kind == expected_kind:
                    known_by_conn.setdefault(cid, {}).setdefault((item.kind, item.schema, item.name), False)

        # For resources that have both cached columns and column descriptions, check if any described
        # column is outside the cached schema so sidebar counts match the detail view exactly.
        extra_column_counts: dict[tuple[str, str, str, str], int] = {}
        described_with_schema = [rkey for rkey in described_cols if col_counts.get(rkey, 0) > 0]
        if environment_id and described_with_schema:
            if len(described_with_schema) <= 100:
                for rkey in described_with_schema:
                    cached = store.catalog_columns_for_resource(
                        rkey[0], environment_id, rkey[1], rkey[2], rkey[3]
                    )
                    cached_keys = {identifier_key(col["column_name"]) for col in cached}
                    extra = len(described_cols[rkey] - cached_keys)
                    if extra:
                        extra_column_counts[rkey] = extra
            else:
                cached_key_sets: dict[tuple[str, str, str, str], set[str]] = {}
                for col in store.catalog_columns_for_connections(conn_ids, environment_id):
                    rkey = (
                        col["connection"],
                        col["resource_kind"],
                        col["schema_name"],
                        col["resource_name"],
                    )
                    if rkey in described_cols:
                        cached_key_sets.setdefault(rkey, set()).add(identifier_key(col["column_name"]))
                for rkey in described_with_schema:
                    extra = len(described_cols[rkey] - cached_key_sets.get(rkey, set()))
                    if extra:
                        extra_column_counts[rkey] = extra

        resources_by_conn: dict[str, list[Record]] = {}
        for conn in connections:
            cid = conn["id"]
            items: list[Record] = []
            for (kind, schema_name, resource_name), is_view in sorted(
                known_by_conn.get(cid, {}).items(),
                key=lambda pair: (pair[0][1].casefold(), pair[0][2].casefold(), pair[0][1], pair[0][2]),
            ):
                rkey = (cid, kind, schema_name, resource_name)
                cached_count = col_counts.get(rkey, 0)
                desc_count = len(described_cols.get(rkey, ()))
                total = cached_count + extra_column_counts.get(rkey, 0) if cached_count > 0 else desc_count
                items.append(
                    {
                        "kind": kind,
                        "schema": schema_name,
                        "name": resource_name,
                        "is_view": is_view,
                        "total_columns": total,
                        "described_columns": desc_count,
                    }
                )
            resources_by_conn[cid] = items

        return (
            states,
            resources_by_conn,
            described_cols,
            col_counts,
            shared_resource_desc,
            db_resource_comment,
        )

    def _ensure_search_index(self, environment_id: str | None) -> dict[str, list[_SearchEntry]]:
        """Build or reuse a folded search index across all connections for fast interactive search."""
        store = self.engine.store
        all_connections = store.all("connection")
        conn_ids = [c["id"] for c in all_connections]
        project_resources = self._project_resources_by_connection(conn_ids, environment_id)
        project_fingerprint = frozenset().union(*project_resources.values())
        cache_key = (
            environment_id or "",
            store.catalog_revision,
            store.shared_descriptions_revision,
            store.configuration_revision,
            project_fingerprint,
        )
        with self._lock:
            if self._search_cache_key == cache_key:
                return self._search_index

        conn_names = {c["id"]: c["name"] for c in all_connections}
        family_by_id = {
            c["id"]: (self.engine.catalog.connector(c["connector"]) or {}).get("family") or "database"
            for c in all_connections
        }

        cached_tables = (
            store.catalog_tables_for_connections(conn_ids, environment_id) if environment_id else []
        )
        cached_cols = (
            store.catalog_columns_for_connections(conn_ids, environment_id) if environment_id else []
        )
        shared_rows = store.shared_descriptions_for_connections(conn_ids)
        comment_rows = (
            store.database_comments_for_connections(conn_ids, environment_id) if environment_id else []
        )

        # Gather all known resources per connection.
        resources_set: dict[str, set[tuple[ResourceKind, str, str]]] = {cid: set() for cid in conn_ids}
        for row in cached_tables:
            cid = row["connection"]
            if family_by_id.get(cid) == "database":
                resources_set[cid].add(("table", row["schema_name"], row["table_name"]))

        # Per-resource text buffers. Shared descriptions take precedence over database comments.
        res_texts: dict[tuple[str, str, str, str], list[str]] = {}
        shared_res_present: set[tuple[str, str, str, str]] = set()
        col_texts: dict[tuple[str, str, str, str], dict[str, list[str]]] = {}
        shared_col_present: set[tuple[tuple[str, str, str, str], str]] = set()
        col_canonical: dict[tuple[str, str, str, str], dict[str, str]] = {}

        for row in cached_cols:
            cid = row["connection"]
            kind: ResourceKind = "table" if row["resource_kind"] == "table" else "file"
            expected = "table" if family_by_id.get(cid) == "database" else "file"
            if kind != expected:
                continue
            rkey = (cid, kind, row["schema_name"], row["resource_name"])
            resources_set.setdefault(cid, set()).add((kind, row["schema_name"], row["resource_name"]))
            ckey = identifier_key(row["column_name"])
            col_canonical.setdefault(rkey, {})[ckey] = row["column_name"]
            col_texts.setdefault(rkey, {}).setdefault(ckey, [row["column_name"]])

        for row in shared_rows:
            cid = row["connection"]
            kind = "table" if row["resource_kind"] == "table" else "file"
            expected = "table" if family_by_id.get(cid) == "database" else "file"
            if kind != expected:
                continue
            rkey = (cid, kind, row["schema_name"], row["resource_name"])
            resources_set.setdefault(cid, set()).add((kind, row["schema_name"], row["resource_name"]))
            if row["target_kind"] == "resource":
                if row["description"]:
                    shared_res_present.add(rkey)
                    res_texts.setdefault(rkey, []).append(row["description"])
            else:
                ckey = identifier_key(row["column_name"])
                col_canonical.setdefault(rkey, {}).setdefault(ckey, row["column_name"])
                parts = col_texts.setdefault(rkey, {}).setdefault(ckey, [row["column_name"]])
                if row["description"]:
                    shared_col_present.add((rkey, ckey))
                    parts.append(row["description"])

        for row in comment_rows:
            cid = row["connection"]
            if family_by_id.get(cid) != "database":
                continue
            rkey = (cid, "table", row["schema_name"], row["table_name"])
            resources_set.setdefault(cid, set()).add(("table", row["schema_name"], row["table_name"]))
            if row["target_kind"] == "resource":
                if row["comment"] and rkey not in shared_res_present:
                    res_texts.setdefault(rkey, []).append(row["comment"])
            else:
                ckey = identifier_key(row["column_name"])
                col_canonical.setdefault(rkey, {}).setdefault(ckey, row["column_name"])
                parts = col_texts.setdefault(rkey, {}).setdefault(ckey, [row["column_name"]])
                if row["comment"] and (rkey, ckey) not in shared_col_present:
                    parts.append(row["comment"])

        for cid, rkeys in project_resources.items():
            expected = "table" if family_by_id.get(cid) == "database" else "file"
            for item in rkeys:
                if item.kind == expected:
                    resources_set.setdefault(cid, set()).add((item.kind, item.schema, item.name))

        index: dict[str, list[_SearchEntry]] = {}
        for cid, items in resources_set.items():
            entries: list[_SearchEntry] = []
            cname = conn_names.get(cid, cid)
            for kind, schema_name, resource_name in items:
                rkey = (cid, kind, schema_name, resource_name)
                header_parts = [cname, schema_name, resource_name, *res_texts.get(rkey, ())]
                if schema_name:
                    header_parts.append(f"{schema_name}.{resource_name}")
                res_folded = fold_text(" ".join(p for p in header_parts if p))
                cols_map = col_texts.get(rkey, {})
                names_map = col_canonical.get(rkey, {})
                col_entries = tuple(
                    (names_map[ckey], fold_text(" ".join(parts))) for ckey, parts in cols_map.items()
                )
                entries.append(
                    _SearchEntry(
                        kind=kind,
                        schema=schema_name,
                        name=resource_name,
                        resource_folded=res_folded,
                        columns=col_entries,
                    )
                )
            index[cid] = entries

        with self._lock:
            self._search_cache_key = cache_key
            self._search_index = index
        return index

    def overview(self, user: Record, query: str = "") -> Record:
        """List visible connections and their cached tables/known files, filtered by `query`."""
        env = self.catalog_environment()
        env_id = env["id"] if env else None
        visible_projects = self._visible_projects_map(user)
        connections = self.visible_connections(user)
        states, resources_by_conn, _, _, _, _ = self._connection_resources(connections, env_id)

        terms = [term for term in fold_text(query).split() if term]
        matches_by_conn: dict[str, dict[tuple[str, str, str], list[str]]] | None = None
        if terms:
            search_index = self._ensure_search_index(env_id)
            matches_by_conn = {}
            for conn in connections:
                cid = conn["id"]
                matched: dict[tuple[str, str, str], list[str]] = {}
                for entry in search_index.get(cid, ()):
                    resource_match = all(term in entry.resource_folded for term in terms)
                    matched_cols: list[str] = []
                    for col_name, col_folded in entry.columns:
                        if all(term in entry.resource_folded or term in col_folded for term in terms) and any(
                            term in col_folded for term in terms
                        ):
                            matched_cols.append(col_name)
                    if resource_match or matched_cols:
                        matched[(entry.kind, entry.schema, entry.name)] = matched_cols[:MAX_MATCHED_COLUMNS]
                matches_by_conn[cid] = matched

        payload_connections: list[Record] = []
        for conn in connections:
            cid = conn["id"]
            info = self._connection_info(user, conn, visible_projects, states.get(cid))
            items = resources_by_conn.get(cid, [])
            if matches_by_conn is not None:
                matched_map = matches_by_conn.get(cid, {})
                filtered: list[Record] = []
                for item in items:
                    key = (item["kind"], item["schema"], item["name"])
                    if key in matched_map:
                        filtered.append({**item, "matched_columns": matched_map[key]})
                items = filtered
            info["resources"] = items
            payload_connections.append(info)

        return {
            "environment": env,
            "is_admin": user["role"] == "admin",
            "query": query,
            "connections": payload_connections,
        }

    def searchable(self, user: Record) -> list[tuple[Record, list[_SearchEntry]]]:
        """The connections an account sees, each with the folded texts of its tables and files."""
        environment = self.catalog_environment()
        index = self._ensure_search_index(environment["id"] if environment else None)
        return [(c, index.get(c["id"], [])) for c in self.visible_connections(user)]

    def described(self, connection: str, kind: str, schema: str, name: str) -> tuple[str, list[Record]]:
        """The description of a table or file, and its columns, for an account that sees its connection."""
        environment = self.catalog_environment()
        key = ResourceKey(connection, "table" if kind == "table" else "file", schema, name)
        information, columns, _ = self._assemble_resource_columns(
            connection, environment["id"] if environment else None, key
        )
        return information["description"], columns

    def _normalize_resource_key(
        self, connection: Record, definition: Record, kind: str, schema: str, name: str
    ) -> ResourceKey:
        expected_kind: ResourceKind = "table" if definition.get("family") == "database" else "file"
        if kind != expected_kind:
            raise Problem("Resource kind does not match the connection family", 422)
        if expected_kind == "table":
            if not schema.strip() or not name.strip():
                raise Problem("Specify both schema and table name", 422)
            return ResourceKey(connection["id"], "table", schema.strip(), name.strip())
        cleaned = normalize_storage_path(name)
        if not cleaned:
            raise Problem("Specify a file path under the connection", 422)
        return ResourceKey(connection["id"], "file", "", cleaned)

    @staticmethod
    def _resolve_columns(
        cached_cols: list[Record],
        shared_cols: dict[str, Record],
        db_cols: dict[str, str],
    ) -> list[Record]:
        """Order cached columns + described extras and resolve shared descriptions over DB comments."""
        sh_by_key = {identifier_key(col): (col, row) for col, row in shared_cols.items()}
        db_by_key = {identifier_key(col): (col, text) for col, text in db_cols.items()}

        ordered: list[tuple[str, str]] = []
        seen_keys: set[str] = set()
        for col in cached_cols:
            ckey = identifier_key(col["column_name"])
            if ckey not in seen_keys:
                seen_keys.add(ckey)
                ordered.append((col["column_name"], col["data_type"]))
        extras: list[str] = []
        for col_name in [*shared_cols.keys(), *db_cols.keys()]:
            ckey = identifier_key(col_name)
            if ckey not in seen_keys:
                seen_keys.add(ckey)
                extras.append(col_name)
        ordered.extend((col_name, "") for col_name in sorted(extras, key=lambda s: (s.casefold(), s)))

        columns: list[Record] = []
        for ordinal, (col_name, data_type) in enumerate(ordered, start=1):
            ckey = identifier_key(col_name)
            sh_row = shared_cols.get(col_name) or (sh_by_key[ckey][1] if ckey in sh_by_key else None)
            sh_text = sh_row["description"] if sh_row else ""
            db_text = db_cols.get(col_name) or (db_by_key[ckey][1] if ckey in db_by_key else "")
            if sh_text:
                text, origin = sh_text, "shared"
            elif db_text:
                text, origin = db_text, "database"
            else:
                text, origin = "", None
            columns.append(
                {
                    "ordinal": ordinal,
                    "name": col_name,
                    "type": data_type,
                    "description": text,
                    "origin": origin,
                    "shared_description": sh_text,
                    "database_comment": db_text,
                    "updated_by_name": sh_row["updated_by_name"] if sh_row else None,
                    "updated_at": sh_row["updated_at"] if sh_row else None,
                }
            )
        return columns

    def _assemble_resource_columns(
        self,
        connection_id: str,
        environment_id: str | None,
        rkey: ResourceKey,
    ) -> tuple[Record, list[Record], Record | None]:
        """Build resolved resource description, ordered column rows, and latest edit metadata."""
        store = self.engine.store
        shared_rows = store.shared_descriptions_for_resource(connection_id, rkey.kind, rkey.schema, rkey.name)
        comment_rows = (
            store.database_comments_for_resource(connection_id, environment_id, rkey.schema, rkey.name)
            if environment_id and rkey.kind == "table"
            else []
        )
        cached_cols = (
            store.catalog_columns_for_resource(
                connection_id, environment_id, rkey.kind, rkey.schema, rkey.name
            )
            if environment_id
            else []
        )

        shared_res: Record | None = None
        shared_cols: dict[str, Record] = {}
        last_edited: Record | None = None
        for row in shared_rows:
            if row["updated_at"] and (last_edited is None or row["updated_at"] > last_edited["updated_at"]):
                last_edited = {
                    "author_name": row["updated_by_name"],
                    "updated_at": row["updated_at"],
                }
            if row["target_kind"] == "resource":
                shared_res = row
            else:
                shared_cols[row["column_name"]] = row

        db_res = ""
        db_cols: dict[str, str] = {}
        for row in comment_rows:
            if row["target_kind"] == "resource":
                db_res = row["comment"]
            else:
                db_cols[row["column_name"]] = row["comment"]

        shared_res_text = shared_res["description"] if shared_res else ""
        if shared_res_text:
            res_text, res_origin = shared_res_text, "shared"
        elif db_res:
            res_text, res_origin = db_res, "database"
        else:
            res_text, res_origin = "", None

        description_info: Record = {
            "text": res_text,
            "origin": res_origin,
            "shared_description": shared_res_text,
            "database_comment": db_res,
            "updated_by_name": shared_res["updated_by_name"] if shared_res else None,
            "updated_at": shared_res["updated_at"] if shared_res else None,
        }
        columns = self._resolve_columns(cached_cols, shared_cols, db_cols)
        return description_info, columns, last_edited

    def detail(self, user: Record, connection_id: str, kind: str, schema: str, name: str) -> Record:
        """Full details of one table, view or storage file: columns, origin, author, readers and overrides."""
        connection, definition = self.require_connection_visible(user, connection_id)
        rkey = self._normalize_resource_key(connection, definition, kind, schema, name)
        env = self.catalog_environment()
        env_id = env["id"] if env else None
        visible_projects = self._visible_projects_map(user)
        states = self.engine.store.catalog_connection_states([connection_id], env_id) if env_id else {}
        conn_info = self._connection_info(user, connection, visible_projects, states.get(connection_id))

        cached_table = (
            self.engine.store.catalog_table(connection_id, env_id, rkey.schema, rkey.name)
            if env_id and rkey.kind == "table"
            else None
        )
        is_view = bool(cached_table["is_view"]) if cached_table else False

        description_info, columns, last_edited = self._assemble_resource_columns(connection_id, env_id, rkey)
        col_lookup = {identifier_key(col["name"]): col for col in columns}

        readers: list[Record] = []
        hidden_project_count = 0
        visible_overrides: list[Record] = []
        hidden_override_projects = 0

        if env_id:
            for project in self._projects_for_connection(connection_id):
                source_map = self.engine.shared_descriptions.worktree_source_details(
                    project["main"], env_id, project["id"]
                )
                bindings = source_map.get(rkey)
                if not bindings:
                    continue
                is_visible = project["id"] in visible_projects
                if not is_visible:
                    hidden_project_count += 1
                    if any(
                        b["project_dataset_description"] or b["project_column_descriptions"] for b in bindings
                    ):
                        hidden_override_projects += 1
                    continue
                seen_nodes: set[str] = set()
                for binding in bindings:
                    node_id = binding["node_id"]
                    if node_id not in seen_nodes:
                        seen_nodes.add(node_id)
                        readers.append(
                            {
                                "project_id": project["id"],
                                "project_name": project["name"],
                                "worktree_id": project["main"],
                                "node_id": node_id,
                                "node_label": binding["node_label"],
                            }
                        )
                    proj_ds = binding["project_dataset_description"]
                    if proj_ds:
                        visible_overrides.append(
                            {
                                "project_id": project["id"],
                                "project_name": project["name"],
                                "worktree_id": project["main"],
                                "node_id": node_id,
                                "node_label": binding["node_label"],
                                "target": "resource",
                                "column": "",
                                "project_description": proj_ds,
                                "catalog_description": description_info["text"],
                                "catalog_origin": description_info["origin"],
                            }
                        )
                    for col_name, col_desc in sorted(
                        binding["project_column_descriptions"].items(),
                        key=lambda pair: (pair[0].casefold(), pair[0]),
                    ):
                        matched_col = col_lookup.get(identifier_key(col_name))
                        visible_overrides.append(
                            {
                                "project_id": project["id"],
                                "project_name": project["name"],
                                "worktree_id": project["main"],
                                "node_id": node_id,
                                "node_label": binding["node_label"],
                                "target": "column",
                                "column": matched_col["name"] if matched_col else col_name,
                                "project_description": col_desc,
                                "catalog_description": matched_col["description"] if matched_col else "",
                                "catalog_origin": matched_col["origin"] if matched_col else None,
                            }
                        )

        readers.sort(
            key=lambda item: (
                item["project_name"].casefold(),
                item["node_label"].casefold(),
                item["project_id"],
                item["node_id"],
            )
        )
        visible_overrides.sort(
            key=lambda item: (
                item["project_name"].casefold(),
                item["target"] != "resource",
                item["column"].casefold(),
                item["node_label"].casefold(),
            )
        )
        described_count = sum(1 for col in columns if col["description"])

        return {
            "connection": conn_info,
            "environment": env,
            "resource": {
                "kind": rkey.kind,
                "schema": rkey.schema,
                "name": rkey.name,
                "is_view": is_view,
            },
            "description": description_info,
            "last_edited": last_edited,
            "column_count": len(columns),
            "described_count": described_count,
            "columns": columns,
            "read_by": {
                "readers": readers,
                "hidden_project_count": hidden_project_count,
            },
            "overrides": {
                "items": visible_overrides,
                "hidden_project_count": hidden_override_projects,
            },
        }

    def store_database_discovery(
        self, connection_id: str, environment_id: str, result: Record
    ) -> Record | None:
        """Persist tables, columns and comments returned by `connection_probe.objects`."""
        comments = result.pop("_comments", None)
        columns_map = result.pop("_columns", None)
        columns_by_table = (
            {
                (schema_name, table_name): cols
                for schema_name, tables_map in columns_map.items()
                for table_name, cols in tables_map.items()
            }
            if columns_map is not None
            else None
        )
        state = self.engine.store.save_catalog_database_schema(
            connection_id,
            environment_id,
            result.get("tables", []),
            columns_by_table,
            truncated=bool(result.get("truncated")),
        )
        if comments is not None:
            comments_by_table = {
                (schema_name, table_name): entry
                for schema_name, tables_map in comments.items()
                for table_name, entry in tables_map.items()
            }
            listed_tables = (
                [(item["schema"], item["name"]) for item in result.get("tables", [])]
                if result.get("truncated")
                else None
            )
            self.engine.store.replace_database_comments(
                connection_id, environment_id, comments_by_table, tables=listed_tables
            )
        return state

    def refresh_connection(self, user: Record, connection_id: str) -> Record:
        """On-demand schema refresh for one database connection in the catalog environment."""
        _connection, definition = self.require_connection_visible(user, connection_id)
        env = self._require_catalog_environment()
        env_id = env["id"]
        if definition.get("family") != "database":
            raise Problem(
                "Storage connections are browsed folder by folder instead of listing every file", 422
            )
        secrets: list[str] = []
        try:
            captured_map, secrets = self.engine.catalog.capture([connection_id], env_id)
            captured = captured_map[connection_id]
            self._validate_local_roots(user, connection_id, captured)
            imports = self.engine.store.get("settings", "offline_extensions", {})
            try:
                result = connection_probe.run(
                    self.engine.pool.connections.probe_config(),
                    captured_map,
                    imports,
                    secrets,
                    include_comments=True,
                    include_columns=True,
                )
            except Problem:
                listed = self.engine.session_objects_for_environment(
                    env_id,
                    captured["alias"],
                    include_comments=True,
                    include_columns=True,
                )
                if listed is None:
                    raise
                result = listed
        except Problem as error:
            message = redact(str(error), secrets)
            self.engine.store.record_catalog_refresh_error(connection_id, env_id, message)
            raise Problem(message, error.status, error.detail) from None

        state = self.store_database_discovery(connection_id, env_id, result)
        return {
            "connection": connection_id,
            "environment": env_id,
            "table_count": len(result.get("tables", [])),
            "truncated": bool(result.get("truncated")),
            "refreshed_at": state["refreshed_at"] if state else None,
        }

    def list_files(self, user: Record, connection_id: str, path: str = "", prefix: str = "") -> Record:
        """Browse one folder level of a storage connection in the catalog environment."""
        connection, definition = self.require_connection_visible(user, connection_id)
        env = self._require_catalog_environment()
        env_id = env["id"]
        if definition.get("family") != "storage":
            raise Problem(f"Connection {connection_id} is not a file storage location", 422)
        captured_map, secrets = self.engine.catalog.capture([connection_id], env_id)
        captured = captured_map[connection_id]
        self._validate_local_roots(user, connection_id, captured)
        try:
            listed = storage_listing.level(captured, path, prefix)
        except Problem as error:
            raise Problem(redact(str(error), secrets), error.status, error.detail) from None

        clean_folder = storage_listing.folder_path(path)
        _, resources_by_conn, _, _, _, _ = self._connection_resources([connection], env_id)
        known_files = {item["name"] for item in resources_by_conn.get(connection_id, [])}

        entries: list[Record] = []
        for entry in listed["entries"]:
            full_path = f"{clean_folder}/{entry['name']}" if clean_folder else entry["name"]
            entries.append(
                {
                    **entry,
                    "full_path": full_path,
                    "known": entry["kind"] == "file" and full_path in known_files,
                }
            )
        return {
            "connection": connection_id,
            "environment": env_id,
            "path": clean_folder,
            "entries": entries,
            "truncated": bool(listed.get("truncated")),
        }

    def inspect_file(self, user: Record, connection_id: str, path: str) -> Record:
        """Read and cache column names and types for one storage file on demand."""
        _connection, definition = self.require_connection_visible(user, connection_id)
        env = self._require_catalog_environment()
        env_id = env["id"]
        if definition.get("family") != "storage":
            raise Problem(f"Connection {connection_id} is not a file storage location", 422)
        clean_path = storage_listing.folder_path(path)
        if not clean_path:
            raise Problem("Choose a file below the connection root", 422)
        captured_map, secrets = self.engine.catalog.capture([connection_id], env_id)
        captured = captured_map[connection_id]
        self._validate_local_roots(user, connection_id, captured)
        imports = self.engine.store.get("settings", "offline_extensions", {})
        result = connection_probe.run(
            self.engine.pool.connections.probe_config(),
            captured_map,
            imports,
            secrets,
            file_schema=clean_path,
        )
        columns = result.get("columns", [])
        self.engine.store.save_catalog_resource_columns(
            connection_id, env_id, "file", "", clean_path, columns
        )
        return {
            "connection": connection_id,
            "environment": env_id,
            "path": clean_path,
            "columns": columns,
        }

    def save_descriptions(
        self,
        user: Record,
        *,
        connection: str,
        kind: ResourceKind,
        schema: str,
        name: str,
        entries: list[tuple[str, str, str] | tuple[str, str, str, str | None]],
    ) -> Record:
        """Save shared descriptions for one resource directly from the Data Catalog."""
        conn, definition = self.require_connection_editable(user, connection)
        rkey = self._normalize_resource_key(conn, definition, kind, schema, name)
        for entry in entries:
            target_kind, column_name = entry[0], entry[1]
            if target_kind == "column" and not column_name.strip():
                raise Problem("Specify a column name", 422)
        changed = self.engine.store.save_shared_descriptions(
            rkey.connection,
            rkey.kind,
            rkey.schema,
            rkey.name,
            entries,
            author_id=user["id"],
            author_name=user["username"],
        )
        return {
            "changed": changed,
            "shared_revision": self.engine.store.shared_descriptions_revision,
        }

    def history(
        self, user: Record, connection_id: str, kind: str, schema: str, name: str, limit: int = 100
    ) -> Record:
        """Audit trail of shared description edits for one resource, newest first."""
        conn, definition = self.require_connection_visible(user, connection_id)
        rkey = self._normalize_resource_key(conn, definition, kind, schema, name)
        can_edit, edit_reason = self.can_edit_connection(user, conn)
        entries = self.engine.store.shared_description_history(
            rkey.connection,
            resource_kind=rkey.kind,
            schema_name=rkey.schema,
            resource_name=rkey.name,
            limit=limit,
        )
        shared_rows = self.engine.store.shared_descriptions_for_resource(
            rkey.connection, rkey.kind, rkey.schema, rkey.name
        )
        current_resource = ""
        current_columns: dict[str, str] = {}
        for row in shared_rows:
            if row["target_kind"] == "resource":
                current_resource = row["description"]
            else:
                current_columns[row["column_name"]] = row["description"]
        return {
            "entries": entries,
            "current": {
                "resource": current_resource,
                "columns": current_columns,
            },
            "can_edit": can_edit,
            "edit_reason": edit_reason,
        }

    def export_rows(
        self,
        user: Record,
        connection_id: str,
        *,
        kind: str | None = None,
        schema: str = "",
        name: str = "",
    ) -> Record:
        """Return one row per column for a single resource or an entire connection."""
        conn, definition = self.require_connection_visible(user, connection_id)
        family = definition.get("family") or "database"
        expected_kind: ResourceKind = "table" if family == "database" else "file"
        env = self.catalog_environment()
        env_id = env["id"] if env else None

        if name:
            rkey = self._normalize_resource_key(conn, definition, kind or expected_kind, schema, name)
            _, cols, _ = self._assemble_resource_columns(connection_id, env_id, rkey)
            rows = [
                {
                    "kind": rkey.kind,
                    "schema": rkey.schema,
                    "resource": rkey.name,
                    "column": col["name"],
                    "type": col["type"],
                    "description": col["description"],
                    "origin": col["origin"] or "",
                    "shared_description": col["shared_description"],
                    "database_comment": col["database_comment"],
                }
                for col in cols
            ]
            scope = "resource"
        else:
            _, resources_by_conn, _, _, _, _ = self._connection_resources([conn], env_id)
            resource_items = resources_by_conn.get(connection_id, [])
            store = self.engine.store
            cached_cols = store.catalog_columns_for_connections([connection_id], env_id) if env_id else []
            shared_rows = store.shared_descriptions_for_connections([connection_id])
            comment_rows = (
                store.database_comments_for_connections([connection_id], env_id)
                if env_id and family == "database"
                else []
            )

            cols_by_res: dict[tuple[str, str, str], list[Record]] = {}
            for col in cached_cols:
                cols_by_res.setdefault(
                    (col["resource_kind"], col["schema_name"], col["resource_name"]), []
                ).append(col)

            shared_by_res: dict[tuple[str, str, str], dict[str, Record]] = {}
            for row in shared_rows:
                if row["target_kind"] == "column" and row["description"]:
                    shared_by_res.setdefault(
                        (row["resource_kind"], row["schema_name"], row["resource_name"]), {}
                    )[row["column_name"]] = row

            comments_by_res: dict[tuple[str, str, str], dict[str, str]] = {}
            for row in comment_rows:
                if row["target_kind"] == "column" and row["comment"]:
                    comments_by_res.setdefault(("table", row["schema_name"], row["table_name"]), {})[
                        row["column_name"]
                    ] = row["comment"]

            rows = []
            for item in resource_items:
                key = (item["kind"], item["schema"], item["name"])
                resolved_cols = self._resolve_columns(
                    cols_by_res.get(key, []),
                    shared_by_res.get(key, {}),
                    comments_by_res.get(key, {}),
                )
                for col in resolved_cols:
                    rows.append(
                        {
                            "kind": item["kind"],
                            "schema": item["schema"],
                            "resource": item["name"],
                            "column": col["name"],
                            "type": col["type"],
                            "description": col["description"],
                            "origin": col["origin"] or "",
                            "shared_description": col["shared_description"],
                            "database_comment": col["database_comment"],
                        }
                    )
            scope = "connection"

        return {
            "connection": {
                "id": conn["id"],
                "name": conn["name"],
                "family": family,
            },
            "environment": env,
            "scope": scope,
            "rows": rows,
        }

    def import_descriptions(
        self,
        user: Record,
        *,
        connection: str,
        resources: list[tuple[str, str, str, list[tuple[str, str, str]]]],
    ) -> Record:
        """Atomically import shared description updates for one table or an entire connection."""
        conn, definition = self.require_connection_editable(user, connection)
        prepared: list[tuple[str, str, str, list[tuple[str, str, str]]]] = []
        for kind, schema, name, entries in resources:
            rkey = self._normalize_resource_key(conn, definition, kind, schema, name)
            for target_kind, column_name, _ in entries:
                if target_kind == "column" and not column_name.strip():
                    raise Problem("Specify a column name", 422)
            prepared.append((rkey.kind, rkey.schema, rkey.name, entries))
        changed_count = self.engine.store.save_shared_descriptions_batch(
            connection,
            prepared,
            author_id=user["id"],
            author_name=user["username"],
        )
        return {
            "changed_count": changed_count,
            "shared_revision": self.engine.store.shared_descriptions_revision,
        }
