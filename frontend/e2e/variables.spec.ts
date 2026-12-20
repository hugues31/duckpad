import { expect, test, type Page } from "@playwright/test";
import {
  chooseOption,
  createFilterProject,
  signIn,
  withoutExampleVariables,
} from "./helpers";
import type { Snapshot } from "../src/types";
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

const ORDER_STATUS = {
  type: "choice(paid|refunded|pending)",
  description: "Order status counted as revenue.",
  default: "paid",
};

test("calculate a control value, retain it for a targeted launch and show its provenance", async ({
  page,
}) => {
  test.setTimeout(60000);
  const { id, url } = await example(page, (bundle) => {
    bundle.templates.control = "-- @output result\nSELECT 'paid' AS status;";
    bundle.flow.nodes.push({
      id: "control",
      template: "control",
      label: "Run control",
      params: {},
      position: { x: 50, y: 450 },
    });
    bundle.variables = {
      order_status: {
        type: "choice(paid|refunded)",
        description: "Processing mode supplied by the control output.",
        from: { node: "control", column: "status" },
      },
    };
    bundle.flow.nodes.find((node) => node.id === "validated")!.params.status = {
      $var: "order_status",
    };
  });
  const declarations = (await snapshot(page, url)).bundle!.variables;
  await page.goto(`/worktrees/${id}/variables?environment=dev`);
  await page.getByRole("button", { name: "order_status", exact: true }).click();
  const editor = page.getByRole("complementary", { name: "order_status" });
  await expect(editor.getByLabel("Value source", { exact: true })).toHaveValue(
    "computed",
  );
  await expect(editor.getByLabel("Default value", { exact: true })).toHaveCount(
    0,
  );
  await expect(editor.getByLabel("Source node")).toHaveValue("control");
  // Ports come from the node, and switching modes back and forth loses nothing.
  await expect(editor.getByLabel("Output port")).toContainText("result");
  const mode = editor.getByLabel("Value source", { exact: true });
  await mode.selectOption("ordinary");
  await expect(
    editor.getByLabel("Default value", { exact: true }),
  ).toBeVisible();
  await mode.selectOption("computed");
  await expect(editor.getByLabel("Source node")).toHaveValue("control");
  await expect(
    editor.getByRole("button", { name: "Save changes", exact: true }),
  ).toBeDisabled();
  const pending = await (
    await page.request.get(`${url}/variables/scope?environment=dev`)
  ).json();
  expect(pending.order_status.state).toBe("pending");
  await run(page, url, "dev");
  const row = page
    .locator(".variables-table")
    .getByRole("row")
    .filter({ hasText: "order_status" });
  await expect(row).toContainText("paid");
  await expect(row).toContainText("Retained value");
  // The page polls run states: capture it once it shows the finished run.
  await expect(
    page.getByRole("button", { name: "Run", exact: true }),
  ).toBeVisible();
  await page.screenshot({
    path: resolve("../docs/images/computed-variables.png"),
    animations: "disabled",
    style: ".resource-monitor { visibility: hidden !important; }",
  });
  const retained = await (
    await page.request.get(
      `${url}/variables/scope?environment=dev&node=validated`,
    )
  ).json();
  expect(retained.order_status.resolution).toBe("retained");
  const launch = await page.request.post(`${url}/runs`, {
    data: { environment: "dev", node: "validated" },
  });
  expect(launch.ok()).toBeTruthy();
  const started = await launch.json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${started.id}`)).json())
          .status,
    )
    .toBe("success");
  const finished = await (
    await page.request.get(`/api/runs/${started.id}`)
  ).json();
  expect(finished.nodes.control).toBeUndefined();
  expect(finished.variables.order_status.producer_run).toBe(
    retained.order_status.producer_run,
  );
  expect((await snapshot(page, url)).bundle!.variables).toEqual(declarations);
  await page.goto(`/worktrees/${id}/history?environment=dev`);
  await page.locator(".history-row").first().click();
  await expect(page.locator(".variable-values")).toContainText(
    "Retained value",
  );
  await expect(page.locator(".variable-values")).toContainText(
    "control.result.status",
  );
  await page.getByRole("link", { name: "Open source cell" }).click();
  await expect(
    page.getByRole("complementary", { name: "Lineage", exact: true }),
  ).toContainText("paid");

  // A protected launch confirms producers, even when that environment retains a value.
  await run(page, url, "prod");
  await page.goto(`/worktrees/${id}/flow?environment=prod&node=validated`);
  await page.getByRole("button", { name: "Run", exact: true }).click();
  const confirmation = page.getByRole("dialog", { name: "Confirm execution" });
  await expect(confirmation.locator(".variable-values")).toContainText(
    "Calculated at launch",
  );
  await confirmation
    .getByRole("button", { name: "Cancel", exact: true })
    .click();
  await page
    .locator(".inspector")
    .getByRole("button", { name: "Run node", exact: true })
    .click();
  await expect(confirmation.locator(".variable-values")).toContainText(
    "Retained value",
  );
  await expect(confirmation.locator(".variable-values")).toContainText(
    "control.result.status",
  );
  await confirmation
    .getByRole("button", { name: "Cancel", exact: true })
    .click();
});

/** The Northstar example without variables, optionally changed through the API before it opens. */
async function example(
  page: Page,
  change?: (bundle: NonNullable<Snapshot["bundle"]>) => void,
) {
  await signIn(page);
  const response = await page.request.post("/api/example", {
    data: { name: "Northstar" },
  });
  expect(response.ok()).toBeTruthy();
  const worktree = await response.json();
  const url = `/api/worktrees/${worktree.id}`;
  await update(page, url, (bundle) => {
    withoutExampleVariables(bundle);
    change?.(bundle);
  });
  return { id: worktree.id as string, url };
}

async function snapshot(page: Page, url: string): Promise<Snapshot> {
  return (await page.request.get(url)).json();
}

async function update(
  page: Page,
  url: string,
  change: (bundle: NonNullable<Snapshot["bundle"]>) => void,
) {
  const current = await snapshot(page, url);
  change(current.bundle!);
  const response = await page.request.put(url, {
    data: { revision: current.revision, bundle: current.bundle },
  });
  expect(response.ok()).toBeTruthy();
  return (await response.json()) as Snapshot;
}

/** Bind Paid orders to order_status, declared with the given environment values. */
const bindOrderStatus =
  (environments: Record<string, string> = {}) =>
  (bundle: NonNullable<Snapshot["bundle"]>) => {
    bundle.variables = { order_status: { ...ORDER_STATUS, environments } };
    bundle.flow.nodes.find((n) => n.id === "validated")!.params.status = {
      $var: "order_status",
    };
  };

async function run(page: Page, url: string, environment: string) {
  const started = await page.request.post(`${url}/runs`, {
    data: { environment },
  });
  expect(started.ok()).toBeTruthy();
  const execution = await started.json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${execution.id}`)).json())
          .status,
      { timeout: 30000 },
    )
    .toBe("success");
}

