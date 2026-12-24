// @vitest-environment happy-dom
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import type { PublishedDataset } from "./publishedDatasets";
import type { Answer, QuestionEvent, VerifiedQuestion } from "./questions";
import { ShellContext, type Shell } from "./shell";
import TryQuestion from "./TryQuestion";

const { apiMock, streamMock } = vi.hoisted(() => ({
  apiMock: vi.fn(),
  streamMock: vi.fn(),
}));
vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  api: apiMock,
  streamEvents: streamMock,
}));

const QUESTION = "Margin rate by segment in Q3 2026?";
const answer: Answer = {
  query: {
    measures: ["margin_rate", "orders"],
    group_by: ["customers.segment", "order_date:month"],
    filters: [{ column: "channel", op: "in", value: ["Web", "Retail"] }],
    period: { start: "2026-07-01", end: "2026-09-30" },
  },
  dataset: "sales",
  columns: [
    { name: "customers.segment", type: "VARCHAR" },
    { name: "order_date:month", type: "DATE" },
    { name: "margin_rate", type: "DOUBLE" },
    { name: "orders", type: "BIGINT" },
  ],
  rows: [["Business", "2026-07-01", 0.3775, 644]],
  truncated: false,
  datasets: [
    {
      dataset: "sales",
      name: "Order margin",
      updated: new Date().toISOString(),
      tests: { state: "passed", passed: 3, warnings: [] },
    },
  ],
  measures: [
    {
      name: "margin_rate",
      formula: "SUM(margin) / SUM(amount)",
      description: "",
      format: "percent",
    },
    { name: "orders", formula: "COUNT(*)", description: "", format: "number" },
  ],
  relationships: [
    {
      name: "customers",
      dataset: "customers",
      dataset_name: "Customers",
      columns: { customer_id: "customer_id" },
    },
  ],
  period: { column: "order_date", start: "2026-07-01", end: "2026-09-30" },
  sql: "SELECT 1 AS computed",
  sql_author: "duckpad",
};
const verified: VerifiedQuestion = {
  question: QUESTION,
  dataset: "sales",
  query: answer.query,
  author: "Camille",
  verified: "2026-12-12",
  closed: true,
  state: "same",
  measure: "",
  error: null,
  error_detail: null,
};

let options: Record<string, unknown>;
let computed: () => Promise<unknown>;
let saves: { body: Record<string, unknown> }[];
let save: () => Promise<unknown>;
beforeEach(() => {
  options = { enabled: true, allow_data: true, default_model: "model" };
  computed = () => new Promise(() => undefined);
  save = () => Promise.resolve({ dataset: {}, waits: false });
  saves = [];
  apiMock.mockImplementation((path: string, init?: RequestInit) => {
    if (path === "/assistant/options") return Promise.resolve(options);
    if (path.endsWith("/questions")) {
      saves.push({ body: JSON.parse(init!.body as string) });
      return save();
    }
    return computed();
  });
});
afterEach(() => {
  cleanup();
  apiMock.mockReset();
  streamMock.mockReset();
});

/** What the model answers, after the steps of its search. */
const answers = (done: Partial<Extract<QuestionEvent, { type: "done" }>>) =>
  streamMock.mockImplementation(
    (_path, _body, onEvent: (event: QuestionEvent) => void) => {
      onEvent({ type: "step", tool: "describe_dataset", dataset: "sales" });
      onEvent({
        type: "done",
        status: "complete",
        text: "It was **37.8 %**.",
        answer,
        error: "",
        ...done,
      });
      return Promise.resolve();
    },
  );

function show({
  role = "editor",
  admin = false,
  questions = [] as VerifiedQuestion[],
  opened = null as string | null,
} = {}) {
  render(
    <MemoryRouter>
      <ShellContext
        value={
          {
            openModal: vi.fn(),
            workspace: { user: { role: admin ? "admin" : "user" } },
          } as unknown as Shell
        }
      >
        <TryQuestion
          dataset={
            {
              id: "sales",
              name: "Order margin",
              role,
              questions,
              data: { id: "copy" },
            } as unknown as PublishedDataset
          }
          environment="prod"
          opened={opened}
        />
      </ShellContext>
    </MemoryRouter>,
  );
}
const field = () =>
  screen.getByRole<HTMLInputElement>("textbox", { name: "Try a question" });
