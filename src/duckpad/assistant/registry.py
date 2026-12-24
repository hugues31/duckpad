"""The tools of the assistant and of external agents, and when each surface offers them.

A tool is a function decorated with `tool`, in any module that `service` or `agent_tools`
imports. Its options are the only place that says when it is offered and how it is called, in
the assistant and over MCP: one registry serves both surfaces.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ToolSpec:
    function: Callable
    # What a response needs to offer the tool:
    # - "read": nothing more than the conversation, on every page;
    # - "data": an instance that lets the assistant read result values;
    # - "write": an open branch its user can edit, which the tool changes or runs.
    needs: Literal["read", "data", "write"] = "read"
    # Every call waits for the user's explicit approval in the chat. Editing tools ask for it
    # themselves, only when the conversation has read outside the open project.
    approval: bool = False
    # Corrections allowed for rejected arguments: tools whose arguments are validated by
    # operation-specific models get one more than the default.
    retries: int | None = None
    # How external agents call the tool over MCP and the agent API, if at all:
    # - "read": with a reader's access, on any branch the token can open;
    # - "write": on a branch the token can edit, such as cancel_run;
    # - "edit": a write that saves project files, guarded by the revision the agent last read;
    # - "catalog": a read of published datasets, outside any branch. A Catalog only token opens
    #   these tools and no other.
    # Names and argument schemas of these tools are public: tests/fixtures/contracts/mcp_tools.json pins them.
    mcp: Literal["read", "write", "edit", "catalog"] | None = None
    # Whether the assistant offers the tool; the external-agent workflow (branches, run requests)
    # has its own tools.
    assistant: bool = True


TOOLS: dict[str, ToolSpec] = {}


def tool(function=None, **options):
    """Register a tool under its function name."""

    def register(function):
        TOOLS[function.__name__] = ToolSpec(function, **options)
        return function

    return register(function) if function else register


def offered(*, data, write):
    """The tools of a response, given what it may do beyond reading."""
    allowed = {"read": True, "data": data, "write": write}
    return [spec for spec in TOOLS.values() if spec.assistant and allowed[spec.needs]]