/** The status of a node's first result in an environment. */
async function resultStatus(
  page: Page,
  url: string,
  environment: string,
  node: string,
) {
  const statuses = await (
    await page.request.get(`${url}/status?environment=${environment}`)
  ).json();
  return Object.values(statuses.nodes[node]?.outputs || {}).map(
    (output) => (output as { status: string }).status,
  )[0];
}

async function commits(page: Page, url: string) {
  return (await (await page.request.get(`${url}/git/history`)).json()).items
    .length as number;
}

function node(page: Page, label: string) {
  return page.locator(".react-flow__node").filter({
    has: page.getByText(label, { exact: true }),
  });
}

async function saved(page: Page) {
  await expect(
    page.getByText("All changes saved", { exact: true }),
  ).toBeVisible();
}

test("promote a constant to a variable, then reuse it on another node (workflows 1 and 2)", async ({
  page,
}) => {
  const { id, url } = await example(page, (bundle) => {
    bundle.variables = {
      oracle_schema: { type: "identifier", default: "DEMO" },
    };
    bundle.flow.nodes.push({
      id: "refunds",
      template: "validated_orders",
      label: "Refunded orders",
      params: { status: "refunded" },
      position: { x: 530, y: 420 },
    });
    bundle.flow.edges.push({
      id: "enriched_result_refunds_source",
      source: "enriched",
      target: "refunds",
      source_handle: "result",
      target_handle: "source",
    });
  });
  await run(page, url, "dev");
  const before = await commits(page, url);
  await page.goto(`/worktrees/${id}/flow`);
  await node(page, "Paid orders").click();
  const inspector = page.locator(".inspector");
  await expect(page.locator(".preview-header .badge")).toHaveText("Valid");
  await inspector
    .getByRole("button", { name: "Bind status to a variable", exact: true })
    .click();
  const picker = inspector.getByRole("group", {
    name: "Bind status to a variable",
  });
  // An identifier cannot be bound to a text parameter.
  await expect(
    picker.getByRole("button", { name: /oracle_schema/ }),
  ).toBeDisabled();
  await expect(picker).toContainText("identifier · incompatible");
  await picker
    .getByRole("button", { name: "Create a variable from “paid”…" })
    .click();
  const dialog = page.getByRole("dialog", { name: "New variable" });
  await expect(dialog.getByLabel("Name", { exact: true })).toHaveValue(
    "status",
  );
  await expect(dialog.getByLabel("Default value", { exact: true })).toHaveValue(
    "paid",
  );
  await dialog.getByLabel("Name", { exact: true }).fill("order_status");
  await dialog
    .getByLabel("Description", { exact: true })
    .fill("Order status counted as revenue.");
  await dialog
    .getByRole("button", { name: "Create and bind", exact: true })
    .click();
  await expect(dialog).toBeHidden();
  await saved(page);

  // One commit declares the variable and binds the parameter.
  let current = await snapshot(page, url);
  expect(current.bundle!.variables).toMatchObject({
    order_status: {
      type: "text",
      default: "paid",
      description: "Order status counted as revenue.",
    },
  });
  expect(
    current.bundle!.flow.nodes.find((n) => n.id === "validated")!.params.status,
  ).toEqual({ $var: "order_status" });
  expect(await commits(page, url)).toBe(before + 1);
  const bound = inspector.getByRole("group", {
    name: "status is bound to order_status",
  });
  await expect(bound).toContainText("= paid in dev");
  await expect(bound).toContainText("paid in every environment");
  // The value is unchanged, so the result stays valid.
  await expect(page.locator(".preview-header .badge")).toHaveText("Valid");
  expect(await resultStatus(page, url, "dev", "validated")).toBe("valid");

  await node(page, "Refunded orders").click();
  await inspector
    .getByRole("button", { name: "Bind status to a variable", exact: true })
    .click();
  await inspector.getByRole("button", { name: /^order_status/ }).click();
  await saved(page);
  await expect(
    inspector.getByRole("group", { name: "status is bound to order_status" }),
  ).toBeVisible();
  current = await snapshot(page, url);
  expect(
    current.bundle!.flow.nodes.find((n) => n.id === "refunds")!.params.status,
  ).toEqual({ $var: "order_status" });

  // The cross restores a fixed value, initialized with the current one.
  await inspector
    .getByRole("button", {
      name: "Use a fixed value instead of order_status",
      exact: true,
    })
    .click();
  await saved(page);
  await expect(inspector.getByRole("textbox", { name: "status" })).toHaveValue(
    "paid",
  );
  current = await snapshot(page, url);
  expect(
    current.bundle!.flow.nodes.find((n) => n.id === "refunds")!.params.status,
  ).toBe("paid");

  await page.getByRole("link", { name: "Variables", exact: true }).click();
  const row = page.getByRole("row").filter({ hasText: "order_status" });
  await expect(row).toContainText("1 node");
  await expect(
    page.getByRole("row").filter({ hasText: "oracle_schema" }),
  ).toContainText("Not used");
});

