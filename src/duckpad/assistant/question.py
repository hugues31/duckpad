"""Try a question: one business question on published datasets, answered as an external agent would.

The model gets what a Catalog only token gives over MCP: the same instructions, the four catalog
tools and nothing else. It is told neither the page nor the dataset it is asked from, so that
whoever defines a dataset sees what an agent makes of it. Nothing is kept of the exchange.
"""

import asyncio
import json
import threading

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, AgentRunResultEvent, CancellationToken, Tool
from pydantic_ai.exceptions import RunCancelled, RunTimedOut
from pydantic_ai.messages import FunctionToolCallEvent

from ..mcp_server import CATALOG_INSTRUCTIONS
from ..util import Problem, now
from .config import Configuration, provider_error
from .gateway import TURN_TIMEOUT
from .registry import TOOLS
from .service import USAGE_LIMITS, blocking, guarded
from .tools import Dependencies

# How the answer is shown. What the tools are for is only in what every agent reads.
FRAMING = """
Today is {today}. Answer the question in its own language, in one or two short sentences, with the figures
in bold and without a heading, a list or a table. Under your sentences, the reader sees the rows of your last
query_catalog call, with its measures, filters, datasets, SQL, the date of its data and its tests. So make
that last call return the figures you give, all of them and nothing else. Do not name the datasets, their
dates or their tests in your sentences, whatever is asked above: only a test in warning. When there are
many rows, give the most telling figures only. When a word of the question has several meanings in the catalog,
choose the likeliest and say which one you chose."""


class QuestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=500, pattern=r"\S")


class Questions:
    def __init__(self, assistant):
        self.assistant, self.configuration = assistant, assistant.configuration
        self.guard = threading.Lock()
        # The question that each account waits for: asking another one stops it.
        self.active = {}

    def ask(self, user, token, data):
        """Admit a question, and return its response stream with what cancels it."""
        config = self.configuration.get()
        if not config["enabled"]:
            raise Problem("The assistant is disabled", 403)
        if not config["allow_data"]:
            raise Problem("The assistant cannot read data", 403)
        model = config["default_model"]
        provider = self.configuration.select(config, config["default_provider"], model)
        deps = Dependencies(
            self.assistant.services,
            self.assistant.auth,
            token,
            self.configuration,
            config["revision"],
            {},
            secrets=Configuration.credentials(config),
        )
        deps.check(data=True)
        cancellation = CancellationToken()
        with self.guard:
            previous, self.active[user["id"]] = self.active.get(user["id"]), cancellation
        if previous:
            previous.cancel()
        return self.stream(data.question.strip(), provider, model, deps, cancellation), cancellation

    def release(self, user, cancellation):
        with self.guard:
            if self.active.get(user["id"]) is cancellation:
                self.active.pop(user["id"])
        cancellation.cancel()

    async def stream(self, question, provider, name, deps, cancellation):
        """Each step of the search, then the answer with the last query that a tool computed."""

        def event(kind, **content):
            return json.dumps(deps.safe({"type": kind, **content}), ensure_ascii=False) + "\n"

        result = {"status": "complete", "text": "", "answer": None, "error": ""}
        try:
            async with self.configuration.model(provider, name) as model:
                agent = Agent[Dependencies, str](
                    model,
                    deps_type=Dependencies,
                    tools=[
                        Tool(guarded(spec.function), sequential=True, max_retries=spec.retries)
                        for spec in TOOLS.values()
                        if spec.mcp == "catalog"
                    ],
                    instructions=CATALOG_INSTRUCTIONS + FRAMING.format(today=now()[:10]),
                    model_settings={"max_tokens": 4096},
                    retries=1,
                )
                async with agent.run_stream_events(
                    question,
                    deps=deps,
                    usage_limits=USAGE_LIMITS,
                    timeout=TURN_TIMEOUT,
                    cancellation_token=cancellation,
                ) as stream:
                    async for item in stream:
                        if isinstance(item, FunctionToolCallEvent):
                            arguments = item.part.args_as_dict()
                            yield event(
                                "step", tool=item.part.tool_name, dataset=str(arguments.get("dataset") or "")
                            )
                        elif isinstance(item, AgentRunResultEvent):
                            result["text"] = item.result.output.strip()
            # Access that was lost since the last tool call also hides what it read.
            await blocking(deps.check)
            result["answer"] = deps.answer
        except RunTimedOut as error:
            await blocking(self.configuration.log_failure, error, provider, name)
            result.update(status="error", error="The assistant timed out. Try a narrower question.")
        except RunCancelled:
            result.update(status="stopped")
        except Problem as error:
            result.update(status="error", text="", error=str(error))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            await blocking(self.configuration.log_failure, error, provider, name)
            result.update(status="error", error=provider_error(error))
        yield event("done", **result)
