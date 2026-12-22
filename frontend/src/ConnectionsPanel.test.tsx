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
import ConnectionsPanel from "./ConnectionsPanel";
import type { Workspace } from "./types";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const workspace = {
  user: {},
  projects: [],
  worktrees: [],
  catalog: {
    environments: ["dev", "prod"],
    environment_details: [
      { id: "dev", label: "Dev", color: "#16a34a", confirm_before_run: false },
      { id: "prod", label: "Prod", color: "#dc2626", confirm_before_run: true },
    ],
    connectors: [
      {
        id: "native",
        name: "Native",
        family: "database",
        parameters: [{ name: "path", type: "text" }],
        capabilities: ["read", "write"],
      },
    ],
    connections: [
      {
        id: "warehouse",
        name: "Warehouse",
        connector: "native",
        environments: { dev: { path: "dev.db" }, prod: { path: "prod.db" } },
      },
    ],
  },
} as unknown as Workspace;

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });

it("ignores the answer of a test whose environment or values changed since", async () => {
  const answers: ((response: Response) => void)[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(() => new Promise<Response>((resolve) => answers.push(resolve))),
  );
  render(
    <ConnectionsPanel
      workspace={workspace}
      refresh={async () => {}}
      onEditor={() => {}}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: /Warehouse/ }));
  fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
  expect(screen.getByRole("button", { name: "Testing…" })).toHaveProperty(
    "disabled",
    true,
  );
  // A dev failure answered after switching to prod stays out of the prod form.
  fireEvent.click(screen.getByRole("button", { name: "Prod" }));
  await act(async () =>
    answers[0](json({ error: "password authentication failed" }, 422)),
  );
  expect(screen.queryByRole("alert")).toBeNull();
  // A success answered after an edit does not vouch for the edited values.
  fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
  fireEvent.change(screen.getByLabelText("path"), {
    target: { value: "other.db" },
  });
  await act(async () => answers[1](json({ schemas: ["main"], tables: [] })));
  expect(screen.queryByRole("status")).toBeNull();
  expect(
    screen.getByRole("button", { name: "Test connection" }),
  ).toHaveProperty("disabled", false);
  // The test of the values on screen reports its environment.
  fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
  await act(async () => answers[2](json({ schemas: ["main"], tables: [] })));
  expect(screen.getByRole("status").textContent).toBe(
    "Connected in Prod. Schemas: 1, tables: 0.",
  );
});

it("reads a secret from a server variable or secret file instead of a stored value", async () => {
  const saved: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((_url: string, init?: RequestInit) => {
      if (init?.method === "PUT") saved.push(JSON.parse(String(init.body)));
      return Promise.resolve(json({}));
    }),
  );
  const secured = structuredClone(workspace);
  secured.catalog.connectors.push({
    id: "pg",
    name: "PostgreSQL",
    family: "database",
    parameters: [{ name: "password", type: "text", secret: true }],
    capabilities: ["read"],
  } as (typeof secured.catalog.connectors)[number]);
  secured.catalog.connections.push({
    id: "orders",
    name: "Orders",
    connector: "pg",
    environments: {
      dev: { password: { from: "env", name: "DUCKPAD_SECRET_ORDERS" } },
      prod: { password: "••••" },
    },
  });
  render(
    <ConnectionsPanel
      workspace={secured}
      refresh={async () => {}}
      onEditor={() => {}}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: /Orders/ }));
  const source = () =>
    screen.getByLabelText("password source") as HTMLSelectElement;
  const input = () => screen.getByLabelText("password") as HTMLInputElement;
  expect(source().value).toBe("env");
  expect(input().value).toBe("DUCKPAD_SECRET_ORDERS");
  expect(input().type).toBe("text");
  screen.getByText(/reads this variable at each run/);

  fireEvent.click(screen.getByRole("button", { name: "Prod" }));
  expect(source().value).toBe("value");
  expect(input().type).toBe("password");
  fireEvent.change(source(), { target: { value: "file" } });
  expect(input().value).toBe("");
  fireEvent.change(input(), { target: { value: "orders_password" } });
  screen.getByText(/reads this file in its secrets directory/);
  // Going back to a stored value keeps the saved secret.
  fireEvent.change(source(), { target: { value: "value" } });
  expect(input().value).toBe("••••");
  fireEvent.change(source(), { target: { value: "file" } });
  fireEvent.change(input(), { target: { value: "orders_password" } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  });
  expect(saved).toEqual([
    {
      id: "orders",
      name: "Orders",
      connector: "pg",
      environments: {
        dev: { password: { from: "env", name: "DUCKPAD_SECRET_ORDERS" } },
        prod: { password: { from: "file", name: "orders_password" } },
      },
    },
  ]);
});

