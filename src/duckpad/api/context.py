"""Services shared by the application's router factories."""

from dataclasses import dataclass

from ..access import Access
from ..assistant.service import Assistant
from ..auth import Auth
from ..jobs import Jobs
from ..monitoring import Monitoring
from ..notifications import Notifications
from ..oauth import OAuth
from ..oidc import OIDC
from ..run_approvals import RunApprovals
from ..scenarios import Scenarios
from ..services import Services


@dataclass(frozen=True)
class Context:
    services: Services
    auth: Auth
    oidc: OIDC
    oauth: OAuth
    run_approvals: RunApprovals
    jobs: Jobs
    scenarios: Scenarios
    notifications: Notifications
    monitoring: Monitoring
    assistant: Assistant

    @property
    def access(self) -> Access:
        return self.services.engine.access
