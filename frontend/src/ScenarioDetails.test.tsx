// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { ScenarioDetails } from "./ScenarioDetails";
import type { Scenario, ScenarioRun } from "./scenarioTypes";
import type { Project } from "./types";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });

const project = { id: "p1", name: "Sales", role: "admin" } as Project;
const scenario = {
  slug: "nightly",
  project: "p1",
  name: "Nightly",
  description: "",
  enabled: true,
  steps: [{ job: "load", run_if: "success", name: "Load", environment: "dev" }],
  parameters: [
    { name: "region", type: "text" },
    { name: "codes", type: "list<text>" },
    { name: "account", type: "number" },
  ],
  schedules: [],
  webhook: false,
  notifications: [],
  revision: "r1",
  last_run: null,
  active_run: null,
} satisfies Scenario;

/** Answer API calls with the scenario's `runs` and keep the bodies of its launches. */
function serve(runs: ScenarioRun[] = []) {
  const launched: Record<string, unknown>[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      if (init?.method === "POST" && url.includes("/scenarios/nightly/runs")) {
        launched.push(JSON.parse(String(init.body)));
        return Promise.resolve(json({ id: "sr1" }));
      }
      if (url.includes("/scenarios/nightly/runs"))
        return Promise.resolve(json(runs));
      return Promise.resolve(json({}));
    }),
  );
  return launched;
}

const renderDetails = () =>
  render(
    <MemoryRouter>
      <ScenarioDetails
        scenario={scenario}
        project={project}
        destinations={[]}
        onChanged={async () => {}}
        onEdit={() => {}}
        onDelete={() => {}}
      />
    </MemoryRouter>,
  );

it("leaves cleared launch values to the project", async () => {
  const launched = serve();
  renderDetails();
  fireEvent.click(screen.getByRole("button", { name: "Run scenario" }));
  const dialog = screen.getByRole("dialog");
  const region = within(dialog).getByRole<HTMLInputElement>("textbox", {
    name: "region",
  });
  fireEvent.change(region, { target: { value: "eu" } });
  fireEvent.change(region, { target: { value: "" } });
  expect(region.placeholder).toBe("Project value");
  const codes = within(dialog).getByRole<HTMLInputElement>("textbox", {
    name: "codes",
  });
  fireEvent.change(codes, { target: { value: "a," } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Remove a" }));
  expect(codes.placeholder).toBe("Project value");
  await act(async () => {
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Run scenario" }),
    );
  });
  expect(launched).toEqual([{ parameters: {}, confirmed: false }]);
});

it("refuses launch integers that JavaScript numbers round", async () => {
  const launched = serve();
  renderDetails();
  fireEvent.click(screen.getByRole("button", { name: "Run scenario" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByRole("textbox", { name: "account" }), {
    target: { value: "9007199254740993" },
  });
  await act(async () => {
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Run scenario" }),
    );
  });
  expect(launched).toEqual([]);
  expect(within(dialog).getByRole("alert").textContent).toBe(
    "account: integers beyond ±9007199254740991 lose digits in the browser. Write the exact value in variables.json from the Code tab",
  );
});

it("shows how many times a refused delivery was attempted", async () => {
  const last = "2026-12-01T10:05:00+00:00";
  serve([
    {
      id: "scn_1",
      scenario: "nightly",
      status: "rejected",
      started: "2026-12-01T10:00:00+00:00",
      finished: "2026-12-01T10:00:00+00:00",
      trigger: { source: "webhook", delivery: "d1" },
      requester: null,
      parameters: {},
      steps: [],
      notifications: [],
      error: "The Job Load is already running",
      attempts: 3,
      last_attempt: last,
    },
  ]);
  renderDetails();
  const row = await screen.findByRole("button", { name: /Rejected/ });
  expect(row.textContent).toContain("3 attempts");
  fireEvent.click(row);
  expect(
    screen.getByText(`Last attempt: ${new Date(last).toLocaleString()}`),
  ).toBeTruthy();
});

it("shows the trigger that an API caller declared", async () => {
  serve([
    {
      id: "scn_2",
      scenario: "nightly",
      status: "success",
      started: "2026-12-01T10:00:00+00:00",
      finished: "2026-12-01T10:01:00+00:00",
      trigger: { source: "api", client: "airflow", reference: "sales/1" },
      requester: {
        id: "user_1",
        username: "scheduler",
        token_name: "Airflow",
        service: true,
      },
      parameters: {},
      steps: [],
      notifications: [],
    },
  ]);
  renderDetails();
  const row = await screen.findByRole("button", { name: /API/ });
  fireEvent.click(row);
  expect(screen.getByText("airflow")).toBeTruthy();
  expect(screen.getByText("sales/1")).toBeTruthy();
});
