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
import type { Scenario } from "./scenarioTypes";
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
  ],
  schedules: [],
  webhook: false,
  notifications: [],
  revision: "r1",
  last_run: null,
  active_run: null,
} satisfies Scenario;

/** Answer API calls and keep the bodies of scenario launches. */
function serve() {
  const launched: Record<string, unknown>[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      if (init?.method === "POST" && url.includes("/scenarios/nightly/runs")) {
        launched.push(JSON.parse(String(init.body)));
        return Promise.resolve(json({ id: "sr1" }));
      }
      if (url.includes("/scenarios/nightly/runs"))
        return Promise.resolve(json([]));
      return Promise.resolve(json({}));
    }),
  );
  return launched;
}

it("leaves cleared launch values to the project", async () => {
  const launched = serve();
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