test("use a production value, confirm its run and explain it in History (workflows 3 and 6)", async ({
  page,
}) => {
  const { id, url } = await example(page, bindOrderStatus());
  await run(page, url, "dev");
  await run(page, url, "prod");
  await page.goto(`/worktrees/${id}/variables?environment=dev`);
  const table = page.locator(".variables-table");
  await expect(table.locator("th[aria-current]")).toHaveText("dev");
  await table.getByRole("button", { name: "order_status" }).click();
  const editor = page.getByRole("complementary", { name: "order_status" });
  const prod = editor.getByLabel("prod value", { exact: true });
  await expect(prod).toBeDisabled();
  await editor
    .getByRole("switch", { name: "Use the default value in prod" })
    .click();
  await expect(prod).toBeEnabled();
  await prod.selectOption("refunded");
  await expect(editor.getByRole("status")).toHaveText(
    "Saving marks Paid orders and 6 descendants as stale in prod. Nothing runs automatically.",
  );
  await editor
    .getByRole("button", { name: "Save changes", exact: true })
    .click();
  await saved(page);
  const row = table.getByRole("row").filter({ hasText: "order_status" });
  // dev uses the default value, shown toned down with a hidden label.
  await expect(row.getByRole("cell").nth(4)).toHaveText("paid · default");
  await expect(row.getByRole("cell").nth(5)).toHaveText("refunded");
  expect((await snapshot(page, url)).bundle!.variables).toMatchObject({
    order_status: { environments: { prod: "refunded" } },
  });

  // Only the production results that use the variable become stale.
  await expect
    .poll(() => resultStatus(page, url, "prod", "validated"))
    .toBe("stale");
  expect(await resultStatus(page, url, "prod", "enriched")).toBe("valid");
  expect(await resultStatus(page, url, "dev", "validated")).toBe("valid");

  await editor.getByRole("button", { name: /Paid orders/ }).click();
  await expect(page).toHaveURL(/\/flow\?environment=dev&node=validated/);
  await expect(
    page.locator(".inspector").getByRole("group", {
      name: "status is bound to order_status",
    }),
  ).toContainText("= paid in dev");
  await page.getByLabel("Environment", { exact: true }).selectOption("prod");
  await expect(page.locator(".preview-header .badge")).toHaveText("Stale");
  await expect(page.locator(".stale-reason")).toHaveText(
    "Variable order_status changed in prod: paid → refunded. Run to refresh.",
  );
  const inspector = page.locator(".inspector");
  await expect(
    inspector.getByRole("group", { name: "status is bound to order_status" }),
  ).toContainText("= refunded in prod");
  await inspector.getByRole("button", { name: "SQL", exact: true }).click();
  const variables = inspector.locator(".variable-values");
  await expect(variables).toContainText("order_status");
  await expect(variables).toContainText("refunded");
  await expect(variables).toContainText("prod value");

  await page.getByRole("button", { name: "Run", exact: true }).click();
  const confirmation = page.getByRole("dialog", { name: "Confirm execution" });
  await expect(confirmation).toContainText("Variables used by this run · prod");
  const listed = confirmation
    .getByRole("row")
    .filter({ hasText: "order_status" });
  await expect(listed).toContainText("refunded");
  await expect(listed).toContainText("prod value");
  await confirmation
    .getByRole("button", { name: "Confirm and run", exact: true })
    .click();
  await expect
    .poll(() => resultStatus(page, url, "prod", "validated"), {
      timeout: 30000,
    })
    .toBe("valid");

  await page.getByRole("link", { name: "History", exact: true }).click();
  await page
    .locator(".history-row")
    .filter({ hasText: "prod" })
    .first()
    .click();
  const details = page.getByRole("dialog", { name: "View execution" });
  const recorded = details.locator(".run-variables");
  await expect(recorded).toContainText("Variables");
  await expect(recorded).toContainText("order_status");
  await expect(recorded).toContainText("Paid orders · status");
  await expect(recorded).toContainText("refunded");
  await expect(recorded).toContainText("prod value");
});

