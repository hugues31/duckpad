"""The tools external agents see are a public contract: their names and argument schemas are pinned.

Set DUCKPAD_UPDATE_CONTRACTS=1 to rewrite the snapshot after an intended change, then review its
diff: renaming a tool or an argument, or making an argument required, breaks MCP clients.
"""

import json
import os
from pathlib import Path

from duckpad import agent_tools
from duckpad.assistant.registry import TOOLS as REGISTRY
from duckpad.assistant.registry import offered

SNAPSHOT = Path(__file__).parent / "fixtures" / "contracts" / "mcp_tools.json"


def published():
    return {
        name: {key: tool.definition[key] for key in ("inputSchema", "annotations")}
        for name, tool in agent_tools.TOOLS.items()
    }


def test_published_tool_names_and_schemas_match_the_snapshot():
    current = json.dumps(published(), indent=2, sort_keys=True) + "\n"
    if os.environ.get("DUCKPAD_UPDATE_CONTRACTS") == "1":
        SNAPSHOT.write_text(current, encoding="utf-8")
    assert current == SNAPSHOT.read_text(encoding="utf-8"), (
        "The published MCP tools changed. If intended, rerun with DUCKPAD_UPDATE_CONTRACTS=1 and "
        "review the snapshot diff."
    )


def test_one_registry_serves_the_assistant_and_external_agents():
    assert set(agent_tools.TOOLS) == {name for name, spec in REGISTRY.items() if spec.mcp}
    assistant = {spec.function.__name__ for spec in offered(data=True, write=True)}
    # Launching asks for approval in the chat; external agents request a reviewed run instead.
    # Connection details stay out of MCP, which exposes no connection-management tool.
    assert assistant - set(agent_tools.TOOLS) == {"launch_run", "read_connections"}
    assert set(agent_tools.TOOLS) - assistant == {
        "create_branch",
        "launch_approved_run",
        "list_templates",
        "read_approval",
        "request_run",
        "validate_project",
    }


def test_access_levels_follow_what_each_tool_does():
    for name, spec in REGISTRY.items():
        if not spec.mcp:
            continue
        tool = agent_tools.TOOLS[name]
        annotations = tool.definition["annotations"]
        # A tool the assistant offers only with an editable branch needs one over MCP too.
        if spec.needs == "write":
            assert spec.mcp in ("write", "edit"), name
        assert annotations["readOnlyHint"] is (spec.mcp == "read"), name
        assert ("revision" in tool.definition["inputSchema"]["properties"]) is (spec.mcp == "edit"), name
        if spec.mcp != "read":
            assert "worktree" in tool.definition["inputSchema"]["required"], name
