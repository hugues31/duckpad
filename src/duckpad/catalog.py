"""Declarative connector definitions and environment-specific connections."""

from __future__ import annotations

import copy
import re
from collections.abc import Callable

import duckdb

from . import secret_references
from .builtin_connectors import BUILTIN_CONNECTORS
from .secret_references import is_reference
from .templates import IDENTIFIER, REFERENCE
from .types import Connections, Record
from .util import Problem, digest, qi
from .worker_connections import database_files, setup_connections

MASK = "••••"
KINDS = ("connector", "connection")
RESERVED_PARAMETERS = {"alias", "secret_name"}
PARAMETER_TYPES = ("text", "number", "boolean", "file", "choice")
# Optional parameter fields the connection form displays instead of the name.
DESCRIPTIVE_FIELDS = ("label", "description")
# Databases are attached and read as tables; file storage is a location for file nodes, below its root.
FAMILIES = ("database", "storage")
# Who may edit shared descriptions stored with a connection.
DESCRIPTION_EDITORS = ("editors", "admins")
# Catalog identifiers.
NAME = re.compile(r"[A-Za-z][\w-]*")


def require_type(value, expected, field):
    """Report malformed JSON without echoing potentially secret values."""
    if not isinstance(value, expected):
        label = {str: "a string", bool: "a boolean", list: "an array", dict: "an object"}[expected]
        raise Problem(f"{field} must be {label}", 422)


def check_fields(data, fields, path):
    require_type(data, dict, path)
    for name, expected in fields.items():
        if name in data:
            require_type(data[name], expected, f"{path}.{name}")


def check_shape(kind, data):
    """Check containers and known fields before business rules; preserve extra metadata and values."""
    fields: dict[str, type] = dict.fromkeys(("id", "name"), str)
    if kind == "connector":
        fields.update(
            description=str,
            family=str,
            compatibility=str,
            init_sql=str,
            parameters=list,
            extensions=list,
            capabilities=list,
        )
    else:
        fields.update(connector=str, environments=dict, secret_fields=list, description_editors=str)
    check_fields(data, fields, kind)
    if kind == "connector":
        for index, parameter in enumerate(data.get("parameters", [])):
            check_fields(
                parameter,
                {"name": str, "type": str, "secret": bool, "label": str, "description": str, "choices": list},
                f"connector.parameters[{index}]",
            )
            for position, choice in enumerate(parameter.get("choices", [])):
                require_type(choice, str, f"connector.parameters[{index}].choices[{position}]")
        for index, extension in enumerate(data.get("extensions", [])):
            check_fields(extension, {"name": str, "repository": str}, f"connector.extensions[{index}]")
        for index, capability in enumerate(data.get("capabilities", [])):
            require_type(capability, str, f"connector.capabilities[{index}]")
    else:
        # Unlike a connector definition, a connection is stored in columns: no free metadata.
        if unknown := sorted(data.keys() - fields.keys()):
            raise Problem(f"Unknown connection fields: {', '.join(unknown)}", 422)
        require_type(data.get("name"), str, "connection.name")
        for environment, values in data.get("environments", {}).items():
            require_type(values, dict, f"connection.environments.{environment}")
        for index, field in enumerate(data.get("secret_fields", [])):
            require_type(field, str, f"connection.secret_fields[{index}]")


def secret_names(definition):
    """Names of a connector's parameters that must never be displayed or recorded."""
    return {p["name"] for p in definition.get("parameters", []) if p.get("secret")}


def executable(definition):
    """A definition without the documentation that never changes what its setup does."""
    result = {k: v for k, v in definition.items() if k not in ("name", "description", "compatibility")}
    result["parameters"] = [
        {k: v for k, v in parameter.items() if k not in DESCRIPTIVE_FIELDS}
        for parameter in definition.get("parameters", [])
    ]
    return result


def redact(text: str, secrets: list[str]) -> str:
    """Mask secret values, including their SQL-escaped form, in displayed text."""
    mask = redactor(secrets)
    return mask(text) if mask else text


