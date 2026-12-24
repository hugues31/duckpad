"""The editor's project snapshot with permissions and computed presentation data."""

from . import builtin_templates, variables
from .editor_definitions import definitions
from .python_policy import get_policy
from .services import Services
from .types import Record


def project_view(services: Services, user: Record, worktree: str) -> Record:
    """The snapshot the editor polls; its nested values are shared with caches: serialize only."""
    store, projects, catalog, engine = services.store, services.projects, services.catalog, services.engine
    access = engine.access
    result = projects.snapshot(worktree, committed=True, shared=True)
    project = result["worktree"]["project"]
    result["role"] = access.role(user, project)
    result["shared_descriptions_revision"] = store.shared_descriptions_revision
    # The release's code of every built-in, which a project only holds once it replaces or links it.
    result["builtin_templates"] = dict(builtin_templates.BUILTINS)
    result["python_enabled"] = get_policy(store, project)["enabled"]
    result["connections"] = []
    for c in store.connection_summaries(project):
        definition = catalog.connector(c["connector"]) or {}
        result["connections"].append(
            {
                "id": c["id"],
                "name": c["name"],
                "family": definition.get("family"),
                "capabilities": definition.get("capabilities", []),
            }
        )
    key = (worktree, result["revision"])
    derived = projects.cached(projects.views, key)
    if derived is None:
        derived = definitions(result)
        projects.cached(projects.views, key, derived)
    result.update(derived)
    result["variables"] = (
        variables.summary(
            result["bundle"],
            catalog.environment_names(),
            {
                environment: engine.pool.computed(worktree, environment, result["bundle"])
                for environment in catalog.environment_names()
            },
        )
        if result["bundle"]
        else None
    )
    result["partitions"] = {
        environment: engine.partitions.describe(
            worktree, environment, bundle=result["bundle"], revision=result["revision"]
        )
        for environment in catalog.environment_names()
    }
    if problems := engine.semantics.warnings(user, result):
        # The snapshot is shared between accounts: its own list never changes.
        result["warnings"] = [*result["warnings"], *problems]
    return result
