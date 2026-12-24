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
import ResultsSemantics from "./ResultsSemantics";
import { PublishedReminders } from "./SchemaImpact";
import type { SemanticsContext } from "./semantics";
import { ShellContext, type Shell } from "./shell";
import type { Bundle, Snapshot } from "./types";

const apiMock = vi.hoisted(() => vi.fn());
vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  api: apiMock,
}));

const context: SemanticsContext = {
  dataset: { id: "orders", name: "Order margin", updated: "2026-12-01" },
  main: true,
  columns: [
    { name: "order_id", type: "INTEGER" },
    { name: "customer_id", type: "VARCHAR" },
    { name: "amount", type: "DECIMAL(12,2)" },
    { name: "order_date", type: "DATE" },
  ],
  waiting: {},
  problems: [],
  questions: [],
  suggestions: {
    measures: [
      {
        key: "measure SUM(amount)",
        name: "revenue",
        formula: "SUM(amount)",
        node: "by_segment",
        node_name: [{ label: "Margin by segment" }],
      },
    ],
    relationships: [
      {
        key: "relationship visits(customer_id=customer_id)",
        dataset: "visits",
        dataset_name: "Visits",
        columns: { customer_id: "customer_id" },
        node: "with_visits",
        node_name: [{ label: "With visits" }],
      },
    ],
    grain: {
      key: "grain order_id",
      columns: ["order_id"],
      test: "order_id_unique",
      passed: true,
    },
  },
  computed: [],
  joined: {},
  tested: { columns: ["order_id"], test: "order_id_unique", passed: true },
};

let answer: SemanticsContext;
let check: () => Promise<unknown>;
let bundle: Bundle;
beforeEach(() => {
  answer = context;
  check = () => Promise.resolve({ columns: ["amount"], type: null, new: [] });
  bundle = {
    flow: { id: "f", name: "F", nodes: [], edges: [] },
    templates: {},
    components: {},
    documentation: {},
  };
  apiMock.mockImplementation((path: string) =>
    path === "/published-datasets"
      ? Promise.resolve([
          { id: "orders", name: "Order margin" },
          { id: "visits", name: "Visits" },
        ])
      : path.startsWith("/published-datasets/")
        ? Promise.resolve({
            id: "visits",
            name: "Visits",
            grain: [],
            columns: [{ name: "customer_id", type: "VARCHAR" }],
          })
        : path.includes("/semantics?")
          ? Promise.resolve(answer)
          : check(),
  );
});
afterEach(() => {
  cleanup();
  apiMock.mockReset();
});

const openModal = vi.fn();
function show({ canEdit = true } = {}) {
  const tab = () => (
    <MemoryRouter>
      <ShellContext value={{ openModal } as unknown as Shell}>
        <ResultsSemantics
          snapshot={
            {
              worktree: { id: "main" },
              revision: "r1",
              diagnostics: [],
              bundle,
            } as unknown as Snapshot
          }
          environment="prod"
          published={{
            id: "orders",
            name: "Order margin",
            node: "orders",
            port: "result",
            access: "members",
          }}
          canEdit={canEdit}
          refresh=""
          onSave={(change) => {
            const next = structuredClone(bundle);
            change(next);
            bundle = next;
            view.rerender(tab());
            return Promise.resolve();
          }}
        />
      </ShellContext>
    </MemoryRouter>
  );
  const view = render(tab());
}
const saved = () =>
  (bundle.semantics as Record<string, Record<string, unknown>>)?.[
    "orders:result"
  ];