it("offers a choice parameter's values and shows no value a save would not store", async () => {
  const saved: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((_url: string, init?: RequestInit) => {
      if (init?.method === "PUT") saved.push(JSON.parse(String(init.body)));
      return Promise.resolve(json({}));
    }),
  );
  const typed = structuredClone(workspace);
  typed.catalog.connectors.push({
    id: "store",
    name: "Store",
    family: "storage",
    parameters: [
      {
        name: "url_style",
        type: "choice",
        choices: ["vhost", "path"],
        default: "vhost",
      },
      { name: "tier", type: "choice", choices: ["hot", "cold"] },
      { name: "verify", type: "boolean" },
    ],
    capabilities: ["read"],
  } as (typeof typed.catalog.connectors)[number]);
  typed.catalog.connections.push({
    id: "lake",
    name: "Lake",
    connector: "store",
    environments: { dev: { tier: "warm" }, prod: {} },
  });
  render(
    <ConnectionsPanel
      workspace={typed}
      refresh={async () => {}}
      onEditor={() => {}}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: /Lake/ }));
  const select = (name: string) =>
    screen.getByRole<HTMLSelectElement>("combobox", { name });
  const options = (name: string) =>
    Array.from(select(name).options, (option) => option.text);
  // The default, which a save stores.
  expect(select("url_style").value).toBe("vhost");
  expect(options("url_style")).toEqual(["vhost", "path"]);
  // A stored value the connector no longer offers.
  expect(select("tier").value).toBe("warm");
  expect(options("tier")).toEqual(["warm · Unavailable", "hot", "cold"]);
  // Nothing stored and no default: nothing to show.
  expect(select("verify").value).toBe("");
  expect(options("verify")).toEqual(["Choose…", "true", "false"]);
  fireEvent.change(select("tier"), { target: { value: "cold" } });
  fireEvent.change(select("verify"), { target: { value: "false" } });
  fireEvent.click(screen.getByRole("button", { name: "Prod" }));
  expect(select("tier").value).toBe("");
  fireEvent.change(select("tier"), { target: { value: "hot" } });
  fireEvent.change(select("verify"), { target: { value: "true" } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  });
  expect(saved).toEqual([
    {
      id: "lake",
      name: "Lake",
      connector: "store",
      environments: {
        dev: { url_style: "vhost", tier: "cold", verify: false },
        prod: { url_style: "vhost", tier: "hot", verify: true },
      },
    },
  ]);
});

it("configures shared description editors and warns before deleting shared descriptions", async () => {
  const requests: { url: string; method: string; body?: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      requests.push({
        url,
        method: init?.method || "GET",
        body: init?.body ? JSON.parse(String(init.body)) : undefined,
      });
      return Promise.resolve(json({}));
    }),
  );
  const withShared = structuredClone(workspace);
  withShared.catalog.shared_description_counts = { warehouse: 4 };
  render(
    <ConnectionsPanel
      workspace={withShared}
      refresh={async () => {}}
      onEditor={() => {}}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: /Warehouse/ }));
  const policySelect = screen.getByRole<HTMLSelectElement>("combobox", {
    name: "Who can edit shared descriptions",
  });
  expect(policySelect.value).toBe("editors");
  fireEvent.change(policySelect, { target: { value: "admins" } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  });
  expect(requests[0].method).toBe("PUT");
  expect(
    (requests[0].body as { description_editors?: string }).description_editors,
  ).toBe("admins");

  // Re-open to test connection deletion confirmation.
  fireEvent.click(screen.getByRole("button", { name: /Warehouse/ }));
  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  expect(
    screen.getByText(
      /Deleting this connection also removes 4 shared descriptions kept with it and their history/,
    ),
  ).toBeTruthy();
  const confirmDialog = screen.getByRole("dialog", {
    name: "Delete connection",
  });
  await act(async () => {
    fireEvent.click(
      within(confirmDialog).getByRole("button", { name: "Delete" }),
    );
  });
  expect(
    requests.some(
      (req) =>
        req.method === "DELETE" &&
        req.url.endsWith("/catalog/connection/warehouse"),
    ),
  ).toBe(true);
});