test("try another value on a branch and compare it with main (workflow 5)", async ({
  page,
}) => {
  const { url } = await example(page, bindOrderStatus());
  const branch = await (
    await page.request.post(`${url}/branches`, {
      data: { name: "experiment/refunds" },
    })
  ).json();
  await page.goto(`/worktrees/${branch.id}/variables?variable=order_status`);
  const editor = page.getByRole("complementary", { name: "order_status" });
  await editor
    .getByLabel("Default value", { exact: true })
    .selectOption("refunded");
  await expect(editor.getByRole("status")).toContainText(
    "as stale in dev, prod",
  );
  await editor
    .getByRole("button", { name: "Save changes", exact: true })
    .click();
  await saved(page);
  await run(page, `/api/worktrees/${branch.id}`, "dev");
  // main is unchanged until a merge.
  expect((await snapshot(page, url)).bundle!.variables).toMatchObject({
    order_status: { default: "paid" },
  });

  await page.getByRole("link", { name: "History", exact: true }).click();
  await page
    .getByRole("button", { name: "Compare versions", exact: true })
    .click();
  const bar = page.getByRole("toolbar", { name: "Comparison actions" });
  await bar.getByRole("button", { name: "Before", exact: true }).click();
  await page
    .getByRole("dialog", { name: "Before" })
    .getByRole("button", { name: /^main/ })
    .click();
  await bar.getByRole("button", { name: "After", exact: true }).click();
  await page
    .getByRole("dialog", { name: "After" })
    .getByRole("button", { name: /^experiment\/refunds/ })
    .click();
  const change = page
    .locator(".comparison-changes .change-item")
    .filter({ hasText: "order_status" });
  await change.click();
  const details = page.locator(".comparison-details");
  await expect(details.locator(".comparison-lines")).toContainText("refunded");
  await expect(details.locator(".comparison-usages")).toHaveText(
    "Used by: Paid orders (status)",
  );
  // The step reading the variable may change, though its own file did not.
  await expect(
    page.locator(
      '.comparison-canvas .react-flow__node[data-id="validated"] .change-badge',
    ),
  ).toHaveText("May change");
});

