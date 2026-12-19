import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { codePanel, signIn } from "./helpers";
import fr from "../src/locales/fr.json" with { type: "json" };
import pt from "../src/locales/pt.json" with { type: "json" };

const COVERAGE_LIMIT =
  /Coverage limitation|not yet supported|could choose between|no source-cell mapping|error in Duckpad/;

// The enriched example adds another join to every traced order.
test.setTimeout(90000);

async function example(page: Page) {
  await signIn(page);
  const worktree = await (
    await page.request.post("/api/example", { data: {} })
  ).json();
  const run = await (
    await page.request.post(`/api/worktrees/${worktree.id}/runs`, {
      data: { environment: "dev" },
    })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
      { timeout: 30000 },
    )
    .toBe("success");
  await page.goto(`/worktrees/${worktree.id}/flow`);
  await page
    .locator(".react-flow__node")
    .filter({ has: page.getByText("Regional revenue", { exact: true }) })
    .click();
  await page.getByLabel("Output", { exact: true }).selectOption("report");
  return worktree.id as string;
}

async function explain(page: Page, column = "net_share", row = 1) {
  await page
    .getByRole("button", {
      name: new RegExp(`Explain this value: ${column}, rows ${row},`),
    })
    .click();
  const panel = page.getByRole("complementary", {
    name: "Lineage",
    exact: true,
  });
  await expect(panel.locator(".lineage-step.root")).toBeVisible({
    timeout: 30000,
  });
  await expect(panel.locator(".lineage-loading")).toHaveCount(0, {
    timeout: 30000,
  });
  return panel;
}

test("Northstar follows all nodes through nested components in at most ten requests", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await example(page);
  const requests: string[] = [];
  page.on("request", (req) => {
    if (req.url().endsWith("/lineage")) requests.push(req.postData() || "");
  });
  const panel = await explain(page);
  await expect(panel.locator(".lineage-step header button")).toHaveText([
    "Rank regions",
    "Revenue by region",
    "Eligible orders",
    "Net amounts",
    "Channel fees",
    "Paid orders",
    "Enrich orders",
    "Orders",
  ]);
  expect(requests.length).toBeLessThanOrEqual(10);
  await expect(panel.locator(".root .lineage-equation")).toContainText(
    "6643.32",
  );
  await expect(panel.locator(".root .lineage-equation")).toContainText(
    "25959.99",
  );
  await expect(panel.locator(".root .lineage-equation")).toContainText("25.6");
  await expect(panel).not.toContainText(COVERAGE_LIMIT);
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(
    page.locator(".react-flow__node.lineage-traced"),
  ).not.toHaveCount(0);
  const url = page.url();
  await panel
    .getByRole("button", { name: "Open on the canvas", exact: false })
    .last()
    .click();
  await expect(
    page
      .locator(".react-flow__node.lineage-traced")
      .filter({ hasText: "Revenue by region" }),
  ).toBeVisible();
  await expect(panel.locator(".lineage-step")).toHaveCount(8);
  await page.goto(url);
  await expect(page.locator(".lineage-step.root")).toContainText("25.6");
  expect(errors).toEqual([]);
});

test("column origins connect Columns, table and value levels with a shareable path", async ({
  page,
}) => {
  await example(page);
  await page.getByRole("tab", { name: /^Columns/ }).click();
  await page
    .getByRole("button", { name: "Lineage: net_share", exact: true })
    .click();
  const panel = page.getByRole("complementary", {
    name: "Lineage",
    exact: true,
  });
  await expect(panel.locator(".lineage-column-summary")).toContainText(
    "3 calculations",
  );
  await expect(panel.locator(".lineage-step header button")).toHaveText([
    "Rank regions",
    "Revenue by region",
    "Eligible orders",
    "Net amounts",
    "Channel fees",
    "Paid orders",
    "Enrich orders",
    "Orders",
  ]);
  await expect(panel).not.toContainText("Incomplete");
  await expect(panel).not.toContainText("relation_");
  await expect(
    page.locator('.react-flow__node[data-id="net"] .node-lineage-value'),
  ).toContainText("ƒ net_amount");
  await expect(
    panel.getByRole("button", { name: "Impact", exact: true }),
  ).toBeEnabled();
  const url = page.url();
  await page.reload();
  await expect(panel.locator(".lineage-column-summary")).toContainText(
    "Orders · amount",
  );
  await panel.locator(".lineage-breadcrumb button").first().click();
  await expect(
    panel
      .locator(".lineage-column-link")
      .filter({ has: page.getByText("region", { exact: true }) }),
  ).toContainText("Carried from Customers · region");
  await panel
    .locator(".lineage-column-link")
    .filter({ has: page.getByText("region", { exact: true }) })
    .click();
  await expect(panel.locator(".lineage-step").last()).toContainText(
    "Customers",
  );
  await expect(
    panel
      .locator(".lineage-column-condition")
      .filter({ hasText: "customer_id" })
      .first(),
  ).toBeVisible();
  await page.goto(url);
  await page.getByRole("tab", { name: /^Data/ }).click();
  await explain(page);
  await panel.locator(".lineage-breadcrumb button").nth(1).click();
  await expect(panel.locator(".lineage-column-summary")).toContainText(
    "3 calculations",
  );
  const accessibility = await new AxeBuilder({ page })
    .include(".lineage-panel")
    .analyze();
  expect(accessibility.violations).toEqual([]);
});

test("aggregate values paginate, change the followed row, and open contributor rows in Data", async ({
  page,
}) => {
  await example(page);
  const panel = await explain(page, "net_revenue");
  const aggregate = panel
    .locator(".lineage-step")
    .filter({
      has: page.locator("header button", { hasText: "Revenue by region" }),
    })
    .first();
  await expect(aggregate.locator(".lineage-value")).toHaveCount(5);
  await expect(aggregate).toContainText("+ 22 more");
  await expect(aggregate.locator(".lineage-equation")).toContainText("6643.32");
  await aggregate.getByRole("button", { name: "Show the 27 values" }).click();
  await expect(aggregate.locator(".lineage-value")).toHaveCount(27);
  await aggregate.locator(".lineage-value").last().click();
  await expect(panel.locator(".lineage-loading")).toHaveCount(0);
  await expect(
    panel
      .locator(".lineage-step")
      .filter({ hasText: "Eligible orders" })
      .first(),
  ).not.toContainText("84.15");
  await aggregate
    .getByRole("button", { name: "Open the 27 rows in Data" })
    .click();
  const data = page.getByRole("region", { name: "Results", exact: true });
  await expect(data).toContainText("Contributing rows");
  await expect(data.locator("tbody tr")).toHaveCount(27);
  await data.getByRole("searchbox").fill("South");
  await expect(data.locator("tbody tr")).toHaveCount(27);
});