it("saves an accepted suggestion as a definition and never offers a dismissed one again", async () => {
  show();
  fireEvent.click(
    await screen.findByRole("button", { name: "Accept: revenue" }),
  );
  await waitFor(() =>
    expect(saved()).toEqual({
      measures: [{ name: "revenue", formula: "SUM(amount)" }],
    }),
  );
  expect(screen.queryByRole("button", { name: "Accept: revenue" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Dismiss: order_id" }));
  await waitFor(() => expect(saved().dismissed).toEqual(["grain order_id"]));
  expect(screen.queryByRole("button", { name: "Accept: order_id" })).toBeNull();
});

it("refuses a suggested relationship that would repeat rows, and says why", async () => {
  check = () =>
    Promise.reject(
      new ApiError("Visits repeats rows", 422, {
        code: "relationship_repeats_rows",
        dataset: "Visits",
        columns: ["customer_id"],
        count: 3,
      }),
    );
  show();
  fireEvent.click(
    await screen.findByRole("button", { name: "Accept: visits" }),
  );
  expect((await screen.findByRole("alert")).textContent).toContain(
    "Visits has several rows for 3 values of customer_id",
  );
  expect(saved()).toBeUndefined();
});

it("accepts a relationship that the copies cannot check yet", async () => {
  check = () =>
    Promise.reject(
      new ApiError("Waiting", 409, { code: "published_dataset_waiting" }),
    );
  show();
  fireEvent.click(
    await screen.findByRole("button", { name: "Accept: visits" }),
  );
  await waitFor(() =>
    expect(saved()).toEqual({
      relationships: [
        {
          name: "visits",
          dataset: "visits",
          columns: { customer_id: "customer_id" },
        },
      ],
    }),
  );
});

it("checks a formula before it adds the measure", async () => {
  check = () =>
    Promise.reject(
      new ApiError("No column", 422, {
        code: "formula_unknown_column",
        column: "amout",
      }),
    );
  show();
  await screen.findByRole("button", { name: "Accept: revenue" });
  fireEvent.click(screen.getByRole("button", { name: "Add measure" }));
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.change(dialog.getByRole("textbox", { name: /^Name/ }), {
    target: { value: "average basket" },
  });
  const formula = dialog.getByRole("textbox", { name: "Formula" });
  fireEvent.change(formula, { target: { value: "AVG(amout)" } });
  await dialog.findByText("This dataset has no column amout.");
  fireEvent.click(dialog.getByRole("button", { name: "Add" }));
  await dialog.findByRole("alert");
  expect(saved()).toBeUndefined();
  check = () => Promise.resolve({ columns: ["amount"], type: null, new: [] });
  fireEvent.change(formula, { target: { value: "AVG(amount)" } });
  await dialog.findByText("Reads amount");
  fireEvent.click(dialog.getByRole("button", { name: "Add" }));
  await waitFor(() =>
    expect(saved()).toEqual({
      measures: [{ name: "average_basket", formula: "AVG(amount)" }],
    }),
  );
});

it("tells what no longer matches the columns, and shows a reader no action", async () => {
  bundle.semantics = {
    "orders:result": {
      measures: [{ name: "margin", formula: "SUM(margin)" }],
      grain: ["order_id"],
      synonyms: ["sales"],
    },
  };
  answer = {
    ...context,
    main: false,
    waiting: { margin: ["margin"] },
    problems: [
      {
        kind: "measure",
        name: "margin",
        column: "margin",
        reason: "missing",
        text: "uses the column margin",
      },
    ],
  };
  show({ canEdit: false });
  await screen.findByText("The output no longer has the column margin.");
  expect(
    screen.getByText(/Readers get it once the catalog shows/),
  ).toBeTruthy();
  expect(screen.getByText(/once it is merged/)).toBeTruthy();
  expect(screen.getByText("unique, tested")).toBeTruthy();
  for (const name of [/^Add/, /^Edit/, /^Remove/, /^Accept/, /^Dismiss/])
    expect(screen.queryByRole("button", { name })).toBeNull();
});

it("reminds a merge review of what published datasets need", () => {
  render(
    <MemoryRouter>
      <PublishedReminders
        datasets={[
          {
            id: "orders",
            name: "Order margin",
            removed: false,
            outdated: true,
            broken: [
              { kind: "measure", name: "margin_rate", column: "margin" },
            ],
            new_columns: ["channel"],
          },
        ]}
      />
    </MemoryRouter>,
  );
  const lines = screen.getAllByRole("listitem").map((item) => item.textContent);
  expect(lines).toEqual([
    "The measure margin_rate reads margin, which this merge removes.",
    "Its calculation changes, but not its description or its measures: check that they are still right.",
    "New columns stay out of the catalog until someone shows them: channel.",
  ]);
});
