// @vitest-environment happy-dom
import { act, cleanup, renderHook } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { streamAssistant } from "./api";
import type { AssistantTurn, Conversation } from "./assistantTypes";
import type { useShell } from "./shell";
import { useAssistantStream } from "./useAssistantStream";
import type { useWorktree } from "./worktree";

vi.mock("./api", () => ({
  api: vi.fn(),
  send: (body: unknown) => ({ method: "POST", body: JSON.stringify(body) }),
  streamAssistant: vi.fn(),
}));

afterEach(cleanup);

const context: AssistantTurn["context"] = {
  page: "projects",
  project: null,
  worktree: "",
  branch: "",
  node: "",
  file: "",
  environment: "",
};
const empty: Conversation = { id: "c1", title: "", updated: "", turns: [] };

/** The stream hook with the conversation state AssistantChat gives it. */
function useChat() {
  const [conversation, setConversation] = useState<Conversation | null>(empty);
  const stream = useAssistantStream({
    conversation,
    setConversation,
    setTitle: () => {},
    list: async () => {},
    worktree: { id: "" } as ReturnType<typeof useWorktree>,
    drafts: {} as ReturnType<typeof useShell>["drafts"],
    context,
    selected: { provider: "primary", kind: "openai", model: "test" },
    undoing: false,
    draft: "",
    setDraft: () => {},
    maximized: false,
    followingRef: { current: true },
    enabled: true,
  });
  return { setConversation, stream };
}

it("shows a turn whose stream failed once, from the refetched conversation", async () => {
  vi.mocked(streamAssistant).mockImplementation(
    async (_url, _body, receive) => {
      receive({ type: "start", conversation: "c1", turn: "turn_1" });
      receive({ type: "text", text: "Partial" });
      throw new Error("Network error");
    },
  );
  const { result } = renderHook(useChat);
  await act(() => result.current.stream.submit("Explain the flow"));
  expect(result.current.stream.error).toBe("Network error");
  expect(result.current.stream.pending?.text).toBe("Partial");
  // AssistantChat refetches the conversation once the stream is no longer busy.
  const saved: AssistantTurn = {
    id: "turn_1",
    user: "Explain the flow",
    text: "Partial",
    tools: [],
    context,
    provider: "primary",
    model: "test",
    status: "error",
    error: "",
  };
  act(() => result.current.setConversation({ ...empty, turns: [saved] }));
  expect(result.current.stream.pending).toBeNull();
});