async function ask(question = QUESTION) {
  await waitFor(() => expect(field()).toBeTruthy());
  fireEvent.change(field(), { target: { value: question } });
  await waitFor(() =>
    expect(
      screen.getByRole<HTMLButtonElement>("button", { name: "Ask" }).disabled,
    ).toBe(false),
  );
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
}
const line = (label: string) =>
  screen.getByText(label, { selector: "dt" }).nextElementSibling!.textContent;

it("answers with the sentence, the rows, how they were computed and the SQL", async () => {
  answers({});
  show();
  await ask();
  expect((await screen.findByText("37.8 %")).tagName).toBe("STRONG");
  const [head, row] = screen.getAllByRole("row");
  expect(head.textContent).toBe("segmentorder_datemargin_rateorders");
  expect(row.textContent).toBe("BusinessJul 202637.75%644");
  expect(line("Measures")).toBe(
    "margin_rate = SUM(margin) / SUM(amount), orders",
  );
  expect(line("Split by")).toBe(
    "segment of Customers, joined on customer_id, order_date · by month",
  );
  expect(line("Filter")).toBe(
    "order_date from Jul 1 to Sep 30, 2026channel = Web or Retail",
  );
  expect(line("Data")).toMatch(/^prod result of today.* · 3 of 3 tests pass$/);
  expect(screen.queryByText("SELECT 1 AS computed")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "View SQL" }));
  expect(screen.getByText("SELECT 1 AS computed")).toBeTruthy();
});

it("tells an answer by free SQL apart", async () => {
  answers({
    answer: {
      ...answer,
      query: { sql: "SELECT 1" },
      dataset: undefined,
      measures: undefined,
      period: undefined,
      sql_author: "agent",
    },
  });
  show();
  await ask();
  expect(await screen.findByText(/Free SQL written by the model/)).toBeTruthy();
});

it("fills in the question that the URL asks, and opens the one it names", async () => {
  show({ questions: [verified], opened: "How many orders?" });
  await waitFor(() => expect(document.activeElement).toBe(field()));
  expect(field().value).toBe("How many orders?");
  const row = () => screen.getByRole("button", { name: new RegExp(QUESTION) });
  expect(row().getAttribute("aria-expanded")).toBe("false");
  cleanup();
  show({ questions: [verified], opened: QUESTION });
  expect(row().getAttribute("aria-expanded")).toBe("true");
  expect(field().value).toBe("");
});

it("sends a reader to the dataset that answers, and never offers to save", async () => {
  answers({
    answer: {
      ...answer,
      dataset: "visits",
      datasets: [
        { ...answer.datasets[0], dataset: "visits", name: "Store visits" },
      ],
    },
  });
  show({ role: "reader" });
  await ask();
  expect(
    (await screen.findByRole("link", { name: "Store visits" })).getAttribute(
      "href",
    ),
  ).toBe(
    `/catalog?${new URLSearchParams({ dataset: "visits", question: QUESTION })}`,
  );
  expect(screen.queryByRole("button", { name: /Save as/ })).toBeNull();
});

it("stops the model, and drops what it says afterwards", async () => {
  let late: (event: QuestionEvent) => void;
  let signal: AbortSignal;
  streamMock.mockImplementation((_path, _body, onEvent, given) => {
    late = onEvent;
    signal = given;
    return new Promise(() => undefined);
  });
  show();
  await ask();
  expect(screen.getByRole("status").textContent).toBe("Thinking…");
  fireEvent.click(screen.getByRole("button", { name: "Stop" }));
  expect(signal!.aborted).toBe(true);
  late!({ type: "done", status: "complete", text: "Late", answer, error: "" });
  expect(screen.queryByText("Late")).toBeNull();
  expect(screen.getByRole("button", { name: "Ask" })).toBeTruthy();
});

