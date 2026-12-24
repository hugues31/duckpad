"""The tools external agents see are a public contract: their names and argument schemas are pinned.

Set DUCKPAD_UPDATE_CONTRACTS=1 to rewrite the snapshot after an intended change, then review its
diff: renaming a tool or an argument, or making an argument required, breaks MCP clients.
"""

from helpers import assert_contract

from duckpad import agent_tools
from duckpad.assistant.registry import TOOLS as REGISTRY
from duckpad.assistant.registry import offered


def published():
    return {
        name: {key: tool.definition[key] for key in ("inputSchema", "annotations")}
        for name, tool in agent_tools.TOOLS.items()
    }


def test_published_tool_names_and_schemas_match_the_snapshot():
    assert_contract(
        "mcp_tools",
        published(),
        "published MCP tools",
        "The published MCP tools changed: renaming a tool or an argument breaks MCP clients.",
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
        assert annotations["readOnlyHint"] is (spec.mcp in ("read", "catalog")), name
        assert ("revision" in tool.definition["inputSchema"]["properties"]) is (spec.mcp == "edit"), name
        properties = tool.definition["inputSchema"]["properties"]
        if spec.mcp == "catalog":
            # Published datasets belong to no branch.
            assert not {"worktree", "environment"} & set(properties), name
        elif spec.mcp != "read":
            assert "worktree" in tool.definition["inputSchema"]["required"], name