test("the column level of the breadcrumb lists the columns to choose from", async ({
  page,
}) => {
  await example(page);
  await page.getByRole("button", { name: "Lineage", exact: true }).click();
  const panel = page.getByRole("complementary", {
    name: "Lineage",
    exact: true,
  });
  const level = panel.locator(".lineage-crumb.chooser");
  await expect(level).toHaveText("Choose a column");
  await level.click();
  const columns = panel.getByRole("menuitemradio");
  // Opened on the node, the list covers each of its outputs and scrolls.
  await expect(columns.filter({ hasText: "net_share" })).toContainText(
    "Computed here",
  );
  await expect(columns.first()).toBeFocused();
  const accessibility = await new AxeBuilder({ page })
    .include(".lineage-panel")
    .analyze();
  expect(accessibility.violations).toEqual([]);
  // Escape closes the list and leaves the panel open.
  await page.keyboard.press("Escape");
  await expect(columns).toHaveCount(0);
  await expect(level).toBeFocused();
  await level.click();
  await columns.filter({ hasText: "net_share" }).click();
  await expect(level).toHaveText("net_share");
  await expect(panel.locator(".lineage-column-summary")).toContainText(
    "3 calculations",
  );
  // Another column is one choice away, in the direction already shown.
  const impact = panel.getByRole("button", { name: "Impact", exact: true });
  await impact.click();
  await level.click();
  await expect(columns.filter({ hasText: "net_share" })).toHaveAttribute(
    "aria-checked",
    "true",
  );
  await columns.filter({ hasText: "net_revenue" }).click();
  await expect(level).toHaveText("net_revenue");
  await expect(impact).toHaveAttribute("aria-pressed", "true");
  await expect(panel).toContainText("Renaming net_revenue");
});

test("the panel follows the node chosen on the canvas and Escape closes it from anywhere", async ({
  page,
}) => {
  await example(page);
  const panel = await explain(page);
  const selection = page.locator(".react-flow__node.selected");
  const node = (name: string) =>
    page
      .locator(".react-flow__node")
      .filter({ has: page.getByText(name, { exact: true }) });
  const fit = page.getByRole("button", { name: "Fit view", exact: true });
  // The focus is still on the cell in Data: Escape closes the panel and keeps the node.
  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
  await expect(selection).toHaveCount(1);
  await expect(page.locator("#node-inspector .inspector")).toBeVisible();
  await page.goBack();
  await expect(panel.locator(".lineage-step.root")).toBeVisible();
  // Another node chosen on the canvas replaces the explanation by its own lineage.
  const table = panel.locator(".lineage-breadcrumb button").first();
  await fit.click();
  await node("Net amounts").click();
  await expect(table).toHaveText("Net amounts");
  await expect(table).toHaveAttribute("aria-current", "page");
  await expect(panel.locator(".lineage-sources")).toContainText("Channel fees");
  // The direction shown is kept from one node to the next.
  const impact = panel.getByRole("button", { name: "Impact", exact: true });
  await impact.click();
  await fit.click();
  await node("Paid orders").click();
  await expect(table).toHaveText("Paid orders");
  await expect(impact).toHaveAttribute("aria-pressed", "true");
  await expect(selection).toHaveAttribute("data-id", "validated");
  // Back returns to the previous node.
  await page.goBack();
  await expect(table).toHaveText("Net amounts");
  await expect(selection).toHaveAttribute("data-id", "net");
  // On a focused node, Escape closes the panel first and clears the selection next.
  await fit.click();
  await node("Paid orders").click();
  await expect(table).toHaveText("Paid orders");
  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
  await expect(selection).toHaveAttribute("data-id", "validated");
  await page.keyboard.press("Escape");
  await expect(selection).toHaveCount(0);
});

test("an export lists the columns of its input, like its results", async ({
  page,
}) => {
  await example(page);
  await page.getByRole("button", { name: "Fit view", exact: true }).click();
  await page
    .locator(".react-flow__node")
    .filter({ has: page.getByText("Export revenue", { exact: true }) })
    .click();
  await page.getByRole("button", { name: "Lineage", exact: true }).click();
  const panel = page.getByRole("complementary", {
    name: "Lineage",
    exact: true,
  });
  await expect(
    panel
      .locator(".lineage-columns .lineage-column-link")
      .filter({ hasText: "net_share" }),
  ).toContainText("Computed in Rank regions");
  await expect(panel).not.toContainText("Node or output not found");
  await panel.locator(".lineage-crumb.chooser").click();
  await panel.getByRole("menuitemradio", { name: /net_share/ }).click();
  await expect(panel.locator(".lineage-breadcrumb button").first()).toHaveText(
    "Export revenue · source",
  );
  // The export carries the column as it is; its origin continues upstream.
  await expect(panel.locator(".lineage-step header button").first()).toHaveText(
    "Export revenue",
  );
  await expect(panel.locator(".lineage-column-summary")).toContainText(
    "3 calculations",
  );
  await panel.getByRole("button", { name: "Impact", exact: true }).click();
  await expect(panel.locator(".lineage-column-summary")).toHaveText(
    "Export revenue is an export: nothing in the project reads net_share after it.",
  );
});