it("says what to set, and who can", async () => {
  options = { enabled: false, allow_data: false, default_model: "" };
  show();
  expect(await screen.findByText(/need an AI provider/)).toBeTruthy();
  expect(screen.getByText(/An administrator can change this/)).toBeTruthy();
  expect(screen.queryByRole("textbox")).toBeNull();
  cleanup();
  options = { enabled: true, allow_data: false, default_model: "model" };
  show({ admin: true });
  expect(await screen.findByText(/may not read data/)).toBeTruthy();
  expect(
    screen
      .getByRole("link", { name: "Open the assistant settings" })
      .getAttribute("href"),
  ).toBe("/instance-settings/assistant");
});

it("saves the answer on screen, and shows the new one when the data changed", async () => {
  answers({});
  show();
  await ask();
  save = () =>
    Promise.reject(
      new ApiError("Changed", 409, {
        code: "question_answer_changed",
        answer: { ...answer, rows: [["Business", "2026-07-01", 0.41, 650]] },
      } as never),
    );
  const submit = async () => {
    fireEvent.click(
      await screen.findByRole("button", { name: "Save as verified question" }),
    );
    fireEvent.click(screen.getByRole("checkbox", { name: /period is over/ }));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  };
  await submit();
  expect(saves[0].body).toEqual({
    question: QUESTION,
    query: answer.query,
    answer: {
      columns: answer.columns.map(({ name }) => name),
      rows: answer.rows,
      truncated: false,
    },
    closed: true,
  });
  expect(screen.getByText("41%")).toBeTruthy();
  expect(screen.getByText(/The data changed since this answer/)).toBeTruthy();
  // The sentence of the model gave the previous figures.
  expect(screen.queryByText("37.8 %")).toBeNull();
  save = () => Promise.resolve({ dataset: {}, waits: false });
  await submit();
  expect((saves[1].body.answer as { rows: unknown }).rows).toEqual([
    ["Business", "2026-07-01", 0.41, 650],
  ]);
  expect(screen.getByText("Verified question")).toBeTruthy();
});

it("shows both answers of a question that changed, to accept or to correct", async () => {
  computed = () =>
    Promise.resolve({
      question: verified,
      answer: { ...answer, rows: [["Business", "2026-07-01", 0.41, 650]] },
      reference: {
        columns: [],
        rows: answer.rows,
        truncated: false,
        by: "Camille",
        at: "",
      },
      same: false,
    });
  show({ questions: [{ ...verified, state: "changed" }], opened: QUESTION });
  const row = screen.getByRole("button", { name: /Margin rate by segment/ });
  expect(row.textContent).toBe(
    `${QUESTION}Verified by Camille · Dec 12, 2026 · the answer changed`,
  );
  const [before, now] = await screen.findAllByRole("table");
  expect(within(before).getByText("37.75%")).toBeTruthy();
  expect(within(now).getByText("41%")).toBeTruthy();
  fireEvent.click(
    screen.getByRole("button", { name: "Accept the new answer" }),
  );
  await waitFor(() => expect(saves).toHaveLength(1));
  expect(saves[0].body).toMatchObject({ replaces: QUESTION, closed: true });

  fireEvent.click(await screen.findByRole("button", { name: "Correct" }));
  expect(field().value).toBe(QUESTION);
  answers({});
  await ask("Margin rate by segment from July to September 2026?");
  fireEvent.click(
    await screen.findByRole("button", { name: "Save as verified question" }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(saves).toHaveLength(2));
  expect(saves[1].body).toMatchObject({
    question: "Margin rate by segment from July to September 2026?",
    replaces: QUESTION,
    closed: true,
  });
});

it("names the measure that is gone, and computes nothing", async () => {
  show({
    role: "reader",
    questions: [
      {
        ...verified,
        author: "",
        state: "measure_missing",
        measure: "margin_rate",
      },
    ],
    opened: QUESTION,
  });
  expect(
    screen.getByRole("button", { name: /Margin rate by segment/ }).textContent,
  ).toContain("Verified · Dec 12, 2026 · the measure margin_rate is gone");
  await waitFor(() => expect(field()).toBeTruthy());
  expect(apiMock.mock.calls.map(([path]) => path)).toEqual([
    "/assistant/options",
  ]);
  expect(screen.queryByRole("button", { name: "Correct" })).toBeNull();
});
