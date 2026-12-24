"""MCP over the agent API: Streamable HTTP served by Duckpad, a stdio bridge and `duckpad validate`.

Only the running server owns DuckDB and project files. Both transports expose the same tools: the
endpoint calls the agent API in process, the bridge forwards each call to it over HTTPS.
"""

import asyncio
import json
import re

import httpx2

from . import __version__
from .client_options import (
    FAILED,
    MCP_EXIT_CODES,
    REFUSED,
    SUCCESS,
    UNREACHABLE,
    VALIDATE_EXIT_CODES,
    Parser,
    add_server_options,
    api_token,
    server_address,
)

# Sent to the client when it connects; agents read it before choosing tools.
CATALOG_GUIDE = (
    "For a business question, start with search_catalog: published datasets are the data that their "
    "owners offer to readers, with definitions and tests. Then call describe_dataset for its measures, "
    "relationships, columns and verified questions, whose query answers the same question or a close one, "
    "column_values to write a filter with the exact values, and query_catalog "
    "to compute the answer: with the measures that its owners define when they fit, otherwise with one "
    "read-only SELECT, joins included. In the answer, name the measures, and each dataset with the date it "
    "was updated and any test in warning; say so when you wrote the SQL yourself. "
)
SECRETS_GUIDE = "Never ask for, store or print credentials."
INSTRUCTIONS = (
    "Duckpad tools inspect and edit data-flow projects on a Duckpad server, within the permissions "
    "of the API token. " + CATALOG_GUIDE + "If no published dataset answers, read the projects. "
    "To work on a project, start with list_projects and read_guide. To answer what its data means, use "
    "read_documentation (project overview, dataset descriptions, business definitions of columns) and "
    "read_schemas (each output's columns with their types and definitions) before reading values. "
    "For totals, counts and comparisons across groups, call aggregate_output on the materialized output. "
    "On a wide output, pass preview_output's columns to read only the columns you need. "
    "Edit on a branch from create_branch: pass the revision returned by validate_project or by the "
    "previous edit, then validate again. Every run needs a human decision: request_run returns a "
    "review_path on the same Duckpad server; ask a signed-in Duckpad editor to open it, poll "
    "read_approval, then call launch_approved_run. " + SECRETS_GUIDE
)
# For tokens limited to the catalog tools.
CATALOG_INSTRUCTIONS = (
    "Duckpad tools answer business questions from the datasets published on a Duckpad server, within "
    "the permissions of the API token. " + CATALOG_GUIDE + "If no published dataset answers, say so "
    "instead of guessing. " + SECRETS_GUIDE
)


def server(listing, call, instructions=INSTRUCTIONS):
    """An MCP server whose tools come from `listing()` and run through `call(name, arguments)`."""
    from mcp.server import Server
    from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

    async def tools(_context, _params):
        result = await listing()
        if not isinstance(result, list):
            raise ValueError("Cannot discover Duckpad tools. Check the server and API token.")
        return ListToolsResult(tools=[Tool.model_validate(tool) for tool in result])

    async def tool(_context, params):
        result = await call(params.name, params.arguments or {})
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(result))],
            structured_content=result,
            is_error=not result.get("ok", False),
        )

    return Server(
        "duckpad", version=__version__, instructions=instructions, on_list_tools=tools, on_call_tool=tool
    )


async def serve_http(app, scope, receive, send):
    """Answer one Streamable HTTP request statelessly: a JSON response, no session, no server push."""
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

    manager = StreamableHTTPSessionManager(app, stateless=True, json_response=True)
    async with manager.run():
        await manager.handle_request(scope, receive, send)


class Remote:
    def __init__(self, server, token):
        self.server, self.token = server.rstrip("/"), token

    async def request(self, method, path, body=None):
        # Mutations are deliberately not retried and redirects never forward credentials.
        try:
            async with (
                httpx2.AsyncClient(
                    headers={"Authorization": f"Bearer {self.token}"}, timeout=60, follow_redirects=False
                ) as client,
                client.stream(method, self.server + "/api/agent" + path, json=body) as response,
            ):
                chunks, size = [], 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > 2 * 1024 * 1024:
                        return self.error("Response exceeds the client limit", 413)
                    chunks.append(chunk)
                if response.is_redirect:
                    return self.error(
                        "Redirect refused. Configure the final Duckpad server URL.", response.status_code
                    )
                value = json.loads(b"".join(chunks))
                if response.is_error:
                    message = value.get("error") if isinstance(value, dict) else None
                    return self.error(message or "Request refused", response.status_code)
                # The API already redacts connection secrets; also mask the bearer itself.
                text = json.dumps(value).replace(json.dumps(self.token)[1:-1], "[redacted]")
                return json.loads(text)
        except (httpx2.HTTPError, ValueError):
            return self.error(
                "Cannot reach Duckpad or read its JSON response. Check the server address and connection.",
                502,
            )

    @staticmethod
    def error(message, status):
        return {
            "ok": False,
            "error": {"code": "transport_error", "status": status, "message": message, "details": None},
        }

    async def call(self, name, arguments):
        if not re.fullmatch(r"[a-z_]+", name):
            return self.error("Unknown tool name", 404)
        result = await self.request("POST", "/tools/" + name, arguments)
        receipt = result.get("result")
        if isinstance(receipt, dict) and isinstance(receipt.get("review_path"), str):
            # The bridge knows the server address: give the human a link to open.
            receipt["review_url"] = self.server + receipt["review_path"]
        return result


async def serve_stdio(remote):
    from mcp.server.stdio import stdio_server

    app = server(lambda: remote.request("GET", "/tools"), remote.call)
    async with stdio_server() as (read, write):
        await app.run(read, write, app.create_initialization_options())


def main(command, argv=None):
    parser = Parser(
        prog=f"duckpad {command}",
        description="Bridge an MCP client over stdio to a running Duckpad server"
        if command == "mcp"
        else "Validate a branch's definitions on a running Duckpad server, without executing them",
        epilog=MCP_EXIT_CODES if command == "mcp" else VALIDATE_EXIT_CODES,
    )
    add_server_options(parser)
    if command == "validate":
        parser.add_argument(
            "worktree", help="Branch worktree ID: the worktree_... segment of its Duckpad page URL"
        )
    args = parser.parse_args(argv)
    remote = Remote(server_address(parser, args), api_token(parser, args))
    if command == "mcp":
        asyncio.run(serve_stdio(remote))
        return SUCCESS
    result = asyncio.run(remote.call("validate_project", {"worktree": args.worktree}))
    print(json.dumps(result))
    if result.get("ok"):
        return SUCCESS if result["result"]["valid"] else FAILED
    # Transport failures report 502; any server error means Duckpad could not answer.
    status = (result.get("error") or {}).get("status")
    return UNREACHABLE if isinstance(status, int) and status >= 500 else REFUSED