test("rename, delete, diagnostics, the Code file and read-only access", async ({
  page,
  browser,
  baseURL,
}) => {
  const { id, url } = await example(page);
  // Code creates variables.json when a project has none.
  await page.goto(`/worktrees/${id}/code`);
  await page
    .getByRole("button", { name: "Create variables.json", exact: true })
    .click();
  await expect(page.locator(".code-file-heading")).toContainText(
    "variables.json",
  );
  await page
    .locator(".code-toolbar")
    .getByRole("button", { name: "Save changes", exact: true })
    .click();
  await expect
    .poll(async () => (await snapshot(page, url)).bundle!.variables)
    .toEqual({});

  await update(page, url, bindOrderStatus());
  await run(page, url, "dev");
  await page.goto(`/worktrees/${id}/variables`);
  await page.getByRole("button", { name: "New variable", exact: true }).click();
  const creation = page.getByRole("complementary", { name: "New variable" });
  await creation.getByLabel("Name", { exact: true }).fill("api_token");
  await expect(creation).toContainText("looks like a credential");
  await creation.getByLabel("Name", { exact: true }).fill("minimum_amount");
  await creation.getByLabel("Type", { exact: true }).selectOption("number");
  await creation.getByLabel("Default value", { exact: true }).fill("300");
  await creation.getByLabel("Default value", { exact: true }).blur();
  await creation.getByRole("button", { name: "Create", exact: true }).click();
  const minimum = page.getByRole("complementary", { name: "minimum_amount" });
  await expect(minimum).toBeVisible();
  expect((await snapshot(page, url)).bundle!.variables).toMatchObject({
    minimum_amount: { type: "number", default: 300 },
  });
  await minimum.getByRole("button", { name: "Delete", exact: true }).click();
  await page
    .getByRole("dialog", { name: "Delete variable" })
    .getByRole("button", { name: "Delete", exact: true })
    .click();
  await expect(minimum).toBeHidden();
  expect((await snapshot(page, url)).bundle!.variables).not.toHaveProperty(
    "minimum_amount",
  );

  await page
    .locator(".variables-table")
    .getByRole("button", { name: "order_status" })
    .click();
  const editor = page.getByRole("complementary", { name: "order_status" });
  await expect(
    editor.getByRole("button", { name: "Delete", exact: true }),
  ).toBeDisabled();
  const before = await commits(page, url);
  await editor.getByRole("button", { name: "Rename…", exact: true }).click();
  const rename = page.getByRole("dialog", { name: "Rename variable" });
  await rename.getByLabel("Name", { exact: true }).fill("revenue_status");
  await rename.getByRole("button", { name: "Rename", exact: true }).click();
  await expect(
    page.getByRole("complementary", { name: "revenue_status" }),
  ).toBeVisible();
  const renamed = await snapshot(page, url);
  expect(Object.keys(renamed.bundle!.variables as object)).toEqual([
    "revenue_status",
  ]);
  expect(
    renamed.bundle!.flow.nodes.find((n) => n.id === "validated")!.params.status,
  ).toEqual({ $var: "revenue_status" });
  expect(await commits(page, url)).toBe(before + 1);
  expect(await resultStatus(page, url, "dev", "validated")).toBe("valid");

  // Diagnostics appear on the variable, the binding and the toolbar banner.
  await update(page, url, (bundle) => {
    (bundle.variables as Record<string, any>).revenue_status.environments = {
      prod: "cancelled",
      staging: "paid",
    };
    bundle.flow.nodes.push({
      id: "orphan",
      template: "validated_orders",
      label: "Orphan orders",
      params: { status: { $var: "missing" } },
      position: { x: 530, y: 420 },
    });
  });
  const variable = page.getByRole("complementary", { name: "revenue_status" });
  await expect(variable.locator(".notice.error")).toContainText(
    "invalid value for prod",
  );
  await expect(variable.locator(".notice.warning")).toContainText(
    "which is not an environment of this instance",
  );
  await expect(variable).toContainText("staging");
  await expect(page.locator(".notice.warning").first()).toContainText(
    "missing is used by Orphan orders but is not declared.",
  );
  const prodCell = page
    .getByRole("row")
    .filter({ hasText: "revenue_status" })
    .getByRole("cell")
    .nth(5);
  await expect(prodCell).toHaveText("no value");
  await page.getByRole("link", { name: "Flow", exact: true }).click();
  await node(page, "Orphan orders").click();
  await expect(
    page
      .locator(".inspector")
      .getByRole("group", { name: "status is bound to missing" }),
  ).toContainText("This variable is not declared in variables.json.");
  await page
    .locator(".banner.error")
    .getByRole("button", { name: "Open in Variables" })
    .click();
  await expect(page).toHaveURL(/\/variables\?.*variable=revenue_status/);

  // Readers browse variables without editing them.
  const username = `variables-reader-${Date.now()}`;
  const user = await (
    await page.request.post("/api/users", {
      data: { username, password: "reader-browser-password" },
    })
  ).json();
  const project = (await snapshot(page, url)).worktree.project;
  expect(
    (
      await page.request.put(`/api/projects/${project}/members/${user.id}`, {
        data: { role: "reader" },
      })
    ).ok(),
  ).toBeTruthy();
  const context = await browser.newContext({ baseURL });
  try {
    const reader = await context.newPage();
    await reader.goto("/");
    await reader.getByLabel("Username", { exact: true }).fill(username);
    await reader
      .getByLabel("Password", { exact: true })
      .fill("reader-browser-password");
    await reader.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(
      reader.getByRole("navigation", { name: "Workspace", exact: true }),
    ).toBeVisible();
    await reader.goto(`/worktrees/${id}/variables?variable=revenue_status`);
    const readOnly = reader.getByRole("complementary", {
      name: "revenue_status",
    });
    await expect(
      readOnly.getByLabel("Default value", { exact: true }),
    ).toBeDisabled();
    await expect(
      readOnly.getByRole("button", { name: "Save changes" }),
    ).toHaveCount(0);
    await expect(
      reader.getByRole("button", { name: "New variable" }),
    ).toHaveCount(0);
  } finally {
    await context.close();
  }
});

test("promoting a choice preserves spaces in its options and the current result", async ({
  page,
}) => {
  const { id, url } = await example(page, (bundle) => {
    bundle.templates.spaced = `-- @label Spaced choices
-- @param status: choice(paid in full|refunded) = "paid in full"
-- @output result
SELECT {{ status }} AS status;`;
    bundle.flow.nodes = [
      {
        id: "spaced",
        template: "spaced",
        params: {},
        position: { x: 0, y: 0 },
      },
    ];
    bundle.flow.edges = [];
  });
  await run(page, url, "dev");
  await page.goto(`/worktrees/${id}/flow`);
  await page.locator('.react-flow__node[data-id="spaced"]').click();
  await page
    .getByRole("button", { name: "Bind status to a variable", exact: true })
    .click();
  await page
    .getByRole("button", {
      name: "Create a variable from “paid in full”…",
      exact: true,
    })
    .click();
  const dialog = page.getByRole("dialog", { name: "New variable" });
  await expect(dialog.getByLabel("Default value", { exact: true })).toHaveValue(
    "paid in full",
  );
  await dialog
    .getByRole("button", { name: "Create and bind", exact: true })
    .click();
  await expect(dialog).toBeHidden();
  expect((await snapshot(page, url)).bundle!.variables).toMatchObject({
    status: { type: "choice(paid in full|refunded)", default: "paid in full" },
  });
  expect(await resultStatus(page, url, "dev", "spaced")).toBe("valid");
});