test("forks of the table path read like branches and deep ones wait folded", async ({
  page,
}) => {
  await signIn(page);
  const tree = await (
    await page.request.post("/api/projects", { data: { name: "Forks" } })
  ).json();
  const snapshot = await (
    await page.request.get(`/api/worktrees/${tree.id}`)
  ).json();
  const source = (id: string) =>
    `-- @label ${id}\n-- @output result\nSELECT 1 AS id, 2 AS ${id}_value;`;
  const join = (id: string) =>
    `-- @label ${id}\n-- @input left\n-- @input right\n-- @output result\nSELECT l.*, r.* EXCLUDE (id) FROM {{ left }} l JOIN {{ right }} r ON l.id = r.id;`;
  // Each join reads the path on the left and forks on the right, three forks deep;
  // the last fork holds two nodes.
  const joins = [
    ["report", "orders", "profiles"],
    ["profiles", "customers", "geography"],
    ["geography", "segments", "regions"],
  ];
  const sources = ["orders", "customers", "segments", "countries"];
  const edge = (source: string, target: string, input: string) => ({
    id: `${source}_${target}`,
    source,
    source_handle: "result",
    target,
    target_handle: input,
  });
  const saved = await page.request.put(`/api/worktrees/${tree.id}`, {
    data: {
      revision: snapshot.revision,
      files: {
        ...snapshot.files,
        "flow.json": JSON.stringify({
          name: "Forks",
          nodes: [...sources, "regions", ...joins.map(([id]) => id)].map(
            (id) => ({ id, params: {} }),
          ),
          edges: [
            edge("countries", "regions", "source"),
            ...joins.flatMap(([id, left, right]) => [
              edge(left, id, "left"),
              edge(right, id, "right"),
            ]),
          ],
        }),
        ...Object.fromEntries([
          ...sources.map((id) => [`nodes/${id}.sql`, source(id)]),
          ...joins.map(([id]) => [`nodes/${id}.sql`, join(id)]),
        ]),
        "nodes/regions.sql":
          "-- @label regions\n-- @input source\n-- @output result\nSELECT * FROM {{ source }};",
      },
    },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
  await page.goto(`/worktrees/${tree.id}/flow?node=report&lineage=report`);
  const panel = page.getByRole("complementary", {
    name: "Lineage",
    exact: true,
  });
  const path = panel.locator(".lineage-table-path");
  const step = (name: string) =>
    path.locator(".lineage-table-step > .text-button", {
      hasText: new RegExp(`^${name}$`),
    });
  // The path keeps its column; each fork shifts its branch by one lane.
  const left = async (name: string) => (await step(name).boundingBox())!.x;
  await expect(step("geography")).toBeVisible();
  expect(await left("orders")).toBe(await left("report"));
  expect(await left("profiles")).toBeGreaterThan(await left("report"));
  expect(await left("geography")).toBeGreaterThan(await left("profiles"));
  expect(await left("customers")).toBe(await left("profiles"));
  // The third fork waits folded, naming what it holds and where it ends.
  const folded = path.locator("details.lineage-branch > summary");
  await expect(folded).toHaveText("2 nodes← countries");
  await expect(step("regions")).toBeHidden();
  await folded.click();
  await expect(step("regions")).toBeVisible();
  await expect(step("countries")).toBeVisible();
  const accessibility = await new AxeBuilder({ page })
    .include(".lineage-panel")
    .analyze();
  expect(accessibility.violations).toEqual([]);
});

test("table Origin and Impact work before a run and include computed variables", async ({
  page,
}) => {
  await signIn(page);
  const tree = await (
    await page.request.post("/api/example", { data: {} })
  ).json();
  await page.goto(`/worktrees/${tree.id}/flow`);
  await page
    .locator(".react-flow__node")
    .filter({ has: page.getByText("Export revenue", { exact: true }) })
    .click();
  await page.getByRole("button", { name: "Lineage", exact: true }).click();
  const panel = page.getByRole("complementary", {
    name: "Lineage",
    exact: true,
  });
  await expect(panel).toContainText("report_month");
  await expect(panel).toContainText("Reporting period");
  // Its columns are those of its input: before a run, the panel says which node to run.
  await expect(panel).not.toContainText("Node or output not found");
  await expect(panel.locator(".lineage-sources")).toContainText("Orders");
  // The path keeps one column however long it is; a second input opens a branch beside it.
  const steps = await panel
    .locator(".lineage-table-step > .text-button")
    .evaluateAll((buttons) =>
      buttons.map(
        (button) =>
          [button.textContent, button.getBoundingClientRect().left] as const,
      ),
    );
  const left = (name: string) => steps.find(([text]) => text === name)?.[1];
  expect(left("Orders")).toBe(left("Net amounts"));
  expect(left("Net amounts")).toBe(left("Export revenue"));
  await expect(
    panel.locator(".lineage-branch").filter({ hasText: "Channel fees" }),
  ).toBeVisible();
  await panel.getByRole("button", { name: "Close", exact: true }).click();
  await page.getByRole("button", { name: "Fit view", exact: true }).click();
  await page
    .locator(".react-flow__node")
    .filter({ has: page.getByText("Orders", { exact: true }) })
    .click();
  await page.getByRole("button", { name: "Lineage", exact: true }).click();
  await panel.getByRole("button", { name: "Impact", exact: true }).click();
  await expect(panel.locator(".lineage-sources")).toContainText(
    "Export revenue",
  );
});

test("a new cell updates the panel and browser Back restores the previous cell", async ({
  page,
}) => {
  await example(page);
  const panel = await explain(page);
  await explain(page, "net_share", 2);
  await expect(panel.locator(".root .lineage-equation")).toContainText("25.1");
  await page.goBack();
  await expect(panel.locator(".root .lineage-equation")).toContainText("25.6");
  await panel.getByRole("button", { name: "Close", exact: true }).click();
  await expect(panel).toHaveCount(0);
  await expect(page.locator("#node-inspector .inspector")).toBeVisible();
});

test("closing or opening code ends the exploration and its contributing rows", async ({
  page,
}) => {
  await example(page);
  const panel = await explain(page, "net_revenue");
  await panel.getByRole("button", { name: "Open the 27 rows in Data" }).click();
  const data = page.getByRole("region", { name: "Results", exact: true });
  await expect(data).toContainText("Contributing rows");
  await panel.getByRole("button", { name: "Close", exact: true }).click();
  await expect(panel).toHaveCount(0);
  await expect(data).not.toContainText("Contributing rows");
  await expect(page.locator("#node-inspector .inspector")).toBeVisible();
  // Back reopens the exploration on the canvas level of its node.
  await page.goBack();
  await expect(panel.locator(".lineage-step.root")).toBeVisible();
  await page.getByRole("button", { name: "Fit view", exact: true }).click();
  await page
    .locator(".react-flow__node")
    .filter({ has: page.getByText("Paid orders", { exact: true }) })
    .locator(".node-shape")
    .dblclick();
  await expect(codePanel(page).locator(".monaco-editor")).toBeVisible();
  await expect(panel).toHaveCount(0);
});

test("recalculation interrupts and a saved old link never explains the new generation", async ({
  page,
}) => {
  const tree = await example(page);
  const panel = await explain(page);
  const old = page.url();
  await page.request.post(`/api/worktrees/${tree}/runs`, {
    data: { environment: "dev" },
  });
  await expect(panel.getByRole("alert")).toContainText(
    "This exploration was interrupted",
  );
  await expect(panel.locator(".lineage-step")).toHaveCount(0);
  await page.goto(old);
  await expect(
    page
      .getByRole("complementary", { name: "Lineage", exact: true })
      .getByRole("alert"),
  ).toBeVisible();
  await expect(page.locator(".lineage-step")).toHaveCount(0);
});

test("coverage errors stop branches and failed reads can be retried", async ({
  page,
}) => {
  await example(page);
  let fail = true;
  await page.route("**/lineage", (route) =>
    fail
      ? route.fulfill({
          status: 503,
          json: { error: "Temporarily unavailable" },
        })
      : route.fulfill({
          json: {
            ...route.request().postDataJSON(),
            node: "report::rank",
            value: 0,
            complete: false,
            coverage_category: "ambiguous",
            warnings: ["This SQL construct is not supported."],
            contributions: [],
            total: 0,
            context_total: 0,
            page_size: 5,
          },
        }),
  );
  await page
    .getByRole("button", { name: /Explain this value: net_share, rows 1,/ })
    .click();
  const panel = page.getByRole("complementary", {
    name: "Lineage",
    exact: true,
  });
  await expect(panel.getByRole("alert")).toContainText(
    "Temporarily unavailable",
  );
  fail = false;
  await panel.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(panel).toContainText("This SQL construct is not supported.");
  await expect(panel.locator(".notice.warning strong")).toHaveText(
    "DuckDB could choose between several occurrences. The result does not identify its choice.",
  );
  await expect(panel.locator(".lineage-step")).toHaveCount(1);
});

test("the resizable panel is accessible and keeps the grid usable on narrow screens", async ({
  page,
}) => {
  await example(page);
  const panel = await explain(page);
  const accessibility = await new AxeBuilder({ page })
    .include(".lineage-panel")
    .analyze();
  expect(accessibility.violations).toEqual([]);
  const resize = page.getByRole("separator", {
    name: "Resize Lineage",
    exact: true,
  });
  const before = await panel.boundingBox();
  await resize.focus();
  await page.keyboard.press("ArrowLeft");
  expect((await panel.boundingBox())!.width).toBeGreaterThan(before!.width);
  await page.setViewportSize({ width: 600, height: 800 });
  await expect(async () => {
    const box = await panel.boundingBox();
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width).toBeLessThanOrEqual(600);
  }).toPass();
});

test("six real calculations of the same column remain six visible steps", async ({
  page,
}) => {
  await signIn(page);
  const tree = await (
    await page.request.post("/api/projects", {
      data: { name: "Repeated calculations" },
    })
  ).json();
  const snapshot = await (
    await page.request.get(`/api/worktrees/${tree.id}`)
  ).json();
  const ids = [
    "source",
    ...Array.from({ length: 6 }, (_, i) => `step${i + 1}`),
  ];
  const files = {
    ...snapshot.files,
    "flow.json": JSON.stringify({
      name: "Repeated calculations",
      nodes: ids.map((id) => ({ id, params: {} })),
      edges: ids.slice(1).map((id, i) => ({
        id: `e${i}`,
        source: ids[i],
        source_handle: "result",
        target: id,
        target_handle: "input",
      })),
    }),
  };
  for (const [index, id] of ids.entries())
    files[`nodes/${id}.sql`] = index
      ? `-- @label Step ${index}\n-- @input input\n-- @output result\nSELECT amount * 2 AS amount FROM {{ input }};`
      : "-- @label Source\n-- @output result\nSELECT 1 AS amount;";
  const saved = await page.request.put(`/api/worktrees/${tree.id}`, {
    data: { revision: snapshot.revision, files },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
  const run = await (
    await page.request.post(`/api/worktrees/${tree.id}/runs`, {
      data: { environment: "dev" },
    })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
    )
    .toBe("success");
  await page.goto(`/worktrees/${tree.id}/flow?node=step6`);
  const panel = await explain(page, "amount");
  await expect(panel.locator(".lineage-step.calculation")).toHaveCount(6);
  await expect(panel.locator(".lineage-step header button")).toHaveText([
    "Step 6",
    "Step 5",
    "Step 4",
    "Step 3",
    "Step 2",
    "Step 1",
    "Source",
  ]);
  await expect(panel.locator(".root .lineage-equation")).toContainText(
    "32 * 2",
  );
});

test("column lineage describes a project that has never run", async ({
  page,
}) => {
  await signIn(page);
  const tree = await (
    await page.request.post("/api/projects", {
      data: { name: "Static columns" },
    })
  ).json();
  const snapshot = await (
    await page.request.get(`/api/worktrees/${tree.id}`)
  ).json();
  const saved = await page.request.put(`/api/worktrees/${tree.id}`, {
    data: {
      revision: snapshot.revision,
      files: {
        ...snapshot.files,
        "flow.json": JSON.stringify({
          name: "Static columns",
          nodes: [{ id: "source", params: {} }],
          edges: [],
        }),
        "nodes/source.sql":
          "-- @output first\nSELECT 2::INTEGER AS amount;\n-- @output result\nSELECT amount * 3 AS total FROM {{ first }};",
      },
    },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
  await page.goto(
    `/worktrees/${tree.id}/flow?node=source&lineage=source&output=result&column=total`,
  );
  const panel = page.getByRole("complementary", {
    name: "Lineage",
    exact: true,
  });
  await expect(panel.locator(".lineage-column-expression")).toContainText([
    "total",
    "amount",
  ]);
  await expect(panel).not.toContainText("Incomplete");
  await expect(
    panel.locator(".lineage-column-expression").first(),
  ).toContainText("* 3");
  await page.getByRole("tab", { name: /^Columns/ }).click();
  await expect(
    page.getByRole("button", { name: "Lineage: total", exact: true }),
  ).toBeVisible();
});

test("the panel translates its controls and copies execution evidence", async ({
  page,
  context,
}) => {
  await example(page);
  const panel = await explain(page);
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await panel.getByRole("button", { name: "Copy", exact: true }).click();
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  expect(copied).toContain("Environment: dev");
  expect(copied).toContain("Run: run_");
  expect(copied).toMatch(/Commit: [0-9a-f]{40}/);
  expect(copied).toContain("25959.99");
  for (const [language, name, origin] of [
    ["fr", fr.lineage, fr.lineageOrigin],
    ["pt", pt.lineage, pt.lineageOrigin],
  ]) {
    await page.evaluate(
      (language) => localStorage.setItem("duckpad-language", language),
      language,
    );
    await page.reload();
    const translated = page.getByRole("complementary", { name, exact: true });
    await expect(
      translated.getByRole("button", { name: origin, exact: true }),
    ).toBeVisible();
    await expect(translated.locator(".lineage-step.root")).toBeVisible();
  }
});

test("column impact previews a single save, reruns and supports Undo", async ({
  page,
}) => {
  const worktree = await example(page);
  const read = async () =>
    (await page.request.get(`/api/worktrees/${worktree}`)).json();
  await page.goto(
    `/worktrees/${worktree}/flow?lineage=orders&output=result&column=amount&direction=impact`,
  );
  const panel = page.getByRole("complementary", {
    name: "Lineage",
    exact: true,
  });
  await expect(panel.locator(".impact-edit")).toContainText("amount_positive");
  await expect(panel.locator(".impact-edit")).toContainText(
    "large_order_review",
  );
  await expect(panel.locator(".impact-edit")).toContainText("Orders to review");
  await expect(panel.locator(".impact-derived")).toContainText("net_share");
  await expect(panel.locator(".impact-exports")).toContainText(
    "Export revenue",
  );
  await expect(panel.locator(".impact-unaffected")).toContainText(
    "Reporting period",
  );
  await panel.getByRole("button", { name: "Rename…" }).click();
  await expect(panel).toContainText(
    "The source file or table must provide the new column name",
  );
  await page.reload();
  await expect(panel.locator(".impact-edit")).toContainText("amount_positive");
  await page.goto(
    `/worktrees/${worktree}/flow?lineage=net&output=result&column=net_amount&direction=impact`,
  );
  await panel.getByRole("button", { name: "Rename…" }).click();
  const before = await read();
  await panel.getByLabel("New column name").fill("amount");
  await panel
    .getByRole("button", { name: "Preview changes", exact: true })
    .click();
  await expect(panel.getByRole("alert")).toContainText("already exists");
  expect((await read()).revision).toBe(before.revision);
  await panel.getByLabel("New column name").fill("net_value");
  await panel
    .getByRole("button", { name: "Preview changes", exact: true })
    .click();
  await expect(panel.locator(".impact-file")).not.toHaveCount(0);
  const files = await panel.locator(".impact-file summary").allTextContents();
  const accessibility = await new AxeBuilder({ page })
    .include(".lineage-panel")
    .analyze();
  expect(accessibility.violations).toEqual([]);
  const saved = page.waitForResponse((response) =>
    response.url().includes("/lineage/rename"),
  );
  await panel
    .getByRole("button", { name: "Apply rename", exact: true })
    .click();
  expect((await saved).ok()).toBe(true);
  const after = await read();
  const changed = Object.keys({ ...before.files, ...after.files }).filter(
    (key) => before.files[key] !== after.files[key],
  );
  expect(changed.sort()).toEqual(files.sort());
  const run = await (
    await page.request.post(`/api/worktrees/${worktree}/runs`, {
      data: { environment: "dev" },
    })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
      { timeout: 30000 },
    )
    .toBe("success");
  const columns = await (
    await page.request.get(
      `/api/worktrees/${worktree}/lineage/columns?node=net&port=result&environment=dev`,
    )
  ).json();
  expect(
    columns.outputs[0].columns.map((c: { name: string }) => c.name),
  ).toContain("net_value");
  await panel.getByRole("button", { name: "Close", exact: true }).click();
  await page.keyboard.press("ControlOrMeta+Z");
  await expect(page.locator(".toast")).toContainText("Change undone");
  expect((await read()).files).toEqual(before.files);
});

for (const [language, labels] of [
  ["fr", fr],
  ["pt", pt],
] as const) {
  test(`column impact labels in ${language}`, async ({ page }) => {
    const worktree = await example(page);
    await page.evaluate(
      (language) => localStorage.setItem("duckpad-language", language),
      language,
    );
    await page.goto(
      `/worktrees/${worktree}/flow?lineage=orders&output=result&column=amount&direction=impact`,
    );
    await expect(
      page.getByText(labels.impactEdit, { exact: false }).first(),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: labels.impactRename, exact: true }),
    ).toBeVisible();
  });
}

test("a composed intersection shows the two paired occurrences", async ({
  page,
}) => {
  await signIn(page);
  const project = await (
    await page.request.post("/api/projects", {
      data: { name: "Paired set occurrences" },
    })
  ).json();
  const path = `/api/worktrees/${project.id}`;
  const snapshot = await (await page.request.get(path)).json();
  const inputs = ["orders", "returns"];
  const flow = {
    nodes: [...inputs, "paired"].map((id) => ({ id, params: {} })),
    edges: inputs.map((source) => ({
      id: source,
      source,
      source_handle: "result",
      target: "paired",
      target_handle: source,
    })),
  };
  const saved = await page.request.put(path, {
    data: {
      revision: snapshot.revision,
      files: {
        ...snapshot.files,
        "flow.json": JSON.stringify(flow),
        "nodes/orders.sql":
          "-- @label Orders\n-- @output result\nSELECT * FROM (VALUES (10),(10)) t(amount)",
        "nodes/returns.sql":
          "-- @label Returns\n-- @output result\nSELECT 10 AS amount",
        "nodes/paired.sql":
          "-- @label Paired\n-- @input orders\n-- @input returns\n-- @output result\nWITH eligible AS (SELECT amount FROM {{ orders }} WHERE amount > 0) SELECT * FROM eligible INTERSECT ALL SELECT * FROM {{ returns }} ORDER BY amount",
      },
    },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
  const run = await (
    await page.request.post(`${path}/runs`, { data: { environment: "dev" } })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
    )
    .toBe("success");
  await page.goto(`/worktrees/${project.id}/flow?node=paired`);
  const panel = await explain(page, "amount");
  const root = panel.locator(".lineage-step.root");
  await expect(root.locator(".lineage-formula").first()).toContainText("10");
  await expect(root.locator(".lineage-selection").first()).toHaveText(
    "INTERSECT ALL",
  );
  const cells = root.getByRole("button", { name: "10", exact: true });
  await expect(cells).toHaveCount(2);
  await cells.nth(1).click();
  await expect(cells.nth(1)).toHaveAttribute("aria-pressed", "true");
  await expect(
    root.getByText("Carried from Paired · eligible · amount", { exact: true }),
  ).toBeVisible();
});

test("SQL reshape cells show the category, calculation and original input", async ({
  page,
}) => {
  await signIn(page);
  const project = await (
    await page.request.post("/api/projects", {
      data: { name: "Regional sales" },
    })
  ).json();
  const path = `/api/worktrees/${project.id}`;
  const snapshot = await (await page.request.get(path)).json();
  const flow = {
    nodes: ["sales", "wide", "long"].map((id) => ({ id, params: {} })),
    edges: ["wide", "long"].map((target) => ({
      id: target,
      source: "sales",
      source_handle: "result",
      target,
      target_handle: "sales",
    })),
  };
  const saved = await page.request.put(path, {
    data: {
      revision: snapshot.revision,
      files: {
        ...snapshot.files,
        "flow.json": JSON.stringify(flow),
        "nodes/sales.sql":
          "-- @label Sales\n-- @output result\nSELECT * FROM (VALUES ('East','Web',2),('East','Web',3)) t(region,channel,amount)",
        "nodes/wide.sql":
          "-- @label Wide\n-- @input sales\n-- @output result\nPIVOT {{ sales }} ON channel USING sum(amount*2) AS total, first(amount ORDER BY amount DESC) AS sample GROUP BY region",
        "nodes/long.sql":
          "-- @label Long\n-- @input sales\n-- @output result\nUNPIVOT {{ sales }} ON COLUMNS(* EXCLUDE (region,channel)) INTO NAME field VALUE measure",
      },
    },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
  const run = await (
    await page.request.post(`${path}/runs`, { data: { environment: "dev" } })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
    )
    .toBe("success");
  await page.goto(`/worktrees/${project.id}/flow?node=wide`);
  const root = (await explain(page, "Web_total")).locator(".lineage-step.root");
  await expect(root.locator(".lineage-formula")).toContainText(
    "SUM(amount * 2)",
  );
  await expect(root.locator(".lineage-equation").first()).toContainText("10");
  await expect(root.locator(".lineage-selection")).toContainText(
    "channel = 'Web'",
  );
  await expect(root.locator(".lineage-value")).toHaveCount(2);
  await page.goto(`/worktrees/${project.id}/flow?node=wide`);
  const winner = (await explain(page, "Web_sample")).locator(
    ".lineage-step.root",
  );
  await expect(winner.locator(".lineage-value")).toHaveText("3");
  await page.goto(`/worktrees/${project.id}/flow?node=long`);
  const carried = (await explain(page, "measure")).locator(
    ".lineage-step.root",
  );
  await expect(carried).toContainText("Carried from Sales · result · amount");
});

test("integers beyond exact doubles keep every digit in the grid and the lineage", async ({
  page,
}) => {
  await signIn(page);
  const project = await (
    await page.request.post("/api/projects", { data: { name: "Accounts" } })
  ).json();
  const path = `/api/worktrees/${project.id}`;
  const snapshot = await (await page.request.get(path)).json();
  const flow = {
    nodes: ["accounts", "next"].map((id) => ({ id, params: {} })),
    edges: [
      {
        id: "next",
        source: "accounts",
        source_handle: "result",
        target: "next",
        target_handle: "accounts",
      },
    ],
  };
  const saved = await page.request.put(path, {
    data: {
      revision: snapshot.revision,
      files: {
        ...snapshot.files,
        "flow.json": JSON.stringify(flow),
        "nodes/accounts.sql":
          "-- @label Accounts\n-- @output result\nSELECT 9007199254740993::BIGINT AS account, hash('x') AS hashed",
        "nodes/next.sql":
          "-- @label Next\n-- @input accounts\n-- @output result\nSELECT account + 1 AS next FROM {{ accounts }}",
      },
    },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
  const run = await (
    await page.request.post(`${path}/runs`, { data: { environment: "dev" } })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
    )
    .toBe("success");
  // As JSON numbers, they would read 9007199254740992 and 9649651756170475000.
  await page.goto(`/worktrees/${project.id}/flow?node=accounts`);
  await expect(
    page.getByRole("button", { name: /Explain this value: account, rows 1,/ }),
  ).toHaveText("9007199254740993");
  await expect(
    page.getByRole("button", { name: /Explain this value: hashed, rows 1,/ }),
  ).toHaveText("9649651756170474746");
  await page.goto(`/worktrees/${project.id}/flow?node=next`);
  const panel = await explain(page, "next");
  await expect(
    panel.locator(".lineage-step.root .lineage-equation").first(),
  ).toContainText("9007199254740993 + 1 = 9007199254740994");
  await expect(panel).toContainText("account = 9007199254740993");
});

test("QUALIFY shows the retained rank and the original non-null neighbor", async ({
  page,
}) => {
  await signIn(page);
  const project = await (
    await page.request.post("/api/projects", {
      data: { name: "Ranked orders" },
    })
  ).json();
  const path = `/api/worktrees/${project.id}`;
  const snapshot = await (await page.request.get(path)).json();
  const flow = {
    nodes: ["orders", "ranked"].map((id) => ({ id, params: {} })),
    edges: [
      {
        id: "orders",
        source: "orders",
        source_handle: "result",
        target: "ranked",
        target_handle: "orders",
      },
    ],
  };
  const saved = await page.request.put(path, {
    data: {
      revision: snapshot.revision,
      files: {
        ...snapshot.files,
        "flow.json": JSON.stringify(flow),
        "nodes/orders.sql":
          "-- @label Orders\n-- @output result\nSELECT * FROM (VALUES (1,7),(2,NULL),(3,12)) t(seq,amount)",
        "nodes/ranked.sql":
          "-- @label Ranked\n-- @input orders\n-- @output result\nSELECT rank() OVER w AS pos, lag(amount IGNORE NULLS) OVER w AS previous FROM {{ orders }} WINDOW w AS (ORDER BY seq) QUALIFY pos = 3",
      },
    },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
  const run = await (
    await page.request.post(`${path}/runs`, { data: { environment: "dev" } })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
    )
    .toBe("success");
  await page.goto(`/worktrees/${project.id}/flow?node=ranked`);
  const root = (await explain(page, "previous")).locator(".lineage-step.root");
  await expect(root.locator(".lineage-formula")).toContainText(
    "LAG(amount IGNORE NULLS)",
  );
  await expect(root.locator(".lineage-selection")).toContainText(
    "RANK() OVER (ORDER BY seq) = 3",
  );
  await expect(root.locator(".lineage-equation").first()).toContainText("= 7");
  await expect(root.locator(".lineage-value")).toHaveText("7");
  await expect(root.locator(".lineage-values-label")).toHaveText("amount");
  await expect(
    page.locator(".lineage-step").filter({ hasText: "Orders" }).last(),
  ).toContainText("Row 1");
});

test("grouped lineage distinguishes a subtotal and opens distinct tuple occurrences", async ({
  page,
}) => {
  await signIn(page);
  const project = await (
    await page.request.post("/api/projects", {
      data: { name: "Sales subtotals" },
    })
  ).json();
  const path = `/api/worktrees/${project.id}`;
  const snapshot = await (await page.request.get(path)).json();
  const flow = {
    nodes: ["sales", "totals", "calendar"].map((id) => ({ id, params: {} })),
    edges: ["totals", "calendar"].map((target) => ({
      id: target,
      source: "sales",
      source_handle: "result",
      target,
      target_handle: "sales",
    })),
  };
  const saved = await page.request.put(path, {
    data: {
      revision: snapshot.revision,
      files: {
        ...snapshot.files,
        "flow.json": JSON.stringify(flow),
        "nodes/sales.sql":
          "-- @label Sales\n-- @output result\nSELECT *, DATE '2024-01-01' + amount AS day, CASE WHEN amount=2 THEN 'NaN'::DOUBLE ELSE 1.0 END AS score FROM (VALUES (NULL,2),(NULL,2),('East',3)) t(region,amount)",
        "nodes/calendar.sql":
          "-- @label Calendar\n-- @input sales\n-- @output result\nSELECT year(day) AS y, day, count(DISTINCT score) AS samples FROM {{ sales }} GROUP BY ROLLUP(year(day),day) ORDER BY grouping_id(year(day),day) DESC, day",
        "nodes/totals.sql":
          "-- @label Totals\n-- @input sales\n-- @output result\nSELECT region, sum(amount) AS total, count(DISTINCT (region,amount)) AS pairs, first(amount ORDER BY amount DESC) AS highest, first(amount ORDER BY amount) AS tied FROM {{ sales }} GROUP BY ROLLUP(region) ORDER BY grouping(region) DESC, region NULLS FIRST",
      },
    },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
  const run = await (
    await page.request.post(`${path}/runs`, { data: { environment: "dev" } })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
    )
    .toBe("success");
  const url = `/worktrees/${project.id}/flow?node=totals`;
  await page.goto(url);
  const subtotal = (await explain(page, "total")).locator(".lineage-step.root");
  await expect(subtotal.locator(".lineage-selection")).toContainText(
    "GROUPING(region) = 1",
  );
  await expect(subtotal.locator(".lineage-equation").first()).toContainText(
    "7",
  );
  await expect(subtotal.locator(".lineage-value")).toHaveCount(3);
  await page.goto(url);
  const detail = (await explain(page, "pairs", 2)).locator(
    ".lineage-step.root",
  );
  await expect(detail.locator(".lineage-selection")).toContainText(
    "region IS NULL",
  );
  const tuple = detail.getByRole("button", { name: /\[null,2\].*\(2\)/ });
  await expect(tuple).toBeVisible();
  await tuple.click();
  await expect(detail.locator(".lineage-value")).toHaveCount(4);
  await page.goto(url);
  const winner = (await explain(page, "highest")).locator(".lineage-step.root");
  await expect(winner.locator(".lineage-formula")).toContainText(
    "FIRST(amount ORDER BY amount DESC)",
  );
  await expect(winner.locator(".lineage-value")).toHaveText("3");
  await page.goto(url);
  await page
    .getByRole("button", { name: /Explain this value: tied, rows 1,/ })
    .click();
  await expect(
    page.getByRole("complementary", { name: "Lineage", exact: true }),
  ).toContainText("Several input occurrences");
  const calendar = `/worktrees/${project.id}/flow?node=calendar`;
  await page.goto(calendar);
  const year = (await explain(page, "y", 2)).locator(".lineage-step.root");
  await expect(year.locator(".lineage-values-label")).toHaveText("day");
  await expect(year.locator(".lineage-value")).toHaveCount(3);
  await page.goto(calendar);
  const samples = (await explain(page, "samples", 2)).locator(
    ".lineage-step.root",
  );
  await samples.getByRole("button", { name: /NaN.*\(2\)/ }).click();
  await expect(samples.locator(".lineage-value")).toHaveText(["NaN", "NaN"]);
});

test("nested SQL follows equal occurrences through scalar, membership and recursive stages", async ({
  page,
}) => {
  await signIn(page);
  const project = await (
    await page.request.post("/api/projects", {
      data: { name: "Nested totals" },
    })
  ).json();
  const path = `/api/worktrees/${project.id}`;
  const snapshot = await (await page.request.get(path)).json();
  const queries = {
    total:
      "SELECT (SELECT sum(b.amount) FROM {{ sales }} b WHERE b.k=a.k) AS total FROM {{ sales }} a ORDER BY a.seq",
    derived:
      "WITH c AS (SELECT seq,amount FROM {{ sales }}) SELECT v FROM (SELECT seq,amount AS v FROM c) d ORDER BY seq",
    recursive:
      "WITH RECURSIVE r(seq,v,n) AS (SELECT seq,amount,0 FROM {{ sales }} UNION ALL SELECT seq,v,n+1 FROM r WHERE n<1) SELECT v FROM r WHERE n=1 ORDER BY seq",
    member:
      "SELECT amount AS v FROM {{ sales }} a WHERE a.k IN (SELECT k FROM {{ sales }} WHERE amount=7) AND EXISTS (SELECT 1 FROM {{ sales }} b WHERE b.k=a.k) ORDER BY a.seq",
    tied: "SELECT (SELECT b.amount FROM {{ sales }} b ORDER BY amount DESC LIMIT 1) AS v FROM {{ sales }} a",
  };
  const flow = {
    nodes: ["sales", ...Object.keys(queries)].map((id) => ({ id, params: {} })),
    edges: Object.keys(queries).map((target) => ({
      id: target,
      source: "sales",
      source_handle: "result",
      target,
      target_handle: "sales",
    })),
  };
  const saved = await page.request.put(path, {
    data: {
      revision: snapshot.revision,
      files: {
        ...snapshot.files,
        "flow.json": JSON.stringify(flow),
        "nodes/sales.sql":
          "-- @label Sales\n-- @output result\nSELECT * FROM (VALUES (1,1,7),(2,1,7),(3,2,5)) t(seq,k,amount)",
        ...Object.fromEntries(
          Object.entries(queries).map(([name, sql]) => [
            `nodes/${name}.sql`,
            "-- @input sales\n-- @output result\n" + sql,
          ]),
        ),
      },
    },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
  const run = await (
    await page.request.post(`${path}/runs`, { data: { environment: "dev" } })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
      { timeout: 60000 },
    )
    .toBe("success");
  await page.goto(`/worktrees/${project.id}/flow?node=total`);
  const panel = await explain(page, "total");
  const sum = panel.locator(".lineage-step.root");
  await expect(sum.locator(".lineage-equation").last()).toContainText("14");
  await expect(sum.locator(".lineage-value")).toHaveText(["7", "7"]);
  await expect(sum.locator(".lineage-selection").last()).toContainText("k = 1");
  await sum.locator(".lineage-value").last().click();
  await expect(panel.locator(".is-source")).toContainText("Row 2");
  await sum.getByRole("button", { name: "Open the 2 rows in Data" }).click();
  await expect(
    page
      .getByRole("region", { name: "Results", exact: true })
      .locator("tbody tr"),
  ).toHaveCount(2);
  for (const node of ["derived", "recursive", "member"]) {
    await page.goto(`/worktrees/${project.id}/flow?node=${node}`);
    const value = await explain(page, "v", 2);
    await expect(
      value.getByRole("button", { name: "Row 2 = 7" }),
    ).toBeVisible();
    await expect(value.locator(".is-source").last()).toContainText("Row 2");
    await expect(value).not.toContainText(COVERAGE_LIMIT);
  }
  await page.goto(`/worktrees/${project.id}/flow?node=tied`);
  await expect(
    (await explain(page, "v")).locator(".is-source").last(),
  ).toContainText("Sales");
});

test("filtering joins show the returned value, comparison cells and both impact verdicts", async ({
  page,
}) => {
  await signIn(page);
  const project = await (
    await page.request.post("/api/projects", {
      data: { name: "Order membership" },
    })
  ).json();
  const path = `/api/worktrees/${project.id}`;
  const snapshot = await (await page.request.get(path)).json();
  const sources = ["orders", "keys"];
  const joins = ["semi", "anti"];
  const flow = {
    nodes: [...sources, ...joins].map((id) => ({ id, params: {} })),
    edges: joins.flatMap((target) =>
      sources.map((source) => ({
        id: source + target,
        source,
        source_handle: "result",
        target,
        target_handle: source,
      })),
    ),
  };
  const saved = await page.request.put(path, {
    data: {
      revision: snapshot.revision,
      files: {
        ...snapshot.files,
        "flow.json": JSON.stringify(flow),
        "nodes/orders.sql":
          "-- @label Orders\n-- @output result\nSELECT * FROM (VALUES (7,20,1),(7,20,2),(NULL,30,3)) t(k,v,seq)",
        "nodes/keys.sql":
          "-- @label Comparison keys\n-- @output result\nSELECT * FROM (VALUES (7),(7),(8),(9),(10),(NULL)) t(k)",
        ...Object.fromEntries(
          joins.map((kind) => [
            `nodes/${kind}.sql`,
            `-- @input orders\n-- @input keys\n-- @output result\nSELECT a.v FROM {{ orders }} a ${kind.toUpperCase()} JOIN {{ keys }} b USING(k) ORDER BY a.seq`,
          ]),
        ),
      },
    },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
  const run = await (
    await page.request.post(`${path}/runs`, { data: { environment: "dev" } })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
    )
    .toBe("success");
  for (const kind of joins) {
    await page.goto(`/worktrees/${project.id}/flow?node=${kind}`);
    const panel = await explain(page, "v", kind === "semi" ? 2 : 1);
    const root = panel.locator(".lineage-step.root");
    await expect(root.locator(".lineage-formula")).toContainText(
      kind === "semi" ? "20" : "30",
    );
    await expect(root.locator(".lineage-selection")).toContainText(
      kind === "semi"
        ? "At least one comparison row matches"
        : "No comparison row matches",
    );
    await expect(panel.locator(".is-source").last()).toContainText(
      kind === "semi" ? "Row 2" : "Row 3",
    );
    await root
      .locator("summary")
      .filter({
        hasText: kind === "semi" ? "Rows depend on (3)" : "Rows depend on (7)",
      })
      .click();
    if (kind === "semi") {
      await root
        .getByRole("button", { name: "Comparison keys · k · Row 2 = 7" })
        .click();
      await expect(panel.locator(".lineage-step.root.is-source")).toContainText(
        "Row 2",
      );
    } else {
      await root.getByRole("button", { name: "Next", exact: true }).click();
      await expect(
        root
          .locator(".lineage-comparison")
          .getByRole("button", { name: /Comparison keys · k · Row 6/ }),
      ).toBeVisible();
    }
  }
  await page.goto(`/worktrees/${project.id}/flow?node=keys`);
  const impact = await explain(page, "k");
  await impact.getByRole("button", { name: "Impact", exact: true }).click();
  await expect(impact.locator(".row-impact-discarded")).toContainText(
    "excludes its matching left rows",
  );
  await expect(impact.locator(".row-impact-duplicated")).toContainText(
    "SEMI JOIN ON",
  );
});

async function projectionProject(
  page: Page,
  name: string,
  source: string,
  inputSQL: string,
  queries: Record<string, string>,
) {
  await signIn(page);
  const project = await (
    await page.request.post("/api/projects", {
      data: { name },
    })
  ).json();
  const path = `/api/worktrees/${project.id}`;
  const snapshot = await (await page.request.get(path)).json();
  const flow = {
    nodes: [source, ...Object.keys(queries)].map((id) => ({ id, params: {} })),
    edges: Object.keys(queries).map((target) => ({
      id: target,
      source: source,
      source_handle: "result",
      target,
      target_handle: source,
    })),
  };
  const saved = await page.request.put(path, {
    data: {
      revision: snapshot.revision,
      files: {
        ...snapshot.files,
        "flow.json": JSON.stringify(flow),
        [`nodes/${source}.sql`]: "-- @output result\n" + inputSQL,
        ...Object.fromEntries(
          Object.entries(queries).map(([name, sql]) => [
            `nodes/${name}.sql`,
            `-- @input ${source}\n-- @output result\n${sql}`,
          ]),
        ),
      },
    },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
  const run = await (
    await page.request.post(`${path}/runs`, { data: { environment: "dev" } })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
    )
    .toBe("success");
  return project;
}

test("list occurrences, generated values and padded expansions in the lineage panel", async ({
  page,
}) => {
  const project = await projectionProject(
    page,
    "List occurrences",
    "lists",
    "SELECT * FROM (VALUES (1,[7,7]),(2,[7])) t(id,vals)",
    {
      elements: "SELECT UNNEST(vals) AS v FROM {{ lists }} ORDER BY id",
      slots:
        "SELECT r.v FROM {{ lists }} CROSS JOIN range(2) r(v) ORDER BY id, v",
      padded:
        "SELECT UNNEST(vals) AS v, UNNEST([NULL,1]) AS n FROM {{ lists }} ORDER BY id",
    },
  );
  await page.goto(`/worktrees/${project.id}/flow?node=elements`);
  let panel = await explain(page, "v", 3);
  await expect(panel.locator(".root .lineage-equation")).toContainText(
    "UNNEST",
  );
  await expect(panel.locator(".is-source").last()).toContainText("Row 2");
  await page.goto(`/worktrees/${project.id}/flow?node=slots`);
  panel = await explain(page, "v", 2);
  await expect(panel.locator(".root .lineage-equation")).toContainText("RANGE");
  await expect(panel.locator(".lineage-step")).toHaveCount(1);
  await page.goto(`/worktrees/${project.id}/flow?node=lists`);
  panel = await explain(page, "id");
  await panel.getByRole("button", { name: "Impact", exact: true }).click();
  await expect(panel.locator(".row-impact-duplicated")).toHaveCount(3);
  await page.goto(`/worktrees/${project.id}/flow?node=padded`);
  panel = await explain(page, "v", 4);
  await expect(panel).toContainText("NULL padding at position 2");
  await expect(panel.locator(".lineage-step")).toHaveCount(1);
});

test("volatile formulas retain the evaluated draw and the selected input row", async ({
  page,
}) => {
  const project = await projectionProject(
    page,
    "Recorded draws",
    "items",
    "SELECT * FROM (VALUES (1,7,9),(2,8,9)) t(id,a,b)",
    {
      draws:
        "SELECT id + random() AS v, uuid() AS token FROM {{ items }} WHERE id=2",
      filtered: "SELECT id AS v FROM {{ items }} WHERE random() >= 0",
      branch:
        "SELECT CASE WHEN random() < id THEN a ELSE b END AS v FROM {{ items }} ORDER BY id",
    },
  );
  await page.goto(`/worktrees/${project.id}/flow?node=draws`);
  let panel = await explain(page, "v");
  const root = panel.locator(".lineage-step.root");
  await expect(root.locator(".lineage-formula")).toContainText("RANDOM()");
  const equation = root.locator(".lineage-equation");
  await expect(equation).toHaveAttribute("title", /^2 \+ [\d.e-]+ = /);
  const title = await equation.getAttribute("title");
  await expect(root.locator(".lineage-selection")).toContainText("id");
  await expect(panel.locator(".is-source").last()).toContainText("Row 2");
  panel = await explain(page, "token");
  await expect(panel.locator(".root .lineage-formula")).toContainText("UUID()");
  await expect(panel.locator(".root .lineage-equation")).toContainText(
    /[0-9a-f]{8}-/,
  );
  panel = await explain(page, "v");
  await expect(panel.locator(".root .lineage-equation")).toHaveAttribute(
    "title",
    title!,
  );
  await page.goto(`/worktrees/${project.id}/flow?node=filtered`);
  panel = await explain(page, "v");
  await expect(panel.locator(".root .lineage-selection")).toContainText(
    "RANDOM()",
  );
  await page.goto(`/worktrees/${project.id}/flow?node=branch`);
  panel = await explain(page, "v");
  await expect(panel.locator(".root .lineage-selection")).toContainText(
    "RANDOM()",
  );
  const context = panel.locator(".root .lineage-comparison");
  await context.locator("summary").click();
  await expect(context.getByRole("button")).toContainText("id");
  await expect(panel.locator(".is-source").last()).toContainText("7");
});

test("nested boolean cells open their matching, absent and NULL comparison evidence", async ({
  page,
}) => {
  await signIn(page);
  const project = await (
    await page.request.post("/api/projects", {
      data: { name: "Membership evidence" },
    })
  ).json();
  const path = `/api/worktrees/${project.id}`;
  const snapshot = await (await page.request.get(path)).json();
  const nodes = ["items", "keys", "presence", "member"];
  const flow = {
    nodes: nodes.map((id) => ({ id, params: {} })),
    edges: ["presence", "member"].flatMap((target) =>
      ["items", "keys"].map((source) => ({
        id: source + target,
        source,
        source_handle: "result",
        target,
        target_handle: source,
      })),
    ),
  };
  const saved = await page.request.put(path, {
    data: {
      revision: snapshot.revision,
      files: {
        ...snapshot.files,
        "flow.json": JSON.stringify(flow),
        "nodes/items.sql":
          "-- @output result\nSELECT * FROM (VALUES (7),(9)) t(k)",
        "nodes/keys.sql":
          "-- @label Comparison keys\n-- @output result\nSELECT * FROM (VALUES (7),(7),(NULL)) t(k)",
        "nodes/presence.sql":
          "-- @input items\n-- @input keys\n-- @output result\nSELECT EXISTS (SELECT 1 FROM {{ keys }} b WHERE b.k=a.k) AS v FROM {{ items }} a ORDER BY a.k",
        "nodes/member.sql":
          "-- @input items\n-- @input keys\n-- @output result\nSELECT a.k IN (SELECT b.k FROM {{ keys }} b) AS v FROM {{ items }} a ORDER BY a.k",
      },
    },
  });
  expect(saved.ok(), await saved.text()).toBeTruthy();
  const run = await (
    await page.request.post(`${path}/runs`, { data: { environment: "dev" } })
  ).json();
  await expect
    .poll(
      async () =>
        (await (await page.request.get(`/api/runs/${run.id}`)).json()).status,
    )
    .toBe("success");
  for (const [node, row, truth, evidence] of [
    ["presence", 1, "TRUE", [1, 2]],
    ["presence", 2, "FALSE", [1, 2, 3]],
    ["member", 2, "NULL", [3]],
  ] as const) {
    await page.goto(`/worktrees/${project.id}/flow?node=${node}`);
    const panel = await explain(page, "v", row);
    const root = panel.locator(".lineage-step.root");
    await expect(root.locator(".lineage-selection .evaluated")).toHaveText(
      truth,
    );
    await root.locator(".lineage-comparison summary").click();
    const keys = root
      .locator(".lineage-comparison button")
      .filter({ hasText: "Comparison keys" });
    await expect(keys).toHaveCount(evidence.length);
    for (const [i, sourceRow] of evidence.entries()) {
      await expect(keys.nth(i)).toContainText(`Row ${sourceRow}`);
    }
  }
});