def redactor(secrets: list[str]) -> Callable[[str], str] | None:
    """`redact` for many texts, with the secret values prepared once; None when there is none to mask."""
    values = sorted((str(v) for v in secrets if v is not None and str(v)), key=len, reverse=True)
    if not values:
        return None
    forms = [(value, value.replace("'", "''")) for value in values]

    def mask(text: str) -> str:
        for value, escaped in forms:
            text = text.replace(value, MASK).replace(escaped, MASK)
        return text

    return mask


class Catalog:
    def __init__(self, store):
        self.store = store
        self._validated = set()
        self.on_change = lambda: None

    def connector(self, identity):
        """The definition in effect: an administrator's version, else the built-in one, else None."""
        stored = self.store.get("connector", identity)
        if stored is None and identity in BUILTIN_CONNECTORS:
            return copy.deepcopy(BUILTIN_CONNECTORS[identity])
        return stored

    def connectors(self):
        """Built-in definitions, customized ones replaced by their override, then custom types.

        `origin` tells them apart: built-in, customized or custom.
        """
        stored = {connector["id"]: connector for connector in self.store.all("connector")}
        listed = []
        for identity, builtin in BUILTIN_CONNECTORS.items():
            override = stored.pop(identity, None)
            listed.append(
                {**override, "origin": "customized"}
                if override is not None
                else {**copy.deepcopy(builtin), "origin": "built-in"}
            )
        return listed + [{**connector, "origin": "custom"} for connector in stored.values()]

    def public(self):
        connections = copy.deepcopy(self.store.all("connection"))
        for connection in connections:
            definition = self.connector(connection["connector"]) or {}
            hidden = set(connection.pop("secret_fields")) | secret_names(definition)
            for values in connection["environments"].values():
                for name in hidden:
                    # A reference names where the secret is, not the secret.
                    if values.get(name) and not is_reference(values[name]):
                        values[name] = MASK
        return {
            "connectors": self.connectors(),
            "connections": connections,
            "shared_description_counts": self.store.shared_description_counts(),
            "environments": self.environment_names(),
            "environment_details": self.environments(),
            "duckdb_version": duckdb.__version__,
        }

    def environments(self):
        return self.store.all("environment")

    def environment_names(self):
        return [item["id"] for item in self.environments()]

    def environment(self, identity):
        environment = self.store.get("environment", identity)
        if environment is None:
            raise Problem("Unknown environment", 404)
        return environment

    def catalog_environment(self):
        """The single environment configured to feed the catalog, or None."""
        for item in self.environments():
            if item.get("feeds_catalog"):
                return item
        return None

    def save_environment(self, data, *, create=False):
        with self.store.transaction() as session:
            identity = data["id"]
            existing = self.store.get("environment", identity)
            if create and existing is not None:
                raise Problem("An environment with this identifier already exists", 409)
            if not create and existing is None:
                raise Problem("Unknown environment", 404)
            record = dict(data)
            if record.get("feeds_catalog") is None:
                record["feeds_catalog"] = False if create else bool(existing.get("feeds_catalog", False))
            else:
                record["feeds_catalog"] = bool(record["feeds_catalog"])
            if record["feeds_catalog"]:
                self.store.clear_catalog_environment(except_id=identity, session=session)
            self.store.put("environment", identity, record)
            if create:
                for connection in self.store.all("connection"):
                    connection["environments"][identity] = {}
                    self.store.put("connection", connection["id"], connection)

    def validate_environment_deletion(self, identity):
        self.environment(identity)
        if len(self.environments()) == 1:
            raise Problem("Keep at least one environment", 409)

    def delete_environment(self, identity):
        with self.store.transaction():
            self.validate_environment_deletion(identity)
            self.store.delete("environment", identity)

    def save(self, kind, data, *, create=False, before_change=None):
        """Validate and prepare the edit before resetting execution state or writing."""
        self.check(kind, data, create=create)
        if before_change is not None:
            before_change()
        with self.store.transaction():
            if kind == "connector" and data == BUILTIN_CONNECTORS.get(data["id"]):
                # Saving a built-in unchanged keeps it following the release.
                self.store.delete("connector", data["id"])
            else:
                self.store.put(kind, data["id"], data)
            sealed = kind == "connector" and self.track_secret_fields(data["id"])
        if sealed:
            self.store.compact()
        self.on_change()

    def reset(self, identity, *, before_change=None):
        """Delete the override of a customized built-in, which then matches the running release."""
        if identity not in BUILTIN_CONNECTORS:
            raise Problem("Only built-in connectors can be reset", 404)
        if self.store.get("connector", identity) is None:
            return
        if before_change is not None:
            before_change()
        with self.store.transaction():
            self.store.delete("connector", identity)
            sealed = self.track_secret_fields(identity)
        if sealed:
            self.store.compact()
        self.on_change()

    def track_secret_fields(self, connector=None):
        """Record parameters a definition made secret on its connections, so the store seals them.

        A parameter stays sealed after its definition stops marking it secret. Returns whether
        a connection changed; `Store.compact` then drops the pages that held the plain values.
        """
        changed = False
        for connection in self.store.all("connection"):
            if connector is not None and connection["connector"] != connector:
                continue
            fields = sorted(
                set(connection["secret_fields"]) | secret_names(self.connector(connection["connector"]) or {})
            )
            if fields != connection["secret_fields"]:
                self.store.put("connection", connection["id"], {**connection, "secret_fields": fields})
                changed = True
        return changed

    def check(self, kind, data: Record, *, create=False):
        """Validate a connector or connection and complete it for storage, without writing it."""
        if kind not in KINDS:
            raise Problem("Unknown catalog entity", 404)
        check_shape(kind, data)
        if not NAME.fullmatch(str(data.get("id", ""))):
            raise Problem(
                "Use an identifier starting with a letter and containing letters, numbers, hyphens or underscores"
            )
        if kind == "connection":
            previous: Record | None = self.store.get("connection", data["id"])
            if create and previous is not None:
                raise Problem(
                    "A connection with this identifier already exists", 409, {"code": "connection_exists"}
                )
            if not create and previous is None:
                raise Problem("Connection does not exist", 404, {"code": "connection_missing"})
            previous = previous or {"environments": {}, "secret_fields": []}
            definition = self.connector(str(data.get("connector", "")))
            if not definition:
                raise Problem("Connector definition does not exist")
            if not isinstance(data.get("environments"), dict):
                raise Problem("A connection needs settings for each environment")
            if set(data["environments"]) - set(self.environment_names()):
                raise Problem("Choose existing environments")
            if previous.get("connector") != data["connector"]:
                names = {parameter["name"] for parameter in definition.get("parameters", [])}
                data["environments"] = {
                    env: {key: value for key, value in values.items() if key in names}
                    for env, values in data["environments"].items()
                }
            data["secret_fields"] = sorted(set(previous["secret_fields"]) | secret_names(definition))
            editors = data.get("description_editors", previous.get("description_editors", "editors"))
            if editors not in DESCRIPTION_EDITORS:
                raise Problem("Connection description_editors must be editors or admins", 422)
            data["description_editors"] = editors
            for env, values in data["environments"].items():
                for key in data["secret_fields"]:
                    if values.get(key) == MASK:
                        values[key] = previous["environments"].get(env, {}).get(key, "")
                for key, value in values.items():
                    if is_reference(value):
                        if key not in secret_names(definition):
                            raise Problem(f"Only secret parameters can name a server secret, not {key}")
                        secret_references.validate(value)
        else:
            # Listings add the origin; it is not part of the definition.
            data.pop("origin", None)
            if create and self.connector(data["id"]) is not None:
                raise Problem(
                    "A connector with this identifier already exists", 409, {"code": "connector_exists"}
                )
            self.validate_definition(data)
        return data

    def delete(self, kind, identity, *, before_change=None):
        if kind not in KINDS:
            raise Problem("Unknown catalog entity", 404)
        if kind == "connector" and identity in BUILTIN_CONNECTORS:
            raise Problem("Built-in connectors cannot be deleted; reset a customized one instead", 409)
        if kind == "connector" and any(c["connector"] == identity for c in self.store.all("connection")):
            raise Problem("Remove this connector's connections before deleting it", 409)
        if before_change is not None:
            before_change()
        self.store.delete(kind, identity)
        self.on_change()

    def validate_definition(self, definition):
        check_shape("connector", definition)
        fingerprint = digest(definition)
        if fingerprint in self._validated:
            return
        if definition.get("family") not in FAMILIES:
            raise Problem("Connector family must be database or storage")
        parameters = definition.get("parameters", [])
        names = [parameter.get("name", "") for parameter in parameters]
        if len(names) != len(set(names)):
            raise Problem("Connector parameter names must be unique")
        if definition["family"] == "storage" and not any(
            parameter.get("name") == "root" and parameter.get("type", "text") in ("text", "file")
            for parameter in parameters
        ):
            raise Problem("Storage connectors must declare a text root parameter: a folder or a URI prefix")
        for parameter in parameters:
            name, kind = parameter.get("name", ""), parameter.get("type", "text")
            if name in RESERVED_PARAMETERS or not IDENTIFIER.fullmatch(name):
                raise Problem("Connector parameters must be identifiers other than alias and secret_name")
            if kind not in PARAMETER_TYPES:
                raise Problem(f"Unsupported connector parameter type: {kind}")
            choices = parameter.get("choices")
            if (kind == "choice") != (choices is not None):
                raise Problem(f"Parameter {name}: choices go with the choice type, and only with it")
            if choices is not None and (not choices or not all(choices) or len(set(choices)) != len(choices)):
                raise Problem(f"Parameter {name}: list distinct, nonempty choices")
            if choices is not None and "default" in parameter and parameter["default"] not in choices:
                raise Problem(f"Parameter {name}: the default must be one of its choices")
        if not set(definition.get("capabilities", [])) <= {"read", "write"}:
            raise Problem("Connector capabilities must be read and/or write")
        for extension in definition.get("extensions", []):
            if not IDENTIFIER.fullmatch(extension.get("name", "")):
                raise Problem("Invalid extension name")
        sql = re.sub(r"--[^\n]*|/\*.*?\*/", "", definition.get("init_sql", ""), flags=re.DOTALL)
        declared = set(names) | RESERVED_PARAMETERS
        for key in REFERENCE.findall(sql):
            if key not in declared:
                raise Problem(f"Undeclared connector parameter: {key}")
        sample = REFERENCE.sub(lambda m: qi(m[1]) if m[1] in RESERVED_PARAMETERS else "'value'", sql)
        try:
            with duckdb.connect() as db:
                statements = db.extract_statements(sample)
            for statement in statements:
                query = statement.query.strip().rstrip(";").strip()
                if statement.type == duckdb.StatementType.ATTACH:
                    if not re.search(r'\bAS\s+"alias"(?:\s*\(|$)', query, re.IGNORECASE):
                        raise Problem("ATTACH must use the assigned {{ alias }}")
                elif statement.type == duckdb.StatementType.CREATE:
                    if not re.match(
                        r'^CREATE\s+OR\s+REPLACE\s+TEMPORARY\s+SECRET\s+"secret_name"\s*\(',
                        query,
                        re.IGNORECASE,
                    ):
                        raise Problem("Connection setup may only create an assigned temporary secret")
                elif statement.type == duckdb.StatementType.LOAD:
                    name = query.split(None, 1)[1].strip("\"'")
                    if name not in {ext["name"] for ext in definition.get("extensions", [])}:
                        raise Problem("LOAD must refer to a declared extension")
                else:
                    raise Problem(
                        "Initialization is reserved for LOAD, temporary secrets and ATTACH; put data operations in source or export nodes"
                    )
        except duckdb.Error as error:
            raise Problem(f"Invalid connector initialization SQL: {error}") from error
        self._validated.add(fingerprint)

    def capture(
        self, references: list[str], environment: str, *, resolve: bool = True
    ) -> tuple[Connections, list[str]]:
        """Without `resolve`, server secrets stay references: enough for fingerprints, never for a worker."""
        captured, secrets = {}, []
        for reference in set(references):
            connection = self.store.get("connection", reference)
            if not connection:
                raise Problem(f"Missing connection: {reference}")
            captured[reference], hidden = self.capture_connection(
                reference, connection, environment, resolve=resolve
            )
            secrets += hidden
        return captured, secrets

    def capture_draft(self, data: Record, environment: str) -> tuple[Connections, list[str]]:
        """Capture a connection as edited in its form, saved or not, like a run would in one environment.

        Masked secrets keep the stored values of the connection being edited.
        """
        check_shape("connection", data)
        data = copy.deepcopy(data)
        data["id"] = data.get("id") or "unsaved"
        data = self.check("connection", data, create=self.store.get("connection", data["id"]) is None)
        if environment not in self.environment_names():
            raise Problem("Unknown environment", 404)
        captured, secrets = self.capture_connection(data["id"], data, environment)
        return {data["id"]: captured}, secrets

    def capture_connection(
        self, reference: str, connection: Record, environment: str, *, resolve: bool = True
    ) -> tuple[Record, list[str]]:
        """The definition, values and runtime names of one connection in an environment, with its secrets."""
        secrets = []
        definition = self.connector(connection["connector"])
        if not definition:
            raise Problem(f"Missing connector definition: {connection['connector']}")
        self.validate_definition(definition)
        if environment not in connection["environments"]:
            raise Problem(f"Connection {reference} has no configuration for {environment}")
        values = copy.deepcopy(connection["environments"][environment])
        current_secrets = secret_names(definition)
        hidden = set(connection["secret_fields"]) | current_secrets
        for name, value in values.items():
            if not is_reference(value):
                continue
            if name not in current_secrets:
                raise Problem(f"Connection {reference}: {name} is no longer secret; enter its value")
            if resolve:
                try:
                    values[name] = secret_references.resolve(value)
                except Problem as error:
                    raise Problem(f"Connection {reference}: {error} ({environment})") from None
        for p in definition.get("parameters", []):
            name = p["name"]
            if name not in values:
                if "default" not in p:
                    raise Problem(f"Connection {reference} requires {name} in {environment}")
                values[name] = p["default"]
            if is_reference(values[name]):
                continue
            kind = p.get("type", "text")
            if kind == "number" and (
                isinstance(values[name], bool) or not isinstance(values[name], (int, float))
            ):
                raise Problem(f"Connection {reference}: {name} requires a number")
            if kind == "boolean" and not isinstance(values[name], bool):
                raise Problem(f"Connection {reference}: {name} requires a boolean")
            if kind == "choice" and values[name] not in p["choices"]:
                raise Problem(f"Connection {reference}: invalid choice for {name}")
        # Retained fields stay private even after a connector edit or reset removes their parameter.
        secrets.extend(value for name, value in values.items() if name in hidden and not is_reference(value))
        # The probe and worker must attach the same file, including relative paths,
        # home expansion and symlinks. The sandbox grants its resolved parent.
        for name, path in database_files(definition, values).items():
            resolved = str(path)
            if name in hidden and resolved != values[name]:
                secrets.append(resolved)
            values[name] = resolved
        public_values = {k: v for k, v in values.items() if k not in hidden}
        captured = {
            "definition": definition,
            "values": values,
            "settings": public_values,
            "name": connection["name"],
            # Secret parameters authenticate; the settings that select data are not secret. Rotating
            # a credential therefore never makes results stale.
            "fingerprint": digest([executable(definition), public_values]),
            "alias": "conn_" + digest(reference)[:12],
            "secret_name": "secret_" + digest(reference)[:12],
        }
        return captured, secrets

    def prepare(self, db, captured, offline=None):
        if offline is None:
            offline = self.store.get("settings", "offline_extensions", {}) if self else {}
        if hasattr(db, "setup"):
            db.setup(captured, offline)
        else:
            setup_connections(db, captured, offline)