test("invalid numeric variable drafts cannot save an older value", async ({
  page,
}) => {
  const { id, url } = await example(page, (bundle) => {
    bundle.variables = { threshold: { type: "number", default: 300 } };
  });
  await page.goto(`/worktrees/${id}/variables?variable=threshold`);
  const editor = page.getByRole("complementary", { name: "threshold" });
  await editor
    .getByLabel("Description", { exact: true })
    .fill("Minimum amount");
  const value = editor.getByLabel("Default value", { exact: true });
  await value.fill("-");
  await value.blur();
  const save = editor.getByRole("button", {
    name: "Save changes",
    exact: true,
  });
  await expect(save).toBeDisabled();
  await value.fill("1e-3");
  await value.blur();
  await expect(save).toBeEnabled();
  await save.click();
  await expect(save).toBeDisabled();
  expect((await snapshot(page, url)).bundle!.variables).toMatchObject({
    threshold: { default: 0.001, description: "Minimum amount" },
  });
});

test("a variable named constructor can be created, bound and audited", async ({
  page,
}) => {
  const { id, url } = await example(page);
  await page.goto(`/worktrees/${id}/variables`);
  await page.getByRole("button", { name: "New variable", exact: true }).click();
  const editor = page.getByRole("complementary", { name: "New variable" });
  await editor.getByLabel("Name", { exact: true }).fill("constructor");
  await editor.getByLabel("Default value", { exact: true }).fill("paid");
  await editor.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByRole("complementary", { name: "constructor" }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Flow", exact: true }).click();
  await node(page, "Paid orders").click();
  const inspector = page.locator(".inspector");
  await inspector
    .getByRole("button", { name: "Bind status to a variable", exact: true })
    .click();
  await inspector.getByRole("button", { name: /^constructor/ }).click();
  await expect(
    inspector.getByRole("group", { name: "status is bound to constructor" }),
  ).toBeVisible();
  // The run reads the saved bundle: start it once the binding is saved.
  await saved(page);
  expect(
    (await snapshot(page, url)).bundle!.flow.nodes.find(
      (n) => n.id === "validated",
    )!.params.status,
  ).toEqual({ $var: "constructor" });
  await run(page, url, "dev");
  await inspector.getByRole("button", { name: "SQL", exact: true }).click();
  await expect(inspector.locator(".variable-values")).toContainText(
    "constructor",
  );
  await page.getByRole("link", { name: "History", exact: true }).click();
  await page.locator(".history-row").first().click();
  await expect(
    page
      .getByRole("dialog", { name: "View execution" })
      .locator(".run-variables"),
  ).toContainText("constructor");
});

test("the editor normalizes imported types and rejects invalid choice declarations", async ({
  page,
}) => {
  const { id, url } = await example(page, (bundle) => {
    bundle.variables = {
      cities: { type: " list < text > ", default: ["New York"] },
    };
  });
  await page.goto(`/worktrees/${id}/variables?variable=cities`);
  const editor = page.getByRole("complementary", { name: "cities" });
  await expect(editor.getByLabel("Type", { exact: true })).toHaveValue(
    "list<text>",
  );
  await editor
    .getByLabel("Description", { exact: true })
    .fill("Selected cities");
  await editor
    .getByRole("button", { name: "Save changes", exact: true })
    .click();
  await expect(
    editor.getByRole("button", { name: "Save changes", exact: true }),
  ).toBeDisabled();
  expect((await snapshot(page, url)).bundle!.variables).toMatchObject({
    cities: { type: "list<text>", default: ["New York"] },
  });
  await page.getByRole("button", { name: "New variable", exact: true }).click();
  const creation = page.getByRole("complementary", { name: "New variable" });
  await creation.getByLabel("Name", { exact: true }).fill("status");
  await creation.getByLabel("Type", { exact: true }).selectOption("choice");
  const options = creation.getByLabel("Options, separated by commas", {
    exact: true,
  });
  await options.fill("paid, refunded");
  const defaultValue = creation.getByLabel("Default value", { exact: true });
  await defaultValue.selectOption("paid");
  const create = creation.getByRole("button", { name: "Create", exact: true });
  await options.fill("paid, paid");
  await expect(create).toBeDisabled();
  // A refused declaration offers no options: the stored default shows as unavailable.
  await expect(defaultValue.locator("option")).toHaveText([
    "paid · Unavailable",
  ]);
  await options.fill("paid, refunded (partial)");
  await expect(create).toBeDisabled();
  await options.fill("paid, refunded");
  await create.click();
  await expect(
    page.getByRole("complementary", { name: "status" }),
  ).toBeVisible();
  expect((await snapshot(page, url)).variables!.file_error).toBeNull();
});

test("filter on a period with a variable, typed or chosen in the guided form (workflow 4)", async ({
  page,
}) => {
  const { id, url } = await example(page, (bundle) => {
    bundle.variables = {
      report_start: {
        type: "date",
        description: "First order date included in the reports.",
        default: "2026-10-15",
        environments: { prod: "2026-10-01" },
      },
      oracle_schema: { type: "identifier", default: "DEMO" },
    };
    bundle.flow.nodes.push({
      id: "recent",
      template: "filter",
      label: "Recent orders",
      params: { condition: "amount >= 0" },
      position: { x: 280, y: 420 },
    });
    bundle.flow.edges.push({
      id: "orders_result_recent_source",
      source: "orders",
      target: "recent",
      source_handle: "result",
      target_handle: "source",
    });
  });
  await run(page, url, "dev");
  await page.goto(`/worktrees/${id}/flow?environment=dev`);
  await node(page, "Recent orders").click();
  const inspector = page.locator(".inspector");
  const condition = inspector.getByRole("textbox", { name: /condition/ });
  await condition.fill("order_date >= ");
  await condition.pressSequentially("{{ var.");
  // Only variables an expression can bind are suggested, with their value.
  const suggestions = inspector.getByRole("listbox", { name: "Variables" });
  await expect(suggestions.getByRole("option")).toHaveCount(1);
  await expect(
    suggestions.getByRole("option", { name: /report_start/ }),
  ).toContainText("date · dev 2026-10-15");
  await condition.press("Enter");
  await expect(condition).toHaveValue("order_date >= {{ var.report_start }}");
  await expect(suggestions).toBeHidden();
  const values = inspector.getByRole("list", {
    name: "Variables used by this expression",
  });
  await expect(values).toContainText("report_start");
  await expect(values.locator(".active")).toHaveText(
    "dev 2026-10-15 (default)",
  );
  await expect(values).toContainText("prod 2026-10-01");
  await condition.blur();
  await saved(page);
  const recent = (await snapshot(page, url)).bundle!.flow.nodes.find(
    (n) => n.id === "recent",
  )!;
  expect(recent.params.condition).toBe("order_date >= {{ var.report_start }}");
  expect(
    (await snapshot(page, url)).variables!.declarations.report_start.usages,
  ).toEqual([
    {
      node: "recent",
      label: "Recent orders",
      name: [{ label: "Recent orders" }],
      param: "condition",
      expression: true,
    },
  ]);

  // Each environment binds its own date.
  await run(page, url, "dev");
  await run(page, url, "prod");
  const rows = async (environment: string) =>
    (
      await (
        await page.request.get(
          `${url}/preview/recent?environment=${environment}&limit=200`,
        )
      ).json()
    ).filtered_count as number;
  expect(await rows("dev")).toBe(50);
  expect(await rows("prod")).toBe(120);

  await inspector.getByRole("button", { name: "SQL", exact: true }).click();
  const bound = inspector.locator(".variable-values");
  await expect(bound).toContainText("report_start");
  await expect(bound).toContainText("condition · $var_report_start");
  await expect(bound).toContainText("2026-10-15");

  // Lineage shows the date that was used, labeled with its variable.
  await page
    .getByRole("button", { name: /Explain this value: amount, rows 1,/ })
    .click();
  const lineage = page.getByRole("complementary", {
    name: "Lineage",
    exact: true,
  });
  await expect(lineage.locator(".lineage-step.root")).toBeVisible();
  await expect(lineage.locator(".lineage-loading")).toHaveCount(0);
  await expect(lineage.locator(".lineage-selection").first()).toContainText(
    "order_date >= CAST('2026-10-15' AS DATE) (report_start)",
  );
  await lineage.getByRole("button", { name: "Close", exact: true }).click();
  await expect(lineage).toHaveCount(0);

  // The guided form offers the same variables as a condition value.
  await inspector
    .getByRole("button", { name: "Parameters", exact: true })
    .click();
  await inspector
    .getByRole("button", { name: "Reset to an empty form", exact: true })
    .click();
  await inspector
    .getByRole("button", { name: "Add condition", exact: true })
    .click();
  await chooseOption(
    inspector.getByRole("combobox", { name: "Column", exact: true }),
    "order_date",
  );
  await inspector.getByLabel("Operator", { exact: true }).selectOption("<");
  await inspector
    .getByLabel("Value source", { exact: true })
    .selectOption("report_start");
  await expect(inspector.getByLabel("Value", { exact: true })).toBeHidden();
  await saved(page);
  await expect
    .poll(
      async () =>
        (await snapshot(page, url)).bundle!.flow.nodes.find(
          (n) => n.id === "recent",
        )!.params.condition,
    )
    .toEqual({
      mode: "and",
      conditions: [
        {
          column: "order_date",
          operator: "<",
          value: "{{ var.report_start }}",
        },
      ],
    });
  await expect(page.locator(".preview-header .badge")).toHaveText("Stale");
});

test("a variable diagnostic asks before replacing the active variable draft", async ({
  page,
}) => {
  const { id } = await createFilterProject(page, (bundle) => {
    bundle.variables = {
      first: { type: "text", default: "saved" },
      broken: { type: "number", default: "invalid" },
    };
  });
  await page.goto(`/worktrees/${id}/variables?variable=first`);
  const editor = page.getByRole("complementary", {
    name: "first",
    exact: true,
  });
  await editor
    .getByLabel("Description", { exact: true })
    .fill("Keep this draft");
  await page
    .getByRole("button", { name: "Open in Variables", exact: true })
    .click();
  const dialog = page.getByRole("dialog", {
    name: "Unsaved changes",
    exact: true,
  });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(
    editor.getByRole("textbox", { name: "Description", exact: true }),
  ).toHaveValue("Keep this draft");
  await expect(page).toHaveURL(/variable=first/);
  await page
    .getByRole("button", { name: "Open in Variables", exact: true })
    .click();
  await dialog
    .getByRole("button", { name: "Discard changes", exact: true })
    .click();
  await expect(
    page.getByRole("complementary", { name: "broken", exact: true }),
  ).toBeVisible();
});

test("export variables as CSV and XLSX, then import an edited spreadsheet", async ({
  page,
}, testInfo) => {
  const { id, url } = await example(
    page,
    bindOrderStatus({ prod: "refunded" }),
  );
  await update(page, url, (bundle) => {
    Object.assign(bundle.variables as object, {
      regions: { type: "list<text>", default: ["EU", "US"] },
      unused_flag: { type: "boolean", default: false },
    });
  });
  await page.goto(`/worktrees/${id}/variables?environment=dev`);
  const table = page.locator(".variables-table");
  const row = (name: string) =>
    table.getByRole("row").filter({ hasText: name });
  await expect(row("order_status").getByRole("cell").nth(1)).toHaveText(
    "Order status counted as revenue.",
  );

  const download = async (name: RegExp) => {
    const started = page.waitForEvent("download");
    await page.getByRole("button", { name: "Export", exact: true }).click();
    await page.getByRole("menuitem", { name }).click();
    const file = await started;
    const path = testInfo.outputPath(file.suggestedFilename());
    await file.saveAs(path);
    return { name: file.suggestedFilename(), path };
  };
  const csv = await download(/CSV file/);
  expect(csv.name).toBe("northstar-main-variables.csv");
  const text = readFileSync(csv.path, "utf8");
  expect(text).toContain(
    "order_status,choice(paid|refunded|pending),Order status counted as revenue.,paid,,refunded",
  );
  expect(text).toContain('regions,list<text>,,"EU\nUS"');
  const workbook = await download(/Excel workbook/);
  expect(workbook.name).toBe("northstar-main-variables.xlsx");
  expect(readFileSync(workbook.path).subarray(0, 2).toString()).toBe("PK");

  // The exported workbook imports back without any change.
  const input = page.locator('.variables-transfer input[type="file"]');
  const dialog = page.getByRole("dialog", { name: "Import variables" });
  const summary = dialog.getByRole("list", { name: "Import summary" });
  await input.setInputFiles(workbook.path);
  await expect(summary).toContainText("3 unchanged");
  await expect(dialog).toContainText(
    "The file matches the project: there is nothing to import.",
  );
  await expect(
    dialog.getByRole("button", { name: "Import", exact: true }),
  ).toBeDisabled();
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();

  // A semicolon-separated file, as French spreadsheets save it.
  const edited = testInfo.outputPath("edited.csv");
  writeFileSync(
    edited,
    "name;type;default;prod\norder_status;;paid;pending\nmax_rows;number;1000;2,5\n",
  );
  const before = await commits(page, url);
  await input.setInputFiles(edited);
  await expect(summary).toContainText("1 new");
  await expect(summary).toContainText("1 changed");
  await expect(
    dialog.getByRole("listitem").filter({ hasText: "order_status" }),
  ).toContainText("prod: refunded → pending");
  await dialog
    .getByLabel("Delete the variables that are not in the file")
    .check();
  await expect(summary).toContainText("2 deleted");
  await dialog.getByRole("button", { name: "Import", exact: true }).click();
  await expect(
    page.getByText("Variables imported · added: 1, changed: 1, deleted: 2."),
  ).toBeVisible();
  await saved(page);
  expect((await snapshot(page, url)).bundle!.variables).toEqual({
    order_status: { ...ORDER_STATUS, environments: { prod: "pending" } },
    max_rows: { type: "number", default: 1000, environments: { prod: 2.5 } },
  });
  expect(await commits(page, url)).toBe(before + 1);
  await expect(row("max_rows").getByRole("cell").nth(5)).toHaveText("2.5");
});
