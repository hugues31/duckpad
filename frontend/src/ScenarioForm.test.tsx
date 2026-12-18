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
import type { Job } from "./jobTypes";
import { ScenarioForm } from "./ScenarioForm";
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
const jobs = [
  { slug: "load", name: "Load", environment: "dev" },
  { slug: "report", name: "Report", environment: "dev" },
] as unknown as Job[];
const scenario = {
  slug: "nightly",
  project: "p1",
  name: "Nightly",
  description: "",
  enabled: true,
  steps: [{ job: "load", run_if: "success", name: "Load", environment: "dev" }],
  parameters: [{ name: "region", type: "text" }],
  schedules: [
    { cron: "0 1 * * *", timezone: "UTC" },
    { cron: "30 5 * * 1", timezone: "UTC" },
  ],
  webhook: false,
  notifications: [],
  revision: "r1",
  last_run: null,
  active_run: null,
} satisfies Scenario;

/** Answer API calls; the variables of the Job come from `variables`. */
function serve(variables: () => Promise<Response>) {
  const saved: Record<string, unknown>[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      if (init?.method === "PATCH") {
        const body = JSON.parse(String(init.body));
        saved.push(body);
        return Promise.resolve(json({ ...scenario, ...body }));
      }
      if (url.includes("/variables")) return variables();
      if (url.includes("/schedule-preview"))
        return Promise.resolve(json({ next: [] }));
      return Promise.resolve(json({}));
    }),
  );
  return saved;
}

const loaded = () =>
  Promise.resolve(json({ region: { type: "text", description: "" } }));

const renderForm = () =>
  render(
    <ScenarioForm
      project={project}
      scenario={scenario}
      jobs={jobs}
      destinations={[]}
      onClose={() => {}}
      onSaved={async () => {}}
    />,
  );

const save = () =>
  act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  });

it("keeps the remaining schedule when an earlier one is removed", async () => {
  const saved = serve(loaded);
  renderForm();
  await screen.findByRole("checkbox", { name: /region/ });
  const first = screen.getByRole("group", { name: "Schedule 1" });
  fireEvent.click(
    within(first).getByRole("button", { name: "Remove schedule" }),
  );
  const remaining = screen.getByRole("group", { name: "Schedule 1" });
  expect(
    within(remaining).getByRole<HTMLInputElement>("textbox", {
      name: "Cron expression 1",
    }).value,
  ).toBe("30 5 * * 1");
  const minute = within(remaining).getByRole("radiogroup", { name: "Minute" });
  fireEvent.click(within(minute).getByRole("radio", { name: "Every" }));
  await save();
  expect(saved).toHaveLength(1);
  expect(saved[0].schedules).toEqual([{ cron: "* 5 * * 1", timezone: "UTC" }]);
});

it.each([
  ["loading", () => new Promise<Response>(() => {})],
  ["unavailable", () => Promise.resolve(json({ error: "Boom" }, 500))],
])(
  "keeps the launch values while the Job variables are %s",
  async (_, variables) => {
    const saved = serve(variables);
    renderForm();
    await act(async () => {});
    fireEvent.click(screen.getByRole("checkbox", { name: /^Enabled/ }));
    await save();
    expect(saved).toHaveLength(1);
    expect(saved[0]).toMatchObject({ enabled: false, parameters: ["region"] });
  },
);

it("waits for the variables of newly chosen Jobs before saving launch values", async () => {
  serve(() => new Promise<Response>(() => {}));
  renderForm();
  await act(async () => {});
  const submit = screen.getByRole<HTMLButtonElement>("button", {
    name: "Save changes",
  });
  expect(submit.disabled).toBe(false);
  fireEvent.change(screen.getByRole("combobox", { name: "Job of step 1" }), {
    target: { value: "report" },
  });
  // The saved value could belong to the replaced Job, and nothing shows it yet.
  expect(submit.disabled).toBe(true);
});
