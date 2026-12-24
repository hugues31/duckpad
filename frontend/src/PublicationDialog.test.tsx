// @vitest-environment happy-dom
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import PublicationDialog from "./PublicationDialog";
import type { PublicationProposal } from "./publishedDatasets";

const apiMock = vi.hoisted(() => vi.fn());
vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  api: apiMock,
}));

const proposal: PublicationProposal = {
  dataset: null,
  can_publish: true,
  can_open: false,
  environment: {
    id: "prod",
    label: "prod",
    color: "red",
    confirm_before_run: true,
    feeds_catalog: true,
  },
  refused: null,
  description: "Paid orders.",
  columns: [
    {
      name: "order_id",
      type: "INTEGER",
      description: "Identifier.",
      described_by: "Sales warehouse",
    },
    { name: "email", type: "VARCHAR", description: "", described_by: null },
  ],
  last_run: {
    id: "run_1",
    status: "success",
    finished: new Date().toISOString(),
    count: 3200,
  },
  key: { columns: ["order_id"], test: "order_id_unique", passed: true },
};
const saved = { id: "order_margin", name: "Order margin", data: { count: 3 } };

let answer: PublicationProposal;
beforeEach(() => {
  answer = proposal;
  apiMock.mockImplementation((path: string) =>
    Promise.resolve(path.includes("/publication?") ? answer : saved),
  );
});
afterEach(() => {
  cleanup();
  apiMock.mockReset();
});

function open(onReview?: () => void) {
  const onClose = vi.fn();
  render(
    <MemoryRouter>
      <PublicationDialog
        output={{
          worktree: "main",
          project: "sales",
          node: "orders",
          port: "result",
        }}
        label="Order margin"
        onReview={onReview}
        onClose={onClose}
      />
    </MemoryRouter>,
  );
  return onClose;
}
const sent = (method: string) =>
  apiMock.mock.calls
    .filter(([, options]) => options?.method === method)
    .map(([path, options]) => [path, options.body && JSON.parse(options.body)]);

it("publishes the shown columns under the identifier derived from the name", async () => {
  const onClose = open();
  await screen.findByText("order_margin");
  // Every column is shown by default.
  const email = screen.getByRole<HTMLInputElement>("checkbox", {
    name: /email/,
  });
  expect(email.checked).toBe(true);
  expect(screen.getByText(/1 of 2 columns are described/)).toBeTruthy();
  fireEvent.click(email);
  expect(screen.getByText(/1 of 1 columns are described/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Publish" }));
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(sent("POST")).toEqual([
    [
      "/projects/sales/published-datasets",
      {
        id: "order_margin",
        name: "Order margin",
        node: "orders",
        port: "result",
        access: "members",
        description: "Paid orders.",
        shown: ["order_id"],
        hidden: ["email"],
      },
    ],
  ]);
});

it("lets only administrators open a dataset to everyone, and needs a column", async () => {
  open();
  const everyone = await screen.findByRole<HTMLOptionElement>("option", {
    name: "Everyone on this instance",
  });
  expect(everyone.disabled).toBe(true);
  for (const box of screen.getAllByRole("checkbox")) fireEvent.click(box);
  expect(
    screen.getByRole<HTMLButtonElement>("button", { name: "Publish" }).disabled,
  ).toBe(true);
});

it("explains an output that is not on main and offers no form", async () => {
  answer = { ...proposal, refused: { code: "published_output_unmerged" } };
  open();
  expect(await screen.findByText(/Merge its branch into main/)).toBeTruthy();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("button", { name: "Publish" })).toBeNull();
});

it("names the node that collects the partitions of an output", async () => {
  answer = {
    ...proposal,
    refused: {
      code: "published_output_partitioned",
      collectors: [{ node: "all", name: [{ label: "All stores" }] }],
    },
  };
  open();
  expect(await screen.findByText("All stores")).toBeTruthy();
});

it("changes a published output, keeping a new column excluded until it is ticked", async () => {
  answer = {
    ...proposal,
    dataset: {
      id: "order_margin",
      name: "Order margin",
      access: "members",
      shown: ["order_id"],
      hidden: [],
      revision: "r1",
    },
  };
  const onClose = open();
  const email = await screen.findByRole<HTMLInputElement>("checkbox", {
    name: /email/,
  });
  expect(email.checked).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(sent("PATCH")).toEqual([
    [
      "/published-datasets/order_margin",
      {
        revision: "r1",
        name: "Order margin",
        access: "members",
        shown: ["order_id"],
        hidden: ["email"],
      },
    ],
  ]);
});

it("leaves the columns out of a change of access, which then never waits for a run", async () => {
  answer = {
    ...proposal,
    dataset: {
      id: "order_margin",
      name: "Order margin",
      access: "everyone",
      shown: ["order_id"],
      hidden: ["email"],
      revision: "r1",
    },
  };
  const onClose = open();
  fireEvent.change(await screen.findByRole("combobox", { name: /Access/ }), {
    target: { value: "members" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(sent("PATCH")).toEqual([
    [
      "/published-datasets/order_margin",
      { revision: "r1", name: "Order margin", access: "members" },
    ],
  ]);
});

it("unpublishes only after a confirmation", async () => {
  answer = {
    ...proposal,
    dataset: {
      id: "order_margin",
      name: "Order margin",
      access: "members",
      shown: ["order_id", "email"],
      hidden: [],
      revision: "r1",
    },
    // Its access and its end of publication stay available without the output.
    refused: { code: "published_output_unmerged" },
  };
  const onClose = open();
  fireEvent.click(await screen.findByRole("button", { name: "Unpublish" }));
  expect(sent("DELETE")).toEqual([]);
  screen.getByRole("dialog", { name: "Unpublish Order margin?" });
  fireEvent.click(screen.getByRole("button", { name: "Unpublish" }));
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(sent("DELETE")).toEqual([
    ["/published-datasets/order_margin", undefined],
  ]);
});

it("offers to review the suggested measures once the dataset is published", async () => {
  answer = {
    ...proposal,
    semantics: {
      measures: 0,
      suggested: 3,
      nodes: [{ node: "by_segment", name: [{ label: "Margin by segment" }] }],
    },
  };
  const onReview = vi.fn();
  open(onReview);
  const row = (await screen.findByText(/No measure yet/)).closest("li")!;
  expect(row.textContent).toContain("3 suggested from Margin by segment");
  const review = screen.getByRole("button", {
    name: "Review after publishing",
  });
  fireEvent.click(review);
  expect(review.getAttribute("aria-pressed")).toBe("true");
  expect(onReview).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Publish" }));
  await waitFor(() => expect(onReview).toHaveBeenCalledOnce());
});
